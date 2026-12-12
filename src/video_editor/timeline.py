"""Независимая от Qt модель монтажа с интервалами исходного файла."""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from pathlib import Path

from video_editor.media import MediaInfo, format_time

MIN_SEGMENT_MS = 1
MIN_EFFECT_MS = 10


def parse_time(text: str) -> float:
    """Принять секунды, ММ:СС или ЧЧ:ММ:СС с миллисекундами."""
    cleaned = text.strip().replace(",", ".")
    try:
        if ":" not in cleaned:
            value = float(cleaned)
        else:
            parts = cleaned.split(":")
            if len(parts) == 2:
                hours, minutes, seconds = 0, int(parts[0]), float(parts[1])
            elif len(parts) == 3:
                hours, minutes, seconds = int(parts[0]), int(parts[1]), float(parts[2])
            else:
                raise ValueError
            if hours < 0 or not 0 <= minutes < 60 or not 0 <= seconds < 60:
                raise ValueError
            value = hours * 3600 + minutes * 60 + seconds
        if not 0 <= value < 2**53 / 1000 or not math.isfinite(value):
            raise ValueError
        return value
    except ValueError as exc:
        raise EditError("Введите время в секундах или в формате ЧЧ:ММ:СС.мс.") from exc


class EditError(ValueError):
    """Некорректная операция монтажа."""


@dataclass(frozen=True, slots=True)
class Segment:
    start_ms: int
    end_ms: int
    speed: float = 1.0
    brightness: float = 0.0
    contrast: float = 1.0
    saturation: float = 1.0

    @property
    def source_duration_ms(self) -> int:
        return self.end_ms - self.start_ms

    @property
    def output_duration_ms(self) -> int:
        return round(self.source_duration_ms / self.speed)


@dataclass(frozen=True, slots=True)
class SpeedEffect:
    start_ms: int
    end_ms: int
    factor: float


@dataclass(frozen=True, slots=True)
class ColorEffect:
    start_ms: int
    end_ms: int
    brightness: float
    contrast: float
    saturation: float


@dataclass(frozen=True, slots=True)
class Crop:
    x: int
    y: int
    width: int
    height: int


