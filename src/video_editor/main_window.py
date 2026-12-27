"""Главное окно видеоплеера и редактора."""

from __future__ import annotations

import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QSize, Qt, QTimer, Slot
from PySide6.QtGui import QAction, QCloseEvent, QImage, QKeySequence, QPaintEvent, QPainter
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QScrollArea, QSlider, QSpinBox, QSplitter, QStyle, QToolBar, QVBoxLayout, QWidget,
)

from video_editor.editor_panel import EditorPanel
from video_editor.ffmpeg import RenderSettings, build_render_command
from video_editor.media import MediaError, MediaInfo, media_details, probe
from video_editor.timeline import EditError, Project, parse_time
from video_editor.workers import RenderWorker, temporary_output

VIDEO_EXTENSIONS = ("mp4", "mkv", "avi", "mov", "webm", "m4v", "mts", "ts", "wmv", "flv")
VIDEO_FILTER = "Видео ({});;Все файлы (*)".format(
    " ".join(f"*.{extension}" for extension in VIDEO_EXTENSIONS + tuple(map(str.upper, VIDEO_EXTENSIONS)))
)
PLAYBACK_RATES = (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0)


class VideoSurface(QFrame):
    """Нативная поверхность VLC или Qt-виджет для кадров из vmem."""

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumSize(640, 360)
        self.setStyleSheet("background: #111;")
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self._frame = QImage()

    @Slot(QImage)
    def set_frame(self, frame: QImage) -> None:
        if not frame.isNull():
            self._frame = frame
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.GlobalColor.black)
        if not self._frame.isNull():
            target = self.rect()
            size = self._frame.size()
            size.scale(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
            target.setSize(size)
            target.moveCenter(self.rect().center())
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(target, self._frame)


class MainWindow(QMainWindow):
    def __init__(self, initial_path: Path | None = None,
                 player_factory: Callable[[], Any] | None = None) -> None:
        super().__init__()
        self.setWindowTitle("Видеоредактор")
        self.resize(1440, 900)
        self.media: MediaInfo | None = None
        self.source_media: MediaInfo | None = None
        self.project: Project | None = None
        self.player: Any = None
        self.player_factory = player_factory
        self.player_error: str | None = None
        self.worker: RenderWorker | None = None
        self.temp_dir = tempfile.TemporaryDirectory(prefix="video-editor-")
        self.preview_path: Path | None = None
        self.previewing = False
        self.source_position = 0.0
        self.info_dialog: QDialog | None = None
        self._reload_after_export: Path | None = None
        self._build_ui()
        self._create_actions()
        if initial_path:
            QTimer.singleShot(0, lambda: self.open_file(initial_path))

    def _build_ui(self) -> None:
        self.surface = VideoSurface()
        self.open_button = QPushButton("Открыть")
        self.info_button = QPushButton("!")
        self.info_button.setObjectName("infoButton")
        self.info_button.setToolTip("Вся доступная информация о файле (I)")
        self.info_button.setFixedWidth(36)
        self.info_button.setEnabled(False)
        self.back_button = QPushButton("−5 с")
        self.back_button.setFixedWidth(52)
        self.back_button.setToolTip("Назад на 5 секунд (←)")
        self.play_button = QPushButton()
        self.play_button.setFixedWidth(52)
        self.play_button.setToolTip("Воспроизведение / пауза (Пробел)")
        self.forward_button = QPushButton("+5 с")
        self.forward_button.setFixedWidth(52)
        self.forward_button.setToolTip("Вперёд на 5 секунд (→)")
        self.position_label = QLabel("00:00:00")
        self.duration_label = QLabel("00:00:00")
        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 0)
        self.seek_slider.sliderMoved.connect(self._seek_from_slider)
        self.seek_slider.sliderPressed.connect(lambda: setattr(self, "_scrubbing", True))
        self.seek_slider.sliderReleased.connect(self._finish_scrub)
        self._scrubbing = False
        self.rate_combo = QComboBox()
        for rate in PLAYBACK_RATES:
            self.rate_combo.addItem(f"{rate:g}×", rate)
        self.rate_combo.setCurrentIndex(3)
        self.rate_combo.setToolTip("Скорость воспроизведения, не изменяет экспорт")
        self.rate_combo.setFixedWidth(72)
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 150)
        self.volume_slider.setValue(100)
        self.volume_slider.setFixedWidth(120)
        self.volume_label = QLabel("100%")
        self.mute_button = QPushButton("Без звука")
        self.mute_button.setCheckable(True)
        self._last_volume = 100
        self._update_play_icon(False)
        top_controls = QHBoxLayout()
        for widget in (self.open_button, self.info_button):
            top_controls.addWidget(widget)
        top_controls.addStretch(1)
        top_controls.addWidget(self.mute_button)
        top_controls.addWidget(self.volume_slider)
        top_controls.addWidget(self.volume_label)
        self.controls = QHBoxLayout()
        for widget in (self.back_button, self.play_button, self.forward_button):
            self.controls.addWidget(widget)
        self.controls.addWidget(self.position_label)
        self.controls.addWidget(self.seek_slider, 1)
        self.controls.addWidget(self.duration_label)
        self.controls.addWidget(QLabel("Скорость"))
        self.controls.addWidget(self.rate_combo)
        player_widget = QWidget()
        player_layout = QVBoxLayout(player_widget)
        player_layout.setContentsMargins(8, 8, 8, 8)
        player_layout.addLayout(top_controls)
        player_layout.addWidget(self.surface, 1)
        player_layout.addLayout(self.controls)
        self.mode_label = QLabel("Исходное видео")
        self.mode_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.mode_label.setStyleSheet("padding: 4px; font-weight: bold;")
        self.return_source_button = QPushButton("Вернуться к исходнику")
        self.return_source_button.clicked.connect(self.return_to_source)
        self.return_source_button.hide()
        source_row = QHBoxLayout()
        source_row.addWidget(self.mode_label, 1)
        source_row.addWidget(self.return_source_button)
        player_layout.addLayout(source_row)
        self.editor_panel = EditorPanel()
        self.editor_panel.set_media(None)
        scroll = QScrollArea()
        scroll.setWidget(self.editor_panel)
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(370)
        scroll.setMaximumWidth(480)
        splitter = QSplitter()
        splitter.addWidget(player_widget)
        splitter.addWidget(scroll)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        self.setCentralWidget(splitter)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setMaximumWidth(220)
        self.progress.hide()
        self.cancel_button = QPushButton("Отмена")
        self.cancel_button.clicked.connect(self.cancel_render)
        self.cancel_button.hide()
        self.quality = QSpinBox()
        self.quality.setRange(0, 51)
        self.quality.setValue(20)
        self.quality.setToolTip("CRF: меньше — выше качество и больше файл")
        self.statusBar().addPermanentWidget(QLabel("Качество CRF"))
        self.statusBar().addPermanentWidget(self.quality)
        self.statusBar().addPermanentWidget(self.progress)
        self.statusBar().addPermanentWidget(self.cancel_button)
        self.statusBar().showMessage("Откройте видео")
        self.editor_panel.setEnabled(False)
        self.open_button.clicked.connect(self.open_dialog)
        self.info_button.clicked.connect(self.show_info)
        self.back_button.clicked.connect(lambda: self._skip(-5))
        self.forward_button.clicked.connect(lambda: self._skip(5))
        self.play_button.clicked.connect(self.toggle_play)
        self.rate_combo.currentIndexChanged.connect(self._rate_changed)
        self.volume_slider.valueChanged.connect(self._volume_changed)
        self.mute_button.toggled.connect(self._mute_changed)
        self.editor_panel.capture_start.clicked.connect(lambda: self._capture(True))
        self.editor_panel.capture_end.clicked.connect(lambda: self._capture(False))
        self._connect_editor()

    def _create_actions(self) -> None:
        file_menu = self.menuBar().addMenu("Файл")
        self.open_action = QAction("Открыть…", self)
        self.open_action.setShortcut(QKeySequence.StandardKey.Open)
        self.open_action.triggered.connect(self.open_dialog)
        self.info_action = QAction("Информация о файле", self)
        self.info_action.setShortcut("I")
        self.info_action.setEnabled(False)
        self.info_action.triggered.connect(self.show_info)
        self.save_action = QAction("Сохранить как…", self)
        self.save_action.setShortcut(QKeySequence.StandardKey.SaveAs)
        self.save_action.triggered.connect(self.save_as)
        exit_action = QAction("Выход", self)
        exit_action.setShortcut("Ctrl+Q")
        exit_action.triggered.connect(self.close)
        for action in (self.open_action, self.info_action, self.save_action):
            file_menu.addAction(action)
        file_menu.addSeparator()
        file_menu.addAction(exit_action)
        toolbar = QToolBar("Воспроизведение")
        toolbar.setMovable(False)
        self.addToolBar(toolbar)
        for title, key, callback in (
            ("Пауза / воспроизведение", "Space", self.toggle_play),
            ("Назад на 5 секунд", "Left", lambda: self._skip(-5)),
            ("Вперёд на 5 секунд", "Right", lambda: self._skip(5)),
            ("Без звука", "M", lambda: self.mute_button.toggle()),
        ):
            action = QAction(title, self)
            action.setShortcut(key)
            action.triggered.connect(callback)
            self.addAction(action)

    def _connect_editor(self) -> None:
        panel = self.editor_panel
        panel.trim_requested.connect(lambda: self._edit("trim"))
        panel.trim_reset_requested.connect(lambda: self._edit("reset_trim"))
        panel.cut_requested.connect(lambda: self._edit("cut"))
        panel.speed_requested.connect(lambda: self._edit("speed"))
        panel.color_interval_requested.connect(lambda: self._edit("color", False))
        panel.color_all_requested.connect(lambda: self._edit("color", True))
        panel.color_reset_requested.connect(lambda: self._edit("reset_color"))
        panel.crop_requested.connect(lambda: self._edit("crop"))
        panel.crop_preset_requested.connect(self._crop_preset)
        panel.crop_reset_requested.connect(lambda: self._edit("crop_reset"))
        panel.rotate_requested.connect(self._rotate)
        panel.reset_requested.connect(self.reset_project)
        panel.preview_requested.connect(self.create_preview)
        panel.save_requested.connect(self.save_as)
        panel.overwrite_requested.connect(self.overwrite_source)
        panel.enabled.toggled.connect(self._editing_toggled)

    def _ensure_player(self) -> bool:
        if self.player is not None:
            return True
        try:
            if self.player_factory is not None:
                self.player = self.player_factory()
            else:
                from video_editor.player import VlcPlayer
                self.player = VlcPlayer(self)
                self.player.attach(self.surface)
            self.player.time_changed.connect(self._time_changed)
            self.player.playback_changed.connect(self._playback_changed)
            self.player.error.connect(self._player_error)
            self.player.set_rate(self.rate_combo.currentData())
            self.player.set_volume(self.volume_slider.value())
            self.play_button.setEnabled(True)
            return True
        except Exception as exc:
            if self.player is not None and hasattr(self.player, "shutdown"):
                self.player.shutdown()
            self.player = None
            self.player_error = str(exc)
            self.statusBar().showMessage(self.player_error)
            self.play_button.setEnabled(False)
            return False

    def open_dialog(self) -> None:
        if self.worker:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Открыть видео", "", VIDEO_FILTER)
        if path:
            self.open_file(Path(path))

    def open_file(self, path: Path) -> bool:
        if self.worker:
            return False
        try:
            media = probe(path)
            project = Project.from_media(media)
        except (MediaError, EditError) as exc:
            QMessageBox.critical(self, "Не удалось открыть видео", str(exc))
            return False
        if self.player:
            self.player.stop()
        self._remove_preview()
        self.media, self.source_media, self.project = media, media, project
        self.previewing = False
        self.editor_panel.enabled.setChecked(False)
        self.info_button.setEnabled(True)
        self.info_action.setEnabled(True)
        self.editor_panel.setEnabled(True)
        self.editor_panel.set_media(media)
        self.setWindowTitle(f"{media.path.name} — Видеоредактор")
        self._update_mode()
        self._update_project()
        if not self._load_source(autoplay=True):
            QMessageBox.warning(
                self, "Воспроизведение недоступно",
                f"{self.player_error}\n\nИнформация о файле, редактирование и экспорт "
                "останутся доступными. Для просмотра установите системную libVLC.",
            )
        return True

    def _load_preview(self, path: Path) -> None:
        try:
            media = probe(path)
            if not self._ensure_player():
                raise MediaError(self.player_error or "VLC недоступен")
            self.source_position = self.player.position
            self.player.load(media.path, width=media.width, height=media.height)
            self.media = media
            self.preview_path = path
            self.previewing = True
            self._update_duration_display(media.duration)
            self._update_mode()
            self.statusBar().showMessage(f"Предпросмотр готов: {path.name}", 10_000)
        except Exception as exc:
            path.unlink(missing_ok=True)
            self.preview_path = None
            QMessageBox.critical(self, "Предпросмотр", str(exc))

    def _remove_preview(self) -> None:
        if self.preview_path:
            self.preview_path.unlink(missing_ok=True)
            self.preview_path = None

    def return_to_source(self) -> None:
        if not self.project or not self.previewing:
            return
        if self.player:
            self.player.stop()
        self._remove_preview()
        self.previewing = False
        self.media = self.source_media
        self._load_source()
        if self.player:
            self.player.seek(self.source_position)
        self._update_mode()

    def _load_source(self, autoplay: bool = True) -> bool:
        if self.source_media is None:
            return False
        self.media = self.source_media
        self._update_duration_display(self.source_media.duration)
        if not self._ensure_player():
            return False
        try:
            self.player.load(self.source_media.path, autoplay=autoplay,
                             width=self.source_media.width, height=self.source_media.height)
            return True
        except Exception as exc:
            self.player_error = str(exc)
            self.statusBar().showMessage(self.player_error)
            return False

    def _update_duration_display(self, duration: float) -> None:
        self.seek_slider.setRange(0, max(0, round(duration * 1000)))
        self.duration_label.setText(_display_time(duration, milliseconds=False))

    def _update_mode(self) -> None:
        self.mode_label.setText("Предпросмотр изменений (временный файл)" if self.previewing else "Исходное видео")
        self.mode_label.setStyleSheet(
            "padding: 4px; font-weight: bold; background: #fff1ba;" if self.previewing
            else "padding: 4px; font-weight: bold;"
        )
        self.return_source_button.setVisible(self.previewing)

    def _time_changed(self, seconds: float) -> None:
        self.position_label.setText(_display_time(seconds, milliseconds=False))
        if not self._scrubbing:
            self.seek_slider.blockSignals(True)
            self.seek_slider.setValue(round(seconds * 1000))
            self.seek_slider.blockSignals(False)

    def _playback_changed(self, playing: bool) -> None:
        self._update_play_icon(playing)

    def _update_play_icon(self, playing: bool) -> None:
        icon = (QStyle.StandardPixmap.SP_MediaPause if playing
                else QStyle.StandardPixmap.SP_MediaPlay)
        self.play_button.setIcon(self.style().standardIcon(icon))
        self.play_button.setIconSize(QSize(18, 18))

    def _player_error(self, message: str) -> None:
        self.statusBar().showMessage(message, 15_000)

    def toggle_play(self) -> None:
        if self._ensure_player() and self.media:
            self.player.toggle_pause()

    def _skip(self, delta: float) -> None:
        if self.player and self.media:
            self.player.skip(delta)

    def _seek_from_slider(self, value: int) -> None:
        self.position_label.setText(_display_time(value / 1000, milliseconds=False))
        if self.player:
            self.player.seek(value / 1000)

    def _finish_scrub(self) -> None:
        self._scrubbing = False
        self._seek_from_slider(self.seek_slider.value())

    def _rate_changed(self) -> None:
        if self.player:
            self.player.set_rate(self.rate_combo.currentData())

    def _volume_changed(self, volume: int) -> None:
        self.volume_label.setText(f"{volume}%")
        if self.player:
            self.player.set_volume(volume)
        if volume:
            self._last_volume = volume
        self.mute_button.blockSignals(True)
        self.mute_button.setChecked(volume == 0)
        self.mute_button.blockSignals(False)

    def _mute_changed(self, muted: bool) -> None:
        self.volume_slider.setValue(0 if muted else self._last_volume)

    def _capture(self, start: bool) -> None:
        if self.previewing or not self.player:
            return
        target = self.editor_panel.start if start else self.editor_panel.end
        target.setText(_display_time(self.player.position))

    def _range(self) -> tuple[float, float]:
        return (parse_time(self.editor_panel.start.text()),
                parse_time(self.editor_panel.end.text()))

    def _edit(self, operation: str, whole: bool = False) -> None:
        if not self.project or not self.editor_panel.enabled.isChecked():
            return
        try:
            if operation == "crop":
                from video_editor.timeline import Crop
                p = self.editor_panel
                self.project.set_crop(Crop(p.crop_x.value(), p.crop_y.value(),
                                           p.crop_width.value(), p.crop_height.value()))
            elif operation == "crop_reset":
                self.project.set_crop(None)
            elif operation == "reset_trim":
                self.project.reset_trim()
            elif operation == "reset_color":
                self.project.reset_color()
            else:
                start, end = (0.0, self.project.duration_ms / 1000) if whole else self._range()
                if operation == "trim":
                    self.project.trim(start, end)
                elif operation == "cut":
                    self.project.cut(start, end)
                elif operation == "speed":
                    self.project.speed(start, end, self.editor_panel.speed.value())
                elif operation == "color":
                    self.project.color(start, end, self.editor_panel.brightness.value() / 100,
                                       self.editor_panel.contrast.value() / 100,
                                       self.editor_panel.saturation.value() / 100)
        except EditError as exc:
            QMessageBox.warning(self, "Операция не выполнена", str(exc))
            return
        self._update_project()

    def _crop_preset(self) -> None:
        if not self.project:
            return
        ratio = self.editor_panel.crop_preset.currentData()
        if ratio is None:
            QMessageBox.information(self, "Кадрирование", "Выберите соотношение сторон.")
            return
        try:
            crop = self.project.centered_crop(ratio)
            self.project.set_crop(crop)
            for spin, value in zip((self.editor_panel.crop_x, self.editor_panel.crop_y,
                                    self.editor_panel.crop_width, self.editor_panel.crop_height),
                                   (crop.x, crop.y, crop.width, crop.height)):
                spin.setValue(value)
            self._update_project()
        except EditError as exc:
            QMessageBox.warning(self, "Кадрирование", str(exc))

    def _rotate(self) -> None:
        if self.project and self.editor_panel.enabled.isChecked():
            try:
                self.project.set_rotation(self.editor_panel.rotation.currentData())
                self._update_project()
            except EditError as exc:
                QMessageBox.warning(self, "Поворот", str(exc))

    def _editing_toggled(self, enabled: bool) -> None:
        if enabled and self.previewing:
            self.return_to_source()
        self.editor_panel.set_media(self.source_media)
        self._update_project()

    def reset_project(self) -> None:
        if not self.project:
            return
        self.return_to_source()
        self.project.clear()
        self.editor_panel.rotation.blockSignals(True)
        self.editor_panel.rotation.setCurrentIndex(0)
        self.editor_panel.rotation.blockSignals(False)
        self.editor_panel.set_media(self.source_media)
        self._update_project()

    def _update_project(self) -> None:
        if not self.project:
            return
        self.editor_panel.operations.clear()
        self.editor_panel.operations.addItems(self.project.operations)
        self.editor_panel.operations.scrollToBottom()
        size = self.project.output_size
        self.editor_panel.summary.setText(
            f"Длительность: {_display_time(self.project.output_duration)}; "
            f"размер: {size[0]}×{size[1]}; фрагментов: {len(self.project.segments)}"
        )

    def create_preview(self) -> None:
        if not self.project or self.previewing or self.worker:
            return
        self.return_to_source()
        panel = self.editor_panel
        project = deepcopy(self.project)
        if panel.preview_scope.currentData() == "range":
            try:
                project.trim(*self._range())
            except EditError as exc:
                QMessageBox.warning(self, "Предпросмотр", str(exc))
                return
        output = Path(self.temp_dir.name) / "preview.mp4"
        self._remove_preview()
        self._start_render(project, output, "Создание предпросмотра")

    def save_as(self) -> None:
        if not self.project or self.worker:
            return
        self.return_to_source()
        source = self.project.source_path
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить как MP4", str(source.with_name(source.stem + "_edited.mp4")), "MP4 (*.mp4)")
        if not path:
            return
        destination = Path(path)
        if destination.suffix.lower() != ".mp4":
            destination = destination.with_suffix(".mp4")
        if destination.resolve() == source:
            self.overwrite_source()
            return
        if destination.exists() and QMessageBox.question(self, "Заменить файл?", f"Файл уже существует:\n{destination}\nПерезаписать?") != QMessageBox.StandardButton.Yes:
            return
        self._start_render(deepcopy(self.project), destination, "Экспорт видео", export=True)

    def overwrite_source(self) -> None:
        if not self.project or self.worker:
            return
        self.return_to_source()
        if QMessageBox.warning(
            self, "Перезаписать исходник?",
            f"Исходный файл будет заменён на MP4 (H.264/AAC):\n{self.project.source_path}\n\n"
            "Изменения необратимы. Сначала будет создан временный файл; при ошибке оригинал сохранится.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) != QMessageBox.StandardButton.Yes:
            return
        self._start_render(deepcopy(self.project), self.project.source_path,
                           "Перезапись исходника", export=True)

    def _start_render(self, project: Project, destination: Path,
                      title: str, export: bool = False) -> None:
        if self.worker or not self.media:
            return
        if self.player:
            self.player.pause()
        temporary = temporary_output(destination)
        try:
            command = build_render_command(project.source_path, project, temporary,
                                           RenderSettings(crf=self.quality.value()))
        except (ValueError, MediaError, EditError) as exc:
            temporary.unlink(missing_ok=True)
            QMessageBox.critical(self, title, str(exc))
            return
        self.worker = RenderWorker(command, temporary, project.output_duration,
                                   destination if export else None, self)
        self.worker.succeeded.connect(lambda path: self._render_succeeded(Path(path), export))
        self.worker.failed.connect(lambda error: self._render_failed(title, error))
        self.worker.cancelled.connect(lambda: self.statusBar().showMessage("Рендер отменён"))
        self.worker.progress.connect(self.progress.setValue)
        self.worker.finished.connect(self._worker_finished)
        self.progress.setValue(0)
        self.progress.show()
        self.cancel_button.show()
        self.open_action.setEnabled(False)
        self.open_button.setEnabled(False)
        self.editor_panel.set_busy(True, True)
        self.statusBar().showMessage(title + "…")
        self.worker.start()

    def _render_succeeded(self, path: Path, export: bool) -> None:
        if not self.project:
            return
        if export:
            if path == self.project.source_path:
                self._reload_after_export = path
            self.statusBar().showMessage(f"Сохранено: {path}")
            QMessageBox.information(self, "Экспорт завершён", f"Видео сохранено:\n{path}")
        else:
            self._load_preview(path)

    def _render_failed(self, title: str, error: str) -> None:
        QMessageBox.critical(self, title, error)
        self.statusBar().showMessage("Ошибка рендера; исходник не изменён")

    def _worker_finished(self) -> None:
        worker = self.worker
        self.worker = None
        if worker:
            worker.deleteLater()
        self.progress.hide()
        self.cancel_button.hide()
        self.open_action.setEnabled(True)
        self.open_button.setEnabled(True)
        self.editor_panel.set_busy(False, self.project is not None)
        if self._reload_after_export:
            path, self._reload_after_export = self._reload_after_export, None
            self.open_file(path)

    def cancel_render(self) -> None:
        if self.worker:
            self.worker.cancel()
            self.statusBar().showMessage("Отмена рендера…")

    def show_info(self) -> None:
        if not self.source_media:
            return
        info = self.media if self.previewing else self.source_media
        if info is None:
            return
        dialog = QDialog(self)
        title = "Предпросмотр" if self.previewing else "Исходный файл"
        dialog.setWindowTitle(f"Информация ({title}) — {info.path.name}")
        dialog.resize(850, 720)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit(media_details(info))
        text.setReadOnly(True)
        layout.addWidget(text)
        close = QPushButton("Закрыть")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close, alignment=Qt.AlignmentFlag.AlignRight)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.show()
        self.info_dialog = dialog

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
            if not self.worker.wait(2500):
                self.worker.kill()
                self.worker.wait(2500)
        if self.player:
            self.player.shutdown()
        self._remove_preview()
        self.temp_dir.cleanup()
        super().closeEvent(event)


def _display_time(seconds: float, milliseconds: bool = True) -> str:
    from video_editor.media import format_time
    return format_time(seconds, milliseconds=milliseconds)
