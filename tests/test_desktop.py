"""Проверки установки пользовательского desktop-файла."""

from __future__ import annotations

import stat
from pathlib import Path

from scripts.install_desktop import DESKTOP_ID, desktop_entry, install


def test_desktop_entry_opens_one_video_in_current_environment(tmp_path: Path) -> None:
    executable = tmp_path / 'environment $`"/python'
    entry = desktop_entry(executable)
    assert 'Exec="' + str(executable).replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$") + '" -m video_editor %f' in entry
    assert "Terminal=false" in entry
    assert "video/mp4;video/x-matroska;" in entry


def test_install_is_atomic_and_does_not_require_system_utilities(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setattr("scripts.install_desktop.shutil.which", lambda name: None)
    destination = install(tmp_path / "applications", Path("/usr/bin/python3"))
    assert destination == tmp_path / "applications" / f"{DESKTOP_ID}.desktop"
    assert destination.read_text(encoding="utf-8").startswith("[Desktop Entry]")
    assert stat.S_IMODE(destination.stat().st_mode) == 0o644
    assert list(destination.parent.glob("*.tmp")) == []
