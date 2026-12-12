#!/usr/bin/env python3
"""Установить пользовательский .desktop-файл без изменения ассоциаций по умолчанию."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

DESKTOP_ID = "reasonix-video-editor"
MIME_TYPES = (
    "video/mp4",
    "video/x-matroska",
    "video/x-msvideo",
    "video/quicktime",
    "video/webm",
    "video/mpeg",
    "video/x-ms-wmv",
    "video/x-flv",
    "video/mp2t",
)


def quote_exec_argument(value: str) -> str:
    """Экранирование аргумента Exec по спецификации Desktop Entry."""
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("`", "\\`")
        .replace("$", "\\$")
    )
    return f'"{escaped}"'


def desktop_entry(executable: Path) -> str:
    """Сформировать запись, запускающую интерпретатор текущего окружения."""
    python = executable.expanduser().resolve()
    return "\n".join((
        "[Desktop Entry]",
        "Type=Application",
        "Version=1.5",
        "Name=Видеоредактор",
        "GenericName=Видеоплеер и редактор",
        "Comment=Просмотр и редактирование видео на Python, VLC и FFmpeg",
        f"Exec={quote_exec_argument(str(python))} -m video_editor %f",
        f"TryExec={python}",
        "Icon=video-x-generic",
        "Terminal=false",
        "StartupNotify=true",
        "Categories=AudioVideo;Video;Player;",
        f"MimeType={';'.join(MIME_TYPES)};",
        "",
    ))


def install(applications_dir: Path, executable: Path) -> Path:
    """Установить .desktop-файл атомарно и обновить кеш, если утилита доступна."""
    applications_dir.mkdir(parents=True, exist_ok=True)
    destination = applications_dir / f"{DESKTOP_ID}.desktop"
    temporary = applications_dir / f".{DESKTOP_ID}.{os.getpid()}.tmp"
    try:
        temporary.write_text(desktop_entry(executable), encoding="utf-8")
        temporary.chmod(0o644)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    updater = shutil.which("update-desktop-database")
    if updater:
        subprocess.run(
            [updater, str(applications_dir)], check=False,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--applications-dir", type=Path,
        default=Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "applications",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()
    if Path(sys.prefix).resolve() == Path(sys.base_prefix).resolve():
        parser.error("запустите установщик из .venv: .venv/bin/python scripts/install_desktop.py")
    destination = install(args.applications_dir, Path(sys.executable))
    print(f"Установлено: {destination}")
    print(
        "Чтобы сделать программу основной для MP4, выполните:\n"
        f"xdg-mime default {DESKTOP_ID}.desktop video/mp4"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
