"""Метаданные медиафайла, получаемые через ffprobe."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any


class MediaError(Exception):
    """Понятная пользователю ошибка анализа медиафайла."""


@dataclass(frozen=True, slots=True)
class MediaInfo:
    path: Path
    duration: float
    width: int
    height: int
    has_audio: bool
    raw: dict[str, Any]

    @property
    def video_stream(self) -> dict[str, Any]:
        return next(
            stream for stream in self.raw.get("streams", [])
            if stream.get("codec_type") == "video"
        )


def require_executable(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise MediaError(
            f"Не найден {name}. Установите FFmpeg и добавьте его в PATH."
        )
    return path


def _duration(stream: dict[str, Any], container: dict[str, Any]) -> float:
    for value in (container.get("duration"), stream.get("duration")):
        if value not in (None, "N/A"):
            try:
                duration = float(str(value))
            except (TypeError, ValueError):
                continue
            if math.isfinite(duration) and duration > 0:
                return duration
    raw_ts = stream.get("time_base", "1/1")
    try:
        duration = float(stream.get("duration_ts", 0) or 0) * float(Fraction(raw_ts))
    except (ValueError, TypeError, ZeroDivisionError):
        duration = 0
    if duration <= 0:
        raise MediaError("FFprobe не смог определить длительность видео.")
    return duration


def probe(path: str | Path) -> MediaInfo:
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise MediaError(f"Файл не найден или не является обычным файлом:\n{source}")
    try:
        result = subprocess.run(
            [require_executable("ffprobe"), "-v", "error", "-show_format",
             "-show_streams", "-of", "json", str(source)],
            check=True, capture_output=True, text=True, timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        raise MediaError("Превышено время ожидания анализа файла.") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip() or "Неизвестный формат или повреждённый файл."
        raise MediaError(f"Не удалось открыть видео:\n{detail}") from exc
    try:
        raw: dict[str, Any] = json.loads(result.stdout)
        video = next(
            stream for stream in raw.get("streams", [])
            if stream.get("codec_type") == "video"
            and stream.get("disposition", {}).get("attached_pic", 0) != 1
        )
        width, height = int(video["width"]), int(video["height"])
        if width <= 0 or height <= 0:
            raise ValueError("empty dimensions")
        duration = _duration(video, raw.get("format", {}))
    except (json.JSONDecodeError, StopIteration, KeyError, ValueError) as exc:
        raise MediaError("В файле не найден поддерживаемый видеопоток.") from exc
    return MediaInfo(
        path=source, duration=duration, width=width, height=height,
        has_audio=any(
            stream.get("codec_type") == "audio"
            for stream in raw.get("streams", [])
        ), raw=raw,
    )


def format_time(seconds: float, milliseconds: bool = True) -> str:
    value = max(0, int(round(seconds * 1000)))
    hours, value = divmod(value, 3_600_000)
    minutes, value = divmod(value, 60_000)
    secs, millis = divmod(value, 1000)
    base = f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{base}.{millis:03d}" if milliseconds else base


def format_size(size: int) -> str:
    value = float(size)
    for unit in ("Б", "КиБ", "МиБ", "ГиБ", "ТиБ"):
        if value < 1024 or unit == "ТиБ":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} Б"


def _rate(value: str | None) -> str:
    if not value or value == "N/A":
        return "не указан"
    try:
        return f"{float(Fraction(value)):.3f}"
    except (ValueError, ZeroDivisionError):
        return value


def media_details(info: MediaInfo) -> str:
    """Все возвращённые ffprobe сведения в читаемом виде, без потери полей."""
    path = info.path
    stat = path.stat()
    container = info.raw.get("format", {})
    lines = [
        "ФАЙЛ", f"Имя: {path.name}", f"Путь: {path}",
        f"Размер: {format_size(stat.st_size)} ({stat.st_size} байт)",
        f"Формат: {container.get('format_long_name', container.get('format_name', '—'))}",
        f"Длительность: {format_time(info.duration)}",
        f"Общий битрейт: {container.get('bit_rate', '—')} бит/с",
        f"Количество потоков: {container.get('nb_streams', '—')}",
        f"Программы: {container.get('nb_programs', '—')}", "",
        "МЕТАДАННЫЕ КОНТЕЙНЕРА",
    ]
    tags = container.get("tags", {})
    lines.extend(f"{key}: {value}" for key, value in tags.items()) if tags else lines.append("Нет")
    for index, stream in enumerate(info.raw.get("streams", [])):
        kind = stream.get("codec_type", "unknown")
        title = {"video": "ВИДЕОПОТОК", "audio": "АУДИОПОТОК"}.get(kind, "ПОТОК")
        lines.extend(["", f"{title} #{index}"])
        preferred = (
            "codec_long_name", "codec_name", "profile", "codec_tag_string",
            "width", "height", "display_aspect_ratio", "sample_aspect_ratio",
            "pix_fmt", "level", "color_range", "color_space", "color_transfer",
            "color_primaries", "r_frame_rate", "avg_frame_rate", "bit_rate",
            "nb_frames", "sample_rate", "channels", "channel_layout",
            "bits_per_sample", "duration", "time_base", "language",
        )
        for key in preferred:
            if key in stream:
                value: Any = stream[key]
                if key in ("r_frame_rate", "avg_frame_rate"):
                    value = f"{value} ({_rate(value)} FPS)"
                lines.append(f"{key}: {value}")
        for group in ("tags", "disposition", "side_data_list"):
            if group in stream:
                lines.append(f"{group}: {json.dumps(stream[group], ensure_ascii=False, indent=2)}")
        for key, value in stream.items():
            if key not in preferred and key not in ("tags", "disposition", "side_data_list"):
                lines.append(f"{key}: {value}")
    return "\n".join(lines)
