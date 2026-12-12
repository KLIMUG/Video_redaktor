"""Проверки выбора видеовывода и программного приёма кадров VLC."""

from __future__ import annotations

import ctypes
from pathlib import Path
from types import SimpleNamespace

import pytest
import vlc
from PySide6.QtCore import QObject
from PySide6.QtGui import QImage

from video_editor.player import PlayerError, VlcPlayer, _SoftwareVideoOutput, native_video_output_available


def test_native_x11_output_detection(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("VLC_PLUGIN_PATH", raising=False)
    monkeypatch.setattr("video_editor.player.sysconfig.get_config_var", lambda name: "x86_64-linux-gnu")
    monkeypatch.setattr("video_editor.player.Path.is_file", lambda path: path.name == "libxcb_window_plugin.so")
    assert native_video_output_available(SimpleNamespace(plugin_path=None))
    monkeypatch.setattr("video_editor.player.Path.is_file", lambda path: False)
    assert not native_video_output_available(SimpleNamespace(plugin_path=None))
    monkeypatch.setenv("VLC_PLUGIN_PATH", str(tmp_path / "custom-plugins"))
    assert not native_video_output_available(SimpleNamespace(plugin_path=None))


def test_software_video_callbacks_preserve_rgb24_colors(app: QObject) -> None:
    class FakeNativePlayer:
        def video_set_callbacks(self, lock, unlock, display, opaque) -> None:
            self.lock, self.unlock, self.display = lock, unlock, display

        def video_set_format(self, chroma, width, height, pitch) -> None:
            self.format = (chroma, width, height, pitch)

    native_player = FakeNativePlayer()
    output = _SoftwareVideoOutput(native_player, vlc, app)
    output.prepare(3, 2)
    assert native_player.format == ("RV24", 3, 2, 9)
    planes = (ctypes.c_void_p * 3)()
    picture = output._lock(None, planes)
    assert picture is not None and planes[0] == picture and picture % 32 == 0
    # RV24 в vmem передаёт три последовательных байта R, G, B, без alpha.
    ctypes.memmove(picture, bytes((0x33, 0x66, 0x99, 0xFF, 0x00, 0x00)), 6)
    received: list[QImage] = []
    output.frame_ready.connect(received.append)
    output._unlock(None, picture, planes)
    output._display(None, picture)
    assert len(received) == 1
    image = received[0]
    assert (image.width(), image.height()) == (3, 2)
    # Qt выравнивает строки собственной копии; исходный pitch сохраняет 9 байт.
    assert image.bytesPerLine() >= 9
    assert image.pixelColor(0, 0).name() == "#336699"
    assert image.pixelColor(1, 0).name() == "#ff0000"
    ctypes.memset(picture, 0, 6)
    assert image.pixelColor(0, 0).name() == "#336699"
    output.clear()
    assert output._lock(None, planes) is None
    output.prepare(3, 2)
    output.clear()


def test_vlc_disables_hardware_frames_and_increases_file_cache_for_vmem(
    app: QObject, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import video_editor.player as player_module

    instances = []

    class FakeMedia:
        def __init__(self) -> None:
            self.options: list[str] = []

        def add_option(self, option: str) -> None:
            self.options.append(option)

    class FakeMediaPlayer:
        def video_set_callbacks(self, *args) -> None:
            pass

        def video_set_format(self, *args) -> None:
            pass

        def set_media(self, media) -> None:
            self.media = media

        def audio_set_volume(self, volume: int) -> None:
            pass

        def set_rate(self, rate: float) -> None:
            pass

        def stop(self) -> None:
            pass

        def release(self) -> None:
            pass

    class FakeInstance:
        def __init__(self) -> None:
            self.media = FakeMedia()
            self.paths: list[Path] = []

        def media_new_path(self, path: str | Path) -> FakeMedia:
            self.paths.append(Path(path))
            return self.media

        def media_player_new(self):
            return FakeMediaPlayer()

        def release(self) -> None:
            pass

    def fake_instance(*options: str) -> FakeInstance:
        instances.append((options, FakeInstance()))
        return instances[-1][1]

    monkeypatch.setattr(player_module, "native_video_output_available", lambda vlc: False)
    monkeypatch.setattr(vlc, "Instance", fake_instance)
    player = player_module.VlcPlayer()
    try:
        gvfs_path = Path(
            "/run/user/1000/gvfs/smb-share:server=192.168.1.121,share=bulk/"
            "Maxim/С камеры/Со шлема/2026/16 июля/DJI_20260716182130_0144_D.MP4"
        )
        player.attach(SimpleNamespace(set_frame=lambda frame: None))
        player.load(gvfs_path, autoplay=False, width=2, height=2)
        options, instance = instances[0]
        assert options == (
            "--no-video-title-show", "--quiet", "--file-caching=3000", "--avcodec-hw=",
        )
        assert instance.media.options == [":avcodec-hw=none"]
        assert instance.paths == [gvfs_path]
    finally:
        player.shutdown()


class EndedNativePlayer:
    def __init__(self) -> None:
        self.state = vlc.State.Ended
        self.time = 3000
        self.stop_calls = 0
        self.play_calls = 0
        self.pauses: list[int] = []

    def get_state(self):
        return self.state

    def get_length(self) -> int:
        return 3000

    def get_time(self) -> int:
        return self.time

    def stop(self) -> None:
        self.stop_calls += 1

    def play(self) -> int:
        self.play_calls += 1
        self.state = vlc.State.Opening
        self.time = 0
        return 0

    def set_pause(self, paused: int) -> None:
        self.pauses.append(paused)
        self.state = vlc.State.Paused if paused else vlc.State.Playing

    def set_time(self, milliseconds: int) -> None:
        self.time = milliseconds

    def set_rate(self, rate: float) -> None:
        pass

    def release(self) -> None:
        pass


def test_end_restarts_paused_at_first_second(app: QObject) -> None:
    player = VlcPlayer()
    native = EndedNativePlayer()
    player._player.release()
    player._player = native
    try:
        player._poll()
        assert (native.stop_calls, native.play_calls) == (1, 1)
        player._poll()
        assert native.pauses == [1]
        assert native.time == 1000
        assert player._ended
        assert player.position == 1.0
    finally:
        player.shutdown()


def test_seek_after_end_restarts_at_requested_position(app: QObject) -> None:
    player = VlcPlayer()
    native = EndedNativePlayer()
    player._player.release()
    player._player = native
    try:
        player._poll()
        player.seek(6.25)
        assert (native.stop_calls, native.play_calls) == (2, 2)
        player._poll()
        assert native.pauses == [0]
        assert native.time == 6250
        assert not player._ended
        assert player.position == 6.25
    finally:
        player.shutdown()


@pytest.mark.parametrize("width, height", [(0, 240), (320, 0), (-1, 240)])
def test_software_video_rejects_invalid_dimensions(app: QObject, width: int, height: int) -> None:
    class FakeNativePlayer:
        def video_set_callbacks(self, *args) -> None:
            pass

    output = _SoftwareVideoOutput(FakeNativePlayer(), vlc, app)
    with pytest.raises(PlayerError, match="размеры"):
        output.prepare(width, height)
