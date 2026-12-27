"""Проверки элементов плеера с тестовым, не настоящим VLC."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QDir
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFileSystemModel, QMessageBox, QPlainTextEdit,
)

from video_editor.main_window import MainWindow, VIDEO_FILTER
from video_editor.media import MediaInfo
from video_editor.timeline import Crop


def media_for(path: Path, duration: float = 12.5) -> MediaInfo:
    return MediaInfo(path, duration, 320, 240, True, {
        "format": {"duration": str(duration), "format_name": "mov,mp4"},
        "streams": [{"codec_type": "video", "width": 320, "height": 240}],
    })


def test_uppercase_mp4_is_listed_in_open_dialog(app, tmp_path: Path) -> None:
    filename = "DJI_20260309162037_0093_D.MP4"
    (tmp_path / filename).touch()
    assert "*.mp4" in VIDEO_FILTER and "*.MP4" in VIDEO_FILTER
    dialog = QFileDialog()
    dialog.setOption(QFileDialog.Option.DontUseNativeDialog)
    dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
    dialog.setNameFilters(VIDEO_FILTER.split(";;"))
    dialog.setNameFilter(VIDEO_FILTER.split(";;")[0])
    model = dialog.findChild(QFileSystemModel)
    assert model is not None
    model.setRootPath(str(tmp_path))
    model.setFilter(QDir.Filter.Files | QDir.Filter.NoDotAndDotDot)
    while model.canFetchMore(model.index(str(tmp_path))):
        model.fetchMore(model.index(str(tmp_path)))
    QApplication.processEvents()
    assert model.rowCount(model.index(str(tmp_path))) == 1
    assert model.index(0, 0, model.index(str(tmp_path))).data() == filename
    assert QDir.match("*.MP4", filename)


def test_playback_controls_and_time(app, tmp_path, monkeypatch) -> None:
    from tests.conftest import FakePlayer
    media = media_for(tmp_path / "movie.mp4")
    monkeypatch.setattr("video_editor.main_window.probe", lambda path: media)
    player = FakePlayer()
    window = MainWindow(player_factory=lambda: player)
    try:
        assert window.open_file(media.path)
        assert player.loaded == [media.path]
        assert window.duration_label.text() == "00:00:12"
        assert window.seek_slider.maximum() == 12_500
        player.position = 3.456
        player.time_changed.emit(3.456)
        assert window.position_label.text() == "00:00:03"
        assert window.seek_slider.value() == 3_456
        window.forward_button.click()
        assert player.position == 8.456
        window.back_button.click()
        assert player.position == pytest.approx(3.456, abs=0.000001)
        window.seek_slider.setValue(5_250)
        window.seek_slider.sliderMoved.emit(5_250)
        assert player.position == 5.25
        window.play_button.click()
        assert not player.playing
        window.play_button.click()
        assert player.playing
    finally:
        window.close()


def test_finished_keeps_normal_play_button(app, tmp_path, monkeypatch) -> None:
    from tests.conftest import FakePlayer
    media = media_for(tmp_path / "movie.mp4")
    monkeypatch.setattr("video_editor.main_window.probe", lambda path: media)
    player = FakePlayer()
    window = MainWindow(player_factory=lambda: player)
    try:
        window.open_file(media.path)
        player.playing = False
        player.playback_changed.emit(False)
        player.finished.emit()
        assert window.play_button.text() == ""
        play_image = window.play_button.icon().pixmap(18, 18).toImage()
        assert not play_image.isNull()
        window.play_button.click()
        assert window.play_button.text() == ""
        pause_image = window.play_button.icon().pixmap(18, 18).toImage()
        assert pause_image != play_image
        window._playback_changed(False)
        assert window.play_button.icon().pixmap(18, 18).toImage() == play_image
    finally:
        window.close()


def test_playback_rates_volume_and_mute(app, tmp_path, monkeypatch) -> None:
    from tests.conftest import FakePlayer
    media = media_for(tmp_path / "movie.mp4")
    monkeypatch.setattr("video_editor.main_window.probe", lambda path: media)
    player = FakePlayer()
    window = MainWindow(player_factory=lambda: player)
    try:
        window.open_file(media.path)
        assert [window.rate_combo.itemData(i) for i in range(window.rate_combo.count())] == [
            0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0,
        ]
        window.rate_combo.setCurrentIndex(9)
        assert player.rate == 3.0
        assert window.volume_slider.minimum() == 0
        assert window.volume_slider.maximum() == 150
        window.volume_slider.setValue(150)
        assert player.volume == 150
        window.mute_button.setChecked(True)
        assert player.volume == 0
        window.mute_button.setChecked(False)
        assert player.volume == 150
    finally:
        window.close()


def test_information_dialog(app, tmp_path, monkeypatch) -> None:
    from tests.conftest import FakePlayer
    media = media_for(tmp_path / "movie.mp4")
    monkeypatch.setattr("video_editor.main_window.probe", lambda path: media)
    monkeypatch.setattr("video_editor.main_window.media_details", lambda info: "Длительность: 12,5 с\nВидео: h264")
    window = MainWindow(player_factory=FakePlayer)
    try:
        window.open_file(media.path)
        window.info_button.click()
        dialog = window.info_dialog
        assert dialog is not None
        assert "movie.mp4" in dialog.windowTitle()
        assert "Видео: h264" in dialog.findChild(QPlainTextEdit).toPlainText()
    finally:
        window.close()


def test_missing_vlc_keeps_file_and_editor_available(app, tmp_path, monkeypatch) -> None:
    media = media_for(tmp_path / "movie.mp4")
    monkeypatch.setattr("video_editor.main_window.probe", lambda path: media)
    warnings = []
    monkeypatch.setattr(
        "video_editor.main_window.QMessageBox.warning",
        lambda *args: warnings.append(args[2]),
    )

    def missing_vlc():
        raise OSError("libvlc.so.5: cannot open shared object file")

    window = MainWindow(player_factory=missing_vlc)
    try:
        assert window.open_file(media.path)
        assert window.source_media == media
        assert window.project is not None
        assert not window.play_button.isEnabled()
        assert window.info_button.isEnabled()
        assert window.editor_panel.isEnabled()
        assert "libvlc.so.5" in warnings[0]
    finally:
        window.close()


def test_preview_range_loads_temporary_video_and_returns_to_source(
    app, tmp_path, monkeypatch,
) -> None:
    from tests.conftest import FakePlayer
    source = tmp_path / "movie.mp4"
    media = media_for(source, duration=10)
    monkeypatch.setattr(
        "video_editor.main_window.probe",
        lambda path: media_for(Path(path), duration=2)
        if Path(path).name == "preview.mp4" else media,
    )
    player = FakePlayer()
    window = MainWindow(player_factory=lambda: player)
    try:
        window.open_file(source)
        panel = window.editor_panel
        panel.enabled.setChecked(True)
        panel.start.setText("00:00:02.000")
        panel.end.setText("00:00:04.000")
        panel.preview_scope.setCurrentIndex(panel.preview_scope.findData("range"))
        player.seek(3.25)
        render_calls = []

        def finish_preview(project, destination, title, export=False) -> None:
            render_calls.append((project, destination, title, export))
            destination.write_bytes(b"temporary preview")
            window._load_preview(destination)

        monkeypatch.setattr(window, "_start_render", finish_preview)
        panel.preview_button.click()
        assert len(render_calls) == 1
        preview_project, preview_path, title, export = render_calls[0]
        assert (preview_project.trim_start_ms, preview_project.trim_end_ms) == (2000, 4000)
        assert preview_path == Path(window.temp_dir.name) / "preview.mp4"
        assert not export
        assert window.previewing
        assert player.loaded == [source, preview_path]
        assert window.duration_label.text() == "00:00:02"
        assert "Предпросмотр" in window.mode_label.text()
        assert window.return_source_button.isVisibleTo(window)
        assert window.project.trim_start_ms == 0
        window.return_to_source()
        assert not window.previewing
        assert window.media == media
        assert player.position == pytest.approx(3.25)
        assert not preview_path.exists()
        assert player.loaded == [source, preview_path, source]
    finally:
        window.close()


def test_save_as_and_overwrite_confirmation(app, tmp_path, monkeypatch) -> None:
    from tests.conftest import FakePlayer
    source = tmp_path / "original.mp4"
    source.write_bytes(b"ORIGINAL")
    media = media_for(source, duration=10)
    monkeypatch.setattr("video_editor.main_window.probe", lambda path: media)
    destination = tmp_path / "edited.mp4"
    monkeypatch.setattr(
        "video_editor.main_window.QFileDialog.getSaveFileName",
        lambda *args, **kwargs: (str(destination), "MP4 (*.mp4)"),
    )
    window = MainWindow(player_factory=FakePlayer)
    try:
        window.open_file(source)
        renders = []
        monkeypatch.setattr(
            window, "_start_render",
            lambda project, target, title, export=False: renders.append(
                (project, target, title, export)
            ),
        )
        window.save_as()
        assert len(renders) == 1
        project, target, title, export = renders[0]
        assert project == window.project and project is not window.project
        assert target == destination and export
        assert title == "Экспорт видео"

        destination = source
        confirmations = [QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Yes]
        monkeypatch.setattr(
            "video_editor.main_window.QMessageBox.warning",
            lambda *args, **kwargs: confirmations.pop(0),
        )
        window.save_as()
        assert len(renders) == 1
        window.overwrite_source()
        assert len(renders) == 2
        assert renders[-1][1:] == (source, "Перезапись исходника", True)
        assert source.read_bytes() == b"ORIGINAL"
    finally:
        window.close()


def test_editor_crop_preset_fields_and_rotation(app, tmp_path, monkeypatch) -> None:
    from tests.conftest import FakePlayer
    media = media_for(tmp_path / "movie.mp4", duration=10)
    monkeypatch.setattr("video_editor.main_window.probe", lambda path: media)
    window = MainWindow(player_factory=FakePlayer)
    try:
        window.open_file(media.path)
        panel = window.editor_panel
        panel.enabled.setChecked(True)
        square_index = panel.crop_preset.findText("1:1")
        panel.crop_preset.setCurrentIndex(square_index)
        panel.crop_preset_button.click()
        assert window.project.crop == Crop(40, 0, 240, 240)
        assert (panel.crop_x.value(), panel.crop_y.value(),
                panel.crop_width.value(), panel.crop_height.value()) == (40, 0, 240, 240)
        panel.rotation.setCurrentIndex(panel.rotation.findData(90))
        assert window.project.rotation == 90
        assert window.project.output_size == (240, 240)
        panel.crop_width.setValue(160)
        panel.crop_height.setValue(120)
        panel.crop_button.click()
        assert window.project.crop == Crop(40, 0, 160, 120)
        assert window.project.output_size == (120, 160)
        panel.crop_reset_button.click()
        assert window.project.crop is None
        assert window.project.output_size == (240, 320)
    finally:
        window.close()


def test_editor_time_capture_and_operation_log(app, tmp_path, monkeypatch) -> None:
    from tests.conftest import FakePlayer
    media = media_for(tmp_path / "movie.mp4", duration=10)
    monkeypatch.setattr("video_editor.main_window.probe", lambda path: media)
    player = FakePlayer()
    window = MainWindow(player_factory=lambda: player)
    try:
        window.open_file(media.path)
        panel = window.editor_panel
        panel.enabled.setChecked(True)
        player.position = 1.234
        panel.capture_start.click()
        player.position = 5.678
        panel.capture_end.click()
        assert panel.start.text() == "00:00:01.234"
        assert panel.end.text() == "00:00:05.678"
        panel.trim_button.click()
        assert window.project.output_duration == pytest.approx(4.444)
        assert panel.operations.count() == 1
        assert "00:00:01.234 — 00:00:05.678" in panel.operations.item(0).text()
        assert "00:00:04.444" in panel.summary.text()
    finally:
        window.close()


def test_editor_buttons_apply_montage_sequence(app, tmp_path, monkeypatch) -> None:
    from tests.conftest import FakePlayer
    media = media_for(tmp_path / "movie.mp4", duration=10)
    monkeypatch.setattr("video_editor.main_window.probe", lambda path: media)
    window = MainWindow(player_factory=FakePlayer)
    try:
        window.open_file(media.path)
        panel = window.editor_panel
        panel.enabled.setChecked(True)
        panel.start.setText("00:00:01.000")
        panel.end.setText("00:00:09.000")
        panel.trim_button.click()
        assert window.project.output_duration == 8
        panel.start.setText("00:00:04.000")
        panel.end.setText("00:00:05.000")
        panel.cut_button.click()
        assert window.project.output_duration == 7
        panel.start.setText("00:00:02.000")
        panel.end.setText("00:00:03.000")
        panel.speed.setValue(2)
        panel.speed_button.click()
        assert window.project.output_duration == pytest.approx(6.5)
        assert panel.operations.count() == 3
        assert [(s.start_ms, s.end_ms, s.speed) for s in window.project.segments] == [
            (1000, 2000, 1), (2000, 3000, 2), (3000, 4000, 1),
            (5000, 9000, 1),
        ]
    finally:
        window.close()
