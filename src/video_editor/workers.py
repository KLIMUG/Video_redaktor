"""Фоновый FFmpeg и атомарное сохранение результата."""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from video_editor.media import MediaError, probe


def temporary_output(target: str | Path) -> Path:
    """Временный MP4 в каталоге назначения: replace не пересекает файловые системы."""
    destination = Path(target).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    return destination.parent / f".{destination.stem}.{uuid.uuid4().hex}.tmp.mp4"


class RenderWorker(QThread):
    progress = Signal(float)
    succeeded = Signal(str)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, command: list[str], output: Path, duration: float,
                 destination: Path | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.command = command
        self.output = output
        self.destination = destination
        self.duration = duration
        self._cancelled = threading.Event()
        self._process: subprocess.Popen[str] | None = None
        self._succeeded = False
        self._lock = threading.Lock()

    def cancel(self) -> None:
        self._cancelled.set()
        with self._lock:
            if self._process and self._process.poll() is None:
                self._process.terminate()

    def kill(self) -> None:
        self._cancelled.set()
        with self._lock:
            if self._process and self._process.poll() is None:
                self._process.kill()

    def run(self) -> None:
        stderr_file = tempfile.TemporaryFile(mode="w+t", encoding="utf-8", errors="replace")
        try:
            with self._lock:
                if self._cancelled.is_set():
                    self.cancelled.emit()
                    return
                self._process = subprocess.Popen(
                    self.command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=stderr_file, text=True, errors="replace",
                )
            assert self._process.stdout is not None
            for line in self._process.stdout:
                key, _, value = line.strip().partition("=")
                if key in ("out_time_us", "out_time_ms") and self.duration > 0:
                    try:
                        # В текущих версиях FFmpeg оба этих ключа содержат микросекунды.
                        percentage = min(99.0, int(value) / 1_000_000 / self.duration * 100)
                        self.progress.emit(max(0.0, percentage))
                    except ValueError:
                        pass
            return_code = self._process.wait()
            if self._cancelled.is_set():
                self.cancelled.emit()
                return
            if return_code != 0:
                stderr_file.seek(0)
                details = stderr_file.read().strip()[-12_000:]
                raise RuntimeError(f"FFmpeg завершился с кодом {return_code}.\n{details}")
            if not self.output.is_file() or self.output.stat().st_size == 0:
                raise RuntimeError("FFmpeg не создал выходной файл.")
            if self.destination is not None:
                try:
                    probe(self.output)
                except MediaError as exc:
                    raise RuntimeError(
                        f"Проверка результата не пройдена; исходник не изменён.\n{exc}"
                    ) from exc
            self._succeeded = True
            if self.destination is not None:
                os.replace(self.output, self.destination)
                self.succeeded.emit(str(self.destination))
            else:
                self.succeeded.emit(str(self.output))
            self.progress.emit(100.0)
        except (OSError, RuntimeError) as exc:
            if not self._cancelled.is_set():
                self.failed.emit(str(exc))
        finally:
            stderr_file.close()
            if not self._succeeded or self.destination is not None:
                self.output.unlink(missing_ok=True)
