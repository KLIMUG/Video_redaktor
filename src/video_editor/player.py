"""Тонкий адаптер libVLC, изолированный от остального приложения."""

from __future__ import annotations

import ctypes
import os
import sys
import sysconfig
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QImage


def _vlc_plugin_directory(vlc: Any) -> Path:
    configured = getattr(vlc, "plugin_path", None) or os.environ.get("VLC_PLUGIN_PATH")
    if configured:
        root = Path(configured)
    else:
        architecture = sysconfig.get_config_var("MULTIARCH")
        root = Path("/usr/lib") / str(architecture) / "vlc" if architecture else Path("/usr/lib/vlc")
    return root if root.name == "plugins" else root / "plugins"


def native_video_output_available(vlc: Any) -> bool:
    """Есть ли у установленной libVLC нативный модуль встраивания в X11."""
    directory = _vlc_plugin_directory(vlc) / "video_output"
    return any((directory / f"lib{name}_plugin.so").is_file()
               for name in ("xcb_window", "xcb_x11", "xcb_xv"))


class _SoftwareVideoOutput(QObject):
    """Потокобезопасный приёмник RGB24-кадров штатного VLC vmem."""

    frame_ready = Signal(QImage)

    def __init__(self, player: Any, vlc: Any, parent: QObject) -> None:
        super().__init__(parent)
        self._player = player
        self._guard = threading.Lock()
        self._buffers: list[tuple[Any, int]] = []
        self._buffer_index = 0
        self._pending_frames: dict[int, QImage] = {}
        self._width = 0
        self._height = 0
        self._pitch = 0
        # Сохраняем ctypes-обёртки: VLC не владеет Python-объектами callback.
        self._lock_callback = vlc.CallbackDecorators.VideoLockCb(self._lock)
        self._unlock_callback = vlc.CallbackDecorators.VideoUnlockCb(self._unlock)
        self._display_callback = vlc.CallbackDecorators.VideoDisplayCb(self._display)
        player.video_set_callbacks(
            self._lock_callback, self._unlock_callback, self._display_callback, None,
        )

    def prepare(self, width: int, height: int) -> None:
        """Задать статический RGB24-формат до открытия конкретного файла."""
        if width <= 0 or height <= 0:
            raise PlayerError("Некорректные размеры видеокадра.")
        pitch = width * 3
        try:
            buffers: list[tuple[Any, int]] = []
            for _ in range(3):
                storage = (ctypes.c_ubyte * (pitch * height + 31))()
                address = (ctypes.addressof(storage) + 31) & ~31
                buffers.append((storage, address))
        except (MemoryError, OverflowError, ValueError) as exc:
            raise PlayerError("Недостаточно памяти для показа этого видео.") from exc
        self.clear()
        with self._guard:
            self._width, self._height, self._pitch = width, height, pitch
            self._buffers = buffers
        self._player.video_set_format("RV24", width, height, pitch)

    def _lock(self, _opaque: Any, planes: Any) -> int | None:
        with self._guard:
            if not self._buffers:
                return None
            buffer, address = self._buffers[self._buffer_index]
            self._buffer_index = (self._buffer_index + 1) % len(self._buffers)
            planes[0] = address
            return address

    def _unlock(self, _opaque: Any, picture: int | None, _planes: Any) -> None:
        if not picture:
            return
        with self._guard:
            if not self._width or not self._height:
                return
            # VLC разрешает читать кадр после unlock; QImage должен владеть копией.
            pixels = ctypes.string_at(picture, self._pitch * self._height)
            self._pending_frames[picture] = QImage(
                pixels, self._width, self._height, self._pitch,
                QImage.Format.Format_RGB888,
            ).copy()

    def _display(self, _opaque: Any, picture: int | None) -> None:
        if not picture:
            return
        with self._guard:
            frame = self._pending_frames.pop(picture, None)
        if frame is not None:
            self.frame_ready.emit(frame)

    def _cleanup(self, _opaque: Any) -> None:
        self.clear()

    def clear(self) -> None:
        with self._guard:
            self._buffers.clear()
            self._pending_frames.clear()
            self._width = self._height = self._pitch = 0


class PlayerError(Exception):
    """Ошибка инициализации или воспроизведения libVLC."""


