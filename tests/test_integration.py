"""Интеграционные тесты реального FFmpeg-рендера."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from video_editor.ffmpeg import RenderSettings, build_render_command
from video_editor.media import probe
from video_editor.timeline import Crop, Project

pytestmark = pytest.mark.integration


def make_video(path: Path, audio: bool = True, duration: int = 4) -> None:
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size=160x120:rate=25:duration={duration}",
    ]
    if audio:
        command += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}"]
    command += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-shortest", str(path)]
    if audio:
        command[-1:-1] = ["-c:a", "aac"]
    subprocess.run(command, check=True)


def render(tmp_path: Path, audio: bool) -> tuple[Project, Path]:
    source = tmp_path / ("with_audio.mp4" if audio else "silent.mp4")
    output = tmp_path / ("edited.mp4" if audio else "silent_edited.mp4")
    make_video(source, audio)
    project = Project.from_media(probe(source))
    project.trim(0.5, 3.8)
    project.cut(1.5, 2.0)
    project.speed(2.0, 3.0, 2)
    project.color(2.0, 3.0, 0.1, 1.2, 0.7)
    project.set_crop(Crop(0, 0, 128, 96))
    project.set_rotation(90)
    subprocess.run(build_render_command(
        source, project, output, RenderSettings(preset="ultrafast"),
    ), check=True, capture_output=True)
    return project, output


def test_silent_matroska_source_exports_as_mp4(tmp_path: Path) -> None:
    source = tmp_path / "silent.mkv"
    output = tmp_path / "edited.mp4"
    make_video(source, audio=False, duration=1)
    project = Project.from_media(probe(source))
    project.speed(0, 1, 2)
    subprocess.run(build_render_command(
        source, project, output, RenderSettings(preset="ultrafast"),
    ), check=True, capture_output=True)
    info = probe(output)
    assert output.suffix == ".mp4"
    assert not info.has_audio
    assert info.video_stream["codec_name"] == "h264"
    assert info.duration == pytest.approx(0.5, abs=0.1)


def test_real_render_with_audio(tmp_path: Path) -> None:
    project, output = render(tmp_path, True)
    info = probe(output)
    assert info.has_audio
    assert info.video_stream["codec_name"] == "h264"
    assert any(s["codec_name"] == "aac" for s in info.raw["streams"])
    assert (info.width, info.height) == project.output_size == (96, 128)
    assert info.duration == pytest.approx(project.output_duration, abs=0.15)


def test_real_render_without_audio(tmp_path: Path) -> None:
    project, output = render(tmp_path, False)
    info = probe(output)
    assert not info.has_audio
    assert (info.width, info.height) == (96, 128)
    assert info.duration == pytest.approx(project.output_duration, abs=0.15)
