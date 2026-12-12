"""Точка входа: python -m video_editor [видео]."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from video_editor.main_window import MainWindow


def main() -> int:
    parser = argparse.ArgumentParser(description="Видеоплеер и редактор")
    parser.add_argument("video", nargs="?", type=Path, help="видеофайл")
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Видеоредактор")
    app.setOrganizationName("Reasonix")
    window = MainWindow(args.video)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
