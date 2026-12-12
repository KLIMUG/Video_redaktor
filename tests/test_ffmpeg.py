"""Проверки построения FFmpeg-команд и атомарного сохранения."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from video_editor.ffmpeg import _atempo, build_filter_graph, build_render_command
from video_editor.media import MediaError, MediaInfo, probe
from video_editor.timeline import Crop, Project
from video_editor.workers import RenderWorker, temporary_output


def make_project(audio: bool = True) -> Project:
    return Project.from_media(MediaInfo(
        Path("source.mp4"), 10, 320, 240, audio,
        {"streams": [{"codec_type": "video", "width": 320, "height": 240}]},
    ))


def test_filter_graph_combines_edits() -> None:
    project = make_project()
    project.trim(1, 9)
    project.cut(3, 4)
    project.speed(5, 7, 2)
    project.color(5, 6, 0.2, 1.3, 0.6)
    project.set_crop(Crop(10, 20, 160, 120))
    project.set_rotation(90)
    graph, has_audio = build_filter_graph(project)
    assert has_audio
    for text in (
        "trim=start=1.000:end=3.000", "trim=start=4.000:end=5.000",
        "setpts=(PTS-STARTPTS)/2.000000000", "atempo=2.000000000",
        "eq=brightness=0.200000:contrast=1.300000:saturation=0.600000",
        "concat=n=", "crop=160:120:10:20", "transpose=clock", "format=yuv420p",
    ):
        assert text in graph


def test_filter_graph_without_audio() -> None:
    project = make_project(False)
    project.cut(2, 3)
    graph, has_audio = build_filter_graph(project)
    assert not has_audio
    assert "atrim" not in graph
    assert "concat=n=2:v=1:a=0" in graph


@pytest.mark.parametrize("factor", [0.05, 0.25, 0.5, 1, 2, 3, 16])
def test_audio_speed_chain(factor: float) -> None:
    chain = _atempo(factor)
    assert "atempo=" in chain
    assert chain.count("atempo=") >= 1


def test_command_has_no_shell_and_safe_output(tmp_path: Path) -> None:
    source = tmp_path / "video ; weird.mp4"
    source.write_bytes(b"source")
    project = make_project()
    project.source_path = source
    output = tmp_path / "result.mp4"
    command = build_render_command(source, project, output)
    assert isinstance(command, list)
    assert "shell=True" not in command
    assert "-shell" not in command
    assert command[command.index("-c:v") + 1] == "libx264"
    assert command[command.index("-c:a") + 1] == "aac"
    assert command[-1] == str(output.resolve())
    with pytest.raises(ValueError, match="отличаться"):
        build_render_command(source, project, source)


def test_worker_progress_uses_ffmpeg_microseconds(tmp_path: Path) -> None:
    output = tmp_path / "result.mp4"
    script = (
        "import sys; "
        "print('out_time_us=1000000', flush=True); "
        "print('out_time_us=2500000', flush=True); "
        f"open({str(output)!r}, 'wb').write(b'rendered')"
    )
    worker = RenderWorker([sys.executable, "-c", script], output, 10)
    progress = Mock()
    worker.progress.connect(progress)
    worker.run()
    assert call(10.0) in progress.call_args_list
    assert call(25.0) in progress.call_args_list
    assert progress.call_args_list[-1] == call(100.0)


def test_worker_cancel_terminates_process_and_removes_partial_output(app, tmp_path: Path) -> None:
    output = temporary_output(tmp_path / "result.mp4")
    script = (
        "import time; "
        f"open({str(output)!r}, 'wb').write(b'partial'); "
        "print('ready', flush=True); time.sleep(30)"
    )
    worker = RenderWorker([sys.executable, "-c", script], output, 30)
    cancelled = Mock()
    failed = Mock()
    worker.cancelled.connect(cancelled)
    worker.failed.connect(failed)
    worker.start()
    deadline = time.monotonic() + 10
    while worker._process is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert worker._process is not None
    worker.cancel()
    assert worker.wait(10_000)
    app.processEvents()
    assert worker._process.poll() is not None
    assert not output.exists()
    cancelled.assert_called_once()
    failed.assert_not_called()


def test_worker_does_not_replace_source_on_failure(tmp_path: Path) -> None:
    source = tmp_path / "original.mp4"
    source.write_bytes(b"ORIGINAL")
    output = temporary_output(source)
    worker = RenderWorker([
        "/usr/bin/python3", "-c", "import sys; sys.exit(2)",
    ], output, 1, source)
    failed = Mock()
    succeeded = Mock()
    worker.failed.connect(failed)
    worker.succeeded.connect(succeeded)
    worker.run()
    assert source.read_bytes() == b"ORIGINAL"
    assert not output.exists()
    failed.assert_called_once()
    succeeded.assert_not_called()


def test_worker_replaces_source_only_after_valid_render(tmp_path: Path) -> None:
    source = tmp_path / "original.mp4"
    source.write_bytes(b"ORIGINAL")
    output = temporary_output(source)
    script = (
        "import subprocess; "
        f"subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', "
        f"'-f', 'lavfi', '-i', 'testsrc2=size=64x48:rate=10:duration=0.2', "
        f"'-c:v', 'libx264', '-pix_fmt', 'yuv420p', {str(output)!r}], check=True)"
    )
    worker = RenderWorker(["/usr/bin/python3", "-c", script], output, 0.2, source)
    succeeded = Mock()
    failed = Mock()
    worker.succeeded.connect(succeeded)
    worker.failed.connect(failed)
    worker.run()
    failed.assert_not_called()
    succeeded.assert_called_once_with(str(source))
    assert probe(source).duration > 0
    assert not output.exists()