class VlcPlayer(QObject):
    time_changed = Signal(float)
    playback_changed = Signal(bool)
    finished = Signal()
    error = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._software_output: _SoftwareVideoOutput | None = None
        try:
            import vlc
            self._vlc: Any = vlc
            self._software_enabled = (
                sys.platform.startswith("linux")
                and not native_video_output_available(vlc)
            )
            options = ["--no-video-title-show", "--quiet", "--file-caching=3000"]
            if self._software_enabled:
                # Пустой список модулей не даёт VLC выбирать аппаратный VAO0,
                # преобразование которого в RGB повреждает кадры HEVC.
                options.append("--avcodec-hw=")
            self._instance = vlc.Instance(*options)
            if self._instance is None:
                raise RuntimeError("vlc.Instance вернул None")
            self._player = self._instance.media_player_new()
        except (OSError, RuntimeError, AttributeError, NotImplementedError, NameError) as exc:
            raise PlayerError(
                "Не удалось загрузить libVLC. В Debian установите пакеты "
                "libvlc5, libvlc-bin и vlc-plugin-base."
            ) from exc
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._poll)
        self._duration = 0.0
        self._volume = 100
        self._rate = 1.0
        self._widget: Any = None
        self._ended = False
        self._restart_position: int | None = None
        self._pause_after_restart = True

    def attach(self, widget: Any) -> None:
        self._widget = widget
        if self._software_enabled:
            # В минимальной установке Debian нет XCB/XVideo: звук работает,
            # но нативная поверхность остаётся чёрной. Используем штатный vmem.
            self._software_output = _SoftwareVideoOutput(self._player, self._vlc, self)
            self._software_output.frame_ready.connect(
                widget.set_frame, Qt.ConnectionType.QueuedConnection,
            )
            return
        wid = int(widget.winId())
        if sys.platform.startswith("linux"):
            self._player.set_xwindow(wid)
        elif sys.platform == "win32":
            self._player.set_hwnd(wid)
        elif sys.platform == "darwin":
            self._player.set_nsobject(wid)

    def load(self, path: str | Path, autoplay: bool = True,
             width: int | None = None, height: int | None = None) -> None:
        self.stop()
        # GVFS-пути SMB содержат ':'; media_new() ошибочно считает их URL.
        media = self._instance.media_new_path(path)
        if self._software_output is not None:
            if width is None or height is None:
                raise PlayerError("Для программного вывода нужны размеры видеокадра.")
            self._software_output.prepare(width, height)
            media.add_option(":avcodec-hw=none")
        self._player.set_media(media)
        self._duration = 0.0
        self._ended = False
        self._restart_position = None
        self._player.audio_set_volume(self._volume)
        self._player.set_rate(self._rate)
        self._timer.start()
        if autoplay:
            if self._player.play() == -1:
                raise PlayerError("libVLC не смог начать воспроизведение файла.")
            QTimer.singleShot(200, self._restore_rate)
        self.playback_changed.emit(autoplay)

    def _restore_rate(self) -> None:
        self._player.set_rate(self._rate)

    def _poll(self) -> None:
        state = self._player.get_state()
        if state == self._vlc.State.Error:
            self._timer.stop()
            self._restart_position = None
            self.error.emit("VLC сообщил об ошибке воспроизведения.")
            return
        # После Ended VLC требует stop() и нового play(). Позицию можно
        # установить на следующем проходе таймера, когда поток уже открывается.
        if self._restart_position is not None:
            self._player.set_pause(int(self._pause_after_restart))
            self._player.set_time(self._restart_position)
            self.time_changed.emit(self._restart_position / 1000)
            self.playback_changed.emit(not self._pause_after_restart)
            self._restart_position = None
        length = self._player.get_length()
        if length > 0:
            self._duration = length / 1000
        position = self._player.get_time()
        if position >= 0:
            self.time_changed.emit(position / 1000)
        if state == self._vlc.State.Ended and not self._ended:
            self._ended = True
            self.finished.emit()
            self._restart_at(1000, pause=True)

    def _restart_at(self, milliseconds: int, pause: bool) -> None:
        """Перезапустить текущий поток: из Ended один play() не работает."""
        self._restart_position = max(0, milliseconds)
        self._pause_after_restart = pause
        self._player.stop()
        if self._player.play() == -1:
            self._restart_position = None
            self._timer.stop()
            self.error.emit("VLC не смог возобновить воспроизведение после перемотки.")
            return
        self._restore_rate()
        self._timer.start()

    def toggle_pause(self) -> None:
        if self._ended:
            self._ended = False
            self._restart_at(1000, pause=False)
            self.playback_changed.emit(True)
            return
        self._player.pause()
        self._timer.start()
        self.playback_changed.emit(bool(self._player.is_playing()))

    def play(self) -> None:
        if self._ended:
            self._ended = False
            self._restart_at(1000, pause=False)
        else:
            self._player.play()
            self._restore_rate()
            self._timer.start()
        self.playback_changed.emit(True)

    def pause(self) -> None:
        if self._ended and self._restart_position is not None:
            self._pause_after_restart = True
        self._player.set_pause(1)
        self.playback_changed.emit(False)

    def stop(self) -> None:
        self._timer.stop()
        self._ended = False
        self._restart_position = None
        self._player.stop()
        if self._software_output is not None:
            self._software_output.clear()
        self.playback_changed.emit(False)

    def seek(self, seconds: float) -> None:
        milliseconds = max(0, round(seconds * 1000))
        if self._ended:
            self._ended = False
            self._restart_at(milliseconds, pause=False)
        else:
            self._player.set_time(milliseconds)
        self.time_changed.emit(milliseconds / 1000)

    def skip(self, delta: float) -> None:
        self.seek(max(0.0, self.position + delta))

    @property
    def position(self) -> float:
        milliseconds = int(self._player.get_time())
        return max(0.0, milliseconds / 1000)

    @property
    def duration(self) -> float:
        return self._duration

    def set_rate(self, rate: float) -> None:
        self._rate = rate
        self._player.set_rate(rate)

    def set_volume(self, volume: int) -> None:
        self._volume = volume
        self._player.audio_set_volume(volume)

    def shutdown(self) -> None:
        self._timer.stop()
        self._player.stop()
        self._player.release()
        self._instance.release()