@dataclass
class Project:
    """Изменяемая модель; неизменяемые сегменты перестраиваются атомарно."""

    duration_ms: int = 0
    width: int = 0
    height: int = 0
    has_audio: bool = False
    source_path: Path = field(default_factory=Path)
    trim_start_ms: int = 0
    trim_end_ms: int = 0
    cuts: list[tuple[int, int]] = field(default_factory=list)
    speed_effects: list[SpeedEffect] = field(default_factory=list)
    color_effects: list[ColorEffect] = field(default_factory=list)
    crop: Crop | None = None
    rotation: int = 0
    operations: list[str] = field(default_factory=list)
    segments: list[Segment] = field(default_factory=list)

    @classmethod
    def from_media(cls, media: MediaInfo) -> Project:
        return cls(
            duration_ms=round(media.duration * 1000),
            trim_end_ms=round(media.duration * 1000),
            width=media.width, height=media.height, has_audio=media.has_audio,
            source_path=media.path,
        )

    def __post_init__(self) -> None:
        self.rebuild()
        self.validate_output()

    @property
    def output_duration(self) -> float:
        return sum(segment.output_duration_ms for segment in self.segments) / 1000

    @property
    def output_size(self) -> tuple[int, int]:
        width, height = ((self.crop.width, self.crop.height) if self.crop
                         else (self.width, self.height))
        return (height, width) if self.rotation in (90, 270) else (width, height)

    @property
    def is_modified(self) -> bool:
        return bool(self.operations)

    def _range(self, start: float, end: float) -> tuple[int, int]:
        start_ms, end_ms = round(start * 1000), round(end * 1000)
        if start_ms < 0 or end_ms > self.duration_ms:
            raise EditError("Интервал выходит за границы исходного видео.")
        if end_ms - start_ms < MIN_EFFECT_MS:
            raise EditError("Интервал должен быть не короче 0,01 секунды.")
        return start_ms, end_ms

    def trim(self, start: float, end: float) -> None:
        start_ms, end_ms = self._range(start, end)
        self.trim_start_ms, self.trim_end_ms = start_ms, end_ms
        self.operations.append(f"Обрезка краёв: {format_time(start)} — {format_time(end)}")
        self.rebuild()

    def reset_trim(self) -> None:
        self.trim_start_ms, self.trim_end_ms = 0, self.duration_ms
        self.operations.append("Обрезка краёв сброшена")
        self.rebuild()

    def cut(self, start: float, end: float) -> None:
        start_ms, end_ms = self._range(start, end)
        start_ms, end_ms = max(start_ms, self.trim_start_ms), min(end_ms, self.trim_end_ms)
        if start_ms >= end_ms:
            raise EditError("Вырезаемый интервал не пересекается с текущей обрезкой.")
        remaining = [(self.trim_start_ms, self.trim_end_ms)]
        for cut_start, cut_end in [*self.cuts, (start_ms, end_ms)]:
            remaining = [
                piece for start, end in remaining
                for piece in _subtract(start, end, cut_start, cut_end)
            ]
        if not remaining:
            raise EditError("Нельзя вырезать всё видео: оставьте хотя бы один фрагмент.")
        self.cuts.append((start_ms, end_ms))
        self.operations.append(f"Вырезано: {format_time(start)} — {format_time(end)}")
        self.rebuild()

    def speed(self, start: float, end: float, factor: float) -> None:
        if not 0.05 <= factor <= 100:
            raise EditError("Скорость фрагмента должна быть от 0,05× до 100×.")
        start_ms, end_ms = self._range(start, end)
        self.speed_effects.append(SpeedEffect(start_ms, end_ms, factor))
        self.operations.append(
            f"Скорость {factor:g}×: {format_time(start)} — {format_time(end)}"
        )
        self.rebuild()

    def color(self, start: float, end: float, brightness: float,
              contrast: float, saturation: float) -> None:
        start_ms, end_ms = self._range(start, end)
        if not -1 <= brightness <= 1:
            raise EditError("Яркость должна быть от -100% до +100%.")
        if not 0 <= contrast <= 2 or not 0 <= saturation <= 3:
            raise EditError("Контраст должен быть 0–200%, насыщенность — 0–300%.")
        self.color_effects.append(ColorEffect(
            start_ms, end_ms, brightness, contrast, saturation,
        ))
        scope = "всё видео" if (start_ms, end_ms) == (0, self.duration_ms) else f"{format_time(start)} — {format_time(end)}"
        self.operations.append(
            f"Цвет ({scope}): яркость {brightness:+.0%}, "
            f"контраст {contrast:.0%}, насыщенность {saturation:.0%}"
        )
        self.rebuild()

    def reset_color(self) -> None:
        self.color_effects.clear()
        self.operations.append("Цветокоррекция сброшена")
        self.rebuild()

    def set_crop(self, crop: Crop | None) -> None:
        if crop is not None:
            if min(crop.width, crop.height) < 2 or crop.width % 2 or crop.height % 2:
                raise EditError("Ширина и высота кадрирования должны быть чётными и не меньше 2.")
            if crop.x < 0 or crop.y < 0 or crop.x + crop.width > self.width or crop.y + crop.height > self.height:
                raise EditError("Прямоугольник кадрирования выходит за пределы исходного кадра.")
        self.crop = crop
        self.operations.append(
            "Кадрирование сброшено" if crop is None else
            f"Кадрирование: {crop.width}×{crop.height}, X={crop.x}, Y={crop.y}"
        )
        self.validate_output()

    def set_rotation(self, angle: int) -> None:
        if angle not in (0, 90, 180, 270):
            raise EditError("Поворот возможен только на 0°, 90°, 180° или 270°.")
        self.rotation = angle
        if angle:
            self.operations.append(f"Поворот: {angle}°")
        self.validate_output()

    def centered_crop(self, ratio: tuple[int, int]) -> Crop:
        rw, rh = ratio
        width = min(self.width - self.width % 2, (self.height * rw // rh) & ~1)
        height = width * rh // rw
        if height > self.height:
            height = self.height - self.height % 2
            width = (height * rw // rh) & ~1
            height = width * rh // rw
        if min(width, height) < 2:
            raise EditError("Исходный кадр слишком мал для выбранного соотношения.")
        return Crop((self.width - width) // 2, (self.height - height) // 2, width, height)

    def validate_output(self) -> None:
        if not self.segments:
            raise EditError("После редактирования не осталось видео.")
        if any(dimension < 2 or dimension % 2 for dimension in self.output_size):
            raise EditError(
                f"Итоговый размер {self.output_size[0]}×{self.output_size[1]} "
                "не подходит для H.264: нужны чётные ширина и высота. "
                "Задайте кадрирование с чётными размерами."
            )

    def clear(self) -> None:
        self.trim_start_ms, self.trim_end_ms = 0, self.duration_ms
        self.cuts.clear()
        self.speed_effects.clear()
        self.color_effects.clear()
        self.crop, self.rotation = None, 0
        self.operations.clear()
        self.rebuild()

    def rebuild(self) -> None:
        if self.duration_ms <= 0:
            self.segments = []
            return
        ranges = [(self.trim_start_ms, self.trim_end_ms)]
        for start, end in self.cuts:
            ranges = [piece for s, e in ranges for piece in _subtract(s, e, start, end)]
        segments = [Segment(s, e) for s, e in ranges if e - s >= MIN_SEGMENT_MS]
        for speed_effect in self.speed_effects:
            segments = [
                replace(segment, speed=segment.speed * speed_effect.factor)
                if segment.start_ms >= speed_effect.start_ms and segment.end_ms <= speed_effect.end_ms
                else segment
                for segment in _split_segments(segments, speed_effect.start_ms, speed_effect.end_ms)
            ]
        for color_effect in self.color_effects:
            segments = [
                replace(segment, brightness=color_effect.brightness,
                        contrast=color_effect.contrast, saturation=color_effect.saturation)
                if segment.start_ms >= color_effect.start_ms and segment.end_ms <= color_effect.end_ms
                else segment
                for segment in _split_segments(segments, color_effect.start_ms, color_effect.end_ms)
            ]
        if not segments:
            raise EditError("После редактирования не осталось видео.")
        self.segments = segments


def _subtract(start: int, end: int, cut_start: int, cut_end: int) -> list[tuple[int, int]]:
    if cut_end <= start or cut_start >= end:
        return [(start, end)]
    pieces = []
    if start < cut_start:
        pieces.append((start, min(end, cut_start)))
    if cut_end < end:
        pieces.append((max(start, cut_end), end))
    return [(s, e) for s, e in pieces if e - s >= MIN_SEGMENT_MS]


def _split_segments(segments: list[Segment], start_ms: int, end_ms: int) -> list[Segment]:
    result: list[Segment] = []
    for segment in segments:
        points = sorted({
            segment.start_ms, segment.end_ms,
            max(segment.start_ms, min(segment.end_ms, start_ms)),
            max(segment.start_ms, min(segment.end_ms, end_ms)),
        })
        for start, end in zip(points, points[1:]):
            if end - start >= MIN_SEGMENT_MS:
                result.append(replace(segment, start_ms=start, end_ms=end))
    return result
