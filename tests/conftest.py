"""Автоматические проверки основного окна без реального VLC."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class FakePlayer(QObject):
    time_changed = Signal(float)
    playback_changed = Signal(bool)
    finished = Signal()
    error = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.position = 0.0
        self.duration = 0.0
        self.playing = False
        self.rate = 1.0
        self.volume = 100
        self.loaded: list[Path] = []
        self.stopped = False

    def load(self, path: str | Path, autoplay: bool = True,
             width: int | None = None, height: int | None = None) -> None:
        self.loaded.append(Path(path))
        self.playing = autoplay
        self.position = 0
        self.playback_changed.emit(autoplay)

    def toggle_pause(self) -> None:
        self.playing = not self.playing
        self.playback_changed.emit(self.playing)

    def seek(self, seconds: float) -> None:
        self.position = seconds
        self.time_changed.emit(seconds)

    def skip(self, delta: float) -> None:
        self.seek(max(0, self.position + delta))

    def set_rate(self, rate: float) -> None:
        self.rate = rate

    def set_volume(self, volume: int) -> None:
        self.volume = volume

    def pause(self) -> None:
        self.playing = False

    def stop(self) -> None:
        self.playing = False

    def shutdown(self) -> None:
        self.stopped = True


@pytest.fixture(scope="session")
def app() -> Any:
    return QApplication.instance() or QApplication([])
