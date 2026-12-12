"""Проверки ffprobe и представления метаданных."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from video_editor.media import MediaError, format_time, media_details, probe


def test_probe_and_details(tmp_path: Path) -> None:
    source = tmp_path / "input.mp4"
    subprocess.run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=25:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        "-shortest", str(source),
    ], check=True)
    info = probe(source)
    assert (info.width, info.height) == (64, 48)
    assert info.duration == pytest.approx(1, abs=0.1)
    assert info.has_audio
    details = media_details(info)
    for text in (
        str(source), "Размер:", "Длительность:", "ВИДЕОПОТОК",
        "АУДИОПОТОК", "h264", "sample_rate:", "channels:", "avg_frame_rate:",
    ):
        assert text in details


def test_missing_file_is_clear(tmp_path: Path) -> None:
    with pytest.raises(MediaError, match="Файл не найден"):
        probe(tmp_path / "missing.mp4")


def test_corrupted_file_is_clear(tmp_path: Path) -> None:
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"this is not a video")
    with pytest.raises(MediaError, match="Не удалось открыть видео"):
        probe(broken)


def test_missing_ffprobe_is_clear(monkeypatch) -> None:
    from video_editor.media import require_executable
    monkeypatch.setattr("video_editor.media.shutil.which", lambda name: None)
    with pytest.raises(MediaError, match="Не найден ffprobe"):
        require_executable("ffprobe")


@pytest.mark.parametrize("seconds, expected", [
    (0, "00:00:00.000"), (3661.234, "01:01:01.234"),
])
def test_format_time(seconds: float, expected: str) -> None:
    assert format_time(seconds) == expected
