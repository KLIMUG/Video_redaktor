"""Построение безопасных аргументов FFmpeg для монтажа и экспорта."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from video_editor.media import require_executable
from video_editor.timeline import Project


@dataclass(frozen=True, slots=True)
class RenderSettings:
    crf: int = 20
    preset: str = "medium"


def _seconds(milliseconds: int) -> str:
    return f"{milliseconds / 1000:.3f}"


def _atempo(factor: float) -> str:
    """Разложить любой допустимый коэффициент на стандартные фильтры 0.5–2."""
    if not math.isfinite(factor) or factor <= 0:
        raise ValueError("Некорректный коэффициент скорости звука")
    factors: list[float] = []
    while factor < 0.5:
        factors.append(0.5)
        factor /= 0.5
    while factor > 2:
        factors.append(2.0)
        factor /= 2
    factors.append(factor)
    return ",".join(f"atempo={value:.9f}" for value in factors)


def build_filter_graph(project: Project) -> tuple[str, bool]:
    project.validate_output()
    filters: list[str] = []
    video_labels: list[str] = []
    audio_labels: list[str] = []
    for index, segment in enumerate(project.segments):
        video_label, audio_label = f"v{index}", f"a{index}"
        start, end = _seconds(segment.start_ms), _seconds(segment.end_ms)
        video_filters = [
            f"trim=start={start}:end={end}",
            f"setpts=(PTS-STARTPTS)/{segment.speed:.9f}",
        ]
        if (segment.brightness, segment.contrast, segment.saturation) != (0.0, 1.0, 1.0):
            video_filters.append(
                f"eq=brightness={segment.brightness:.6f}:"
                f"contrast={segment.contrast:.6f}:saturation={segment.saturation:.6f}"
            )
        video_filters.append("setsar=1")
        filters.append(f"[0:v]{','.join(video_filters)}[{video_label}]")
        video_labels.append(video_label)
        if project.has_audio:
            audio_filters = [
                f"atrim=start={start}:end={end}",
                "asetpts=PTS-STARTPTS",
                _atempo(segment.speed),
            ]
            filters.append(f"[0:a]{','.join(audio_filters)}[{audio_label}]")
            audio_labels.append(audio_label)
    joined = "".join(
        f"[{video}]{f'[{audio}]' if project.has_audio else ''}"
        for video, audio in zip(video_labels, audio_labels or [""] * len(video_labels))
    )
    filters.append(
        f"{joined}concat=n={len(video_labels)}:v=1:a={int(project.has_audio)}"
        f"[joinedv]{'[joineda]' if project.has_audio else ''}"
    )
    final_filters: list[str] = []
    if project.crop:
        crop = project.crop
        final_filters.append(f"crop={crop.width}:{crop.height}:{crop.x}:{crop.y}")
    if project.rotation == 90:
        final_filters.append("transpose=clock")
    elif project.rotation == 180:
        final_filters.extend(("hflip", "vflip"))
    elif project.rotation == 270:
        final_filters.append("transpose=cclock")
    final_filters.append("format=yuv420p")
    filters.append(f"[joinedv]{','.join(final_filters)}[outv]")
    if project.has_audio:
        filters.append("[joineda]aformat=sample_rates=48000:channel_layouts=stereo[outa]")
    return ";".join(filters), project.has_audio


def build_render_command(
    source: str | Path, project: Project, output: str | Path,
    settings: RenderSettings | None = None,
) -> list[str]:
    source_path, output_path = Path(source).resolve(), Path(output).resolve()
    if source_path == output_path:
        raise ValueError("Выходной файл должен отличаться от исходника.")
    if not source_path.is_file():
        raise ValueError("Исходный файл не найден.")
    if not 0 <= (settings or RenderSettings()).crf <= 51:
        raise ValueError("CRF должен быть в диапазоне 0–51.")
    graph, has_audio = build_filter_graph(project)
    settings = settings or RenderSettings()
    command = [
        require_executable("ffmpeg"), "-hide_banner", "-nostdin", "-y",
        "-i", str(source_path), "-filter_complex", graph,
        "-map", "[outv]",
    ]
    if has_audio:
        command.extend(["-map", "[outa]"])
    command.extend([
        "-c:v", "libx264", "-preset", settings.preset, "-crf", str(settings.crf),
        "-pix_fmt", "yuv420p", "-max_muxing_queue_size", "4096",
    ])
    if has_audio:
        command.extend(["-c:a", "aac", "-b:a", "192k"])
    command.extend([
        "-movflags", "+faststart", "-f", "mp4",
        "-progress", "pipe:1", "-nostats", str(output_path),
    ])
    return command
