from __future__ import annotations

import sys
import json
from pathlib import Path
from PySide6.QtCore import Qt, QThread, QTimer
from PySide6.QtGui import QAction, QActionGroup, QKeySequence, QColor, QIcon, QPixmap, QPainter, QPen, QFont
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QSplitter, QToolBar, QDockWidget,
    QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QComboBox,
    QSpinBox, QDoubleSpinBox, QFontComboBox, QPushButton, QLabel,
    QGroupBox, QFileDialog, QDialog, QDialogButtonBox, QMessageBox,
    QGridLayout, QScrollArea, QSizePolicy, QCheckBox, QColorDialog, QSplashScreen, QProgressDialog
)

from updater import APP_VERSION, UpdateWorker


class StartupSplash(QSplashScreen):
    """Splash screen with a real, stage-driven startup progress indicator."""
    def __init__(self, pixmap):
        super().__init__(pixmap, Qt.WindowStaysOnTopHint)
        self._progress = 0
        self._message = "Подготовка запуска..."
        self.setEnabled(False)

    def set_progress(self, value: int, message: str):
        self._progress = max(0, min(100, int(value)))
        self._message = str(message)
        self.update()
        QApplication.processEvents()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        sx = self.width() / 1672.0
        sy = self.height() / 941.0
        # Cover the decorative, pre-filled bar baked into the artwork.
        x, y, w, h = 40*sx, 840*sy, 1257*sx, 24*sy
        painter.setPen(QPen(QColor("#52677f"), max(1.0, 1.2*sx)))
        painter.setBrush(QColor("#09182b"))
        painter.drawRoundedRect(x, y, w, h, 7*sx, 7*sy)
        fill_w = max(0.0, (w - 4*sx) * self._progress / 100.0)
        if fill_w > 0:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#ff8a00"))
            painter.drawRoundedRect(x + 2*sx, y + 2*sy, fill_w, h - 4*sy, 5*sx, 5*sy)
        painter.setPen(QColor("#c5d2e3"))
        painter.setFont(QFont("Segoe UI", max(8, int(17*sx))))
        painter.drawText(int(40*sx), int(900*sy), int(1257*sx), int(24*sy),
                         Qt.AlignRight | Qt.AlignVCenter,
                         f"{self._message}  {self._progress}%")
        painter.end()


class SettingsDialog(QDialog):
    """Appearance settings for the application and the 2D drawing canvas."""
    def __init__(self, theme_manager: ThemeManager, on_change_callback, parent=None):
        super().__init__(parent)
        self.theme = theme_manager
        self.on_change = on_change_callback
        self.canvas_cfg = self.theme.config.setdefault("canvas", {})
        defaults = {
            "show_grid": True, "show_minor_grid": True, "show_major_grid": True,
            "show_axes": True, "grid_style": "lines", "grid_step": 10.0,
            "major_every": 5, "snap_step": 5.0,
            "background": "", "grid_minor": "", "grid_major": "",
            "axis_color": "", "snap_color": ""
        }
        for key, value in defaults.items():
            self.canvas_cfg.setdefault(key, value)
        self.color_buttons = {}
        self.setWindowTitle("Настройки оформления CraftCAD")
        self.resize(510, 650)

        root = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)

        app_group = QGroupBox("Интерфейс приложения")
        form = QFormLayout(app_group)
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("Тёмная (инженерная)", "dark")
        self.theme_combo.addItem("Светлая (чертёжная)", "light")
        self.theme_combo.setCurrentIndex(max(0, self.theme_combo.findData(self.theme.config["mode"])))
        self.theme_combo.currentIndexChanged.connect(self._update)
        form.addRow("Тема интерфейса:", self.theme_combo)

        self.accent_combo = QComboBox()
        self.accent_combo.addItems(list(ACCENTS.keys()))
        self.accent_combo.setCurrentText(self.theme.config["accent_name"])
        self.accent_combo.currentTextChanged.connect(self._update)
        form.addRow("Цвет акцента:", self.accent_combo)

        self.font_combo = QFontComboBox()
        self.font_combo.setCurrentFont(self.theme.config["font_family"])
        self.font_combo.currentFontChanged.connect(self._update)
        form.addRow("Шрифт:", self.font_combo)

        self.font_size = QSpinBox()
        self.font_size.setRange(8, 16)
        self.font_size.setValue(self.theme.config["font_size"])
        self.font_size.setSuffix(" pt")
        self.font_size.valueChanged.connect(self._update)
        form.addRow("Размер текста:", self.font_size)
        layout.addWidget(app_group)

        canvas_group = QGroupBox("Рабочий холст 2D")
        canvas_form = QFormLayout(canvas_group)
        self.grid_visible = QCheckBox("Показывать сетку")
        self.grid_visible.setChecked(bool(self.canvas_cfg["show_grid"]))
        self.grid_visible.toggled.connect(self._update)
        canvas_form.addRow(self.grid_visible)

        self.minor_visible = QCheckBox("Показывать второстепенные линии")
        self.minor_visible.setChecked(bool(self.canvas_cfg["show_minor_grid"]))
        self.minor_visible.toggled.connect(self._update)
        canvas_form.addRow(self.minor_visible)

        self.major_visible = QCheckBox("Показывать основные линии")
        self.major_visible.setChecked(bool(self.canvas_cfg["show_major_grid"]))
        self.major_visible.toggled.connect(self._update)
        canvas_form.addRow(self.major_visible)

        self.axes_visible = QCheckBox("Показывать оси X и Y")
        self.axes_visible.setChecked(bool(self.canvas_cfg["show_axes"]))
        self.axes_visible.toggled.connect(self._update)
        canvas_form.addRow(self.axes_visible)

        self.grid_style = QComboBox()
        self.grid_style.addItem("Линии", "lines")
        self.grid_style.addItem("Точки", "dots")
        self.grid_style.setCurrentIndex(max(0, self.grid_style.findData(self.canvas_cfg["grid_style"])))
        self.grid_style.currentIndexChanged.connect(self._update)
        canvas_form.addRow("Стиль сетки:", self.grid_style)

        self.grid_step = QDoubleSpinBox()
        self.grid_step.setRange(0.1, 10000.0)
        self.grid_step.setDecimals(2)
        self.grid_step.setSingleStep(1.0)
        self.grid_step.setValue(float(self.canvas_cfg["grid_step"]))
        self.grid_step.setSuffix(" мм")
        self.grid_step.valueChanged.connect(self._update)
        canvas_form.addRow("Шаг сетки:", self.grid_step)

        self.major_every = QSpinBox()
        self.major_every.setRange(2, 20)
        self.major_every.setValue(int(self.canvas_cfg["major_every"]))
        self.major_every.valueChanged.connect(self._update)
        canvas_form.addRow("Основная линия через:", self.major_every)

        self.snap_step = QDoubleSpinBox()
        self.snap_step.setRange(0.1, 10000.0)
        self.snap_step.setDecimals(2)
        self.snap_step.setSingleStep(0.5)
        self.snap_step.setValue(float(self.canvas_cfg["snap_step"]))
        self.snap_step.setSuffix(" мм")
        self.snap_step.valueChanged.connect(self._update)
        canvas_form.addRow("Шаг привязки к сетке:", self.snap_step)

        color_grid = QGridLayout()
        color_items = [
            ("background", "Фон холста"), ("grid_minor", "Второстепенная сетка"),
            ("grid_major", "Основная сетка"), ("axis_color", "Оси координат"),
            ("snap_color", "Маркер привязки")
        ]
        for i, (key, label) in enumerate(color_items):
            color_grid.addWidget(QLabel(label + ":"), i, 0)
            btn = QPushButton()
            btn.setMinimumWidth(110)
            btn.clicked.connect(lambda checked=False, k=key: self._choose_color(k))
            self.color_buttons[key] = btn
            color_grid.addWidget(btn, i, 1)
        canvas_form.addRow("Цвета холста:", color_grid)
        layout.addWidget(canvas_group)
        layout.addStretch(1)
        scroll.setWidget(content)
        root.addWidget(scroll)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.accept)
        root.addWidget(buttons)
        self._refresh_color_buttons()

    def _effective_color(self, key):
        value = self.canvas_cfg.get(key, "")
        if value:
            return value
        theme_key = {"background": "canvas_bg", "axis_color": "accent", "snap_color": "snap"}.get(key, key)
        return self.theme.colors.get(theme_key, "#ffffff")

    def _refresh_color_buttons(self):
        for key, button in self.color_buttons.items():
            color = self._effective_color(key)
            button.setText(color.upper())
            button.setStyleSheet(f"QPushButton {{ background:{color}; color:{'#111111' if self._is_light(color) else '#ffffff'}; border:1px solid #777; padding:5px; }}")

    @staticmethod
    def _is_light(value):
        try:
            c = QColor(value)
            return (c.red()*299 + c.green()*587 + c.blue()*114) / 1000 > 145
        except Exception:
            return False

    def _choose_color(self, key):
        color = QColorDialog.getColor(QColor(self._effective_color(key)), self, "Выберите цвет холста")
        if color.isValid():
            self.canvas_cfg[key] = color.name()
            self._refresh_color_buttons()
            self._update()

    def _update(self, *_):
        self.theme.config["mode"] = self.theme_combo.currentData()
        self.theme.config["accent_name"] = self.accent_combo.currentText()
        self.theme.config["font_family"] = self.font_combo.currentFont().family()
        self.theme.config["font_size"] = self.font_size.value()
        self.canvas_cfg.update({
            "show_grid": self.grid_visible.isChecked(),
            "show_minor_grid": self.minor_visible.isChecked(),
            "show_major_grid": self.major_visible.isChecked(),
            "show_axes": self.axes_visible.isChecked(),
            "grid_style": self.grid_style.currentData(),
            "grid_step": self.grid_step.value(),
            "major_every": self.major_every.value(),
            "snap_step": self.snap_step.value(),
        })
        self.theme.save()
        self._refresh_color_buttons()
        self.on_change()


class CraftCADWindow(QMainWindow):
    def __init__(self, app: QApplication, startup_progress=None):
        super().__init__()
        self._startup_progress = startup_progress or (lambda value, message: None)
        self.app = app
        self._startup_progress(58, "Загрузка настроек интерфейса...")
        self.theme = ThemeManager()
        self._asset_dir = Path(__file__).resolve().parent / "assets"
        icon_path = self._asset_dir / "craftcad_icon.png"
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))
        self._blocking_ui = False

        self.setWindowTitle("CraftCAD Pro — 2D/3D Редактор чертежей и поделок")
        self.resize(1400, 860)
        self.setProperty("craftcad_version", APP_VERSION)

        self._startup_progress(64, "Создание панели инструментов...")
        self._init_toolbar()
        self._startup_progress(72, "Создание рабочего пространства...")
        self._init_workspace()
        self._startup_progress(82, "Загрузка инструментов черчения...")
        self._init_tool_palette()
        self._startup_progress(91, "Подготовка панели свойств...")
        self._init_inspector_dock()
        self._startup_progress(97, "Применение оформления...")
        self.apply_theme()
        self._startup_progress(99, "Завершение запуска...")

    def _init_toolbar(self):
        tb = QToolBar("Панель инструментов")
        tb.setMovable(False)
        self.addToolBar(tb)

        # Файловые операции
        act_open = QAction("📂 Открыть", self)
        act_open.triggered.connect(self.open_project)
        tb.addAction(act_open)

        act_save = QAction("💾 Сохранить", self)
        act_save.setShortcut(QKeySequence.Save)
        act_save.triggered.connect(self.save_project)
        tb.addAction(act_save)

        act_undo = QAction("↶ Отменить", self)
        act_undo.setShortcut(QKeySequence.Undo)
        act_undo.triggered.connect(lambda: self.canvas_2d.undo())
        tb.addAction(act_undo)
        self.act_undo = act_undo

        act_redo = QAction("↷ Повторить", self)
        act_redo.setShortcut(QKeySequence.Redo)
        act_redo.triggered.connect(lambda: self.canvas_2d.redo())
        tb.addAction(act_redo)

        tb.addSeparator()

        # Все инструменты черчения находятся в левой панели, чтобы не дублировать их.
        self.tool_group = QActionGroup(self)
        self.tool_actions = {}

        # Переключатели привязок
        self.act_ortho = QAction("∟ Ortho (90°)", self)
        self.act_ortho.setCheckable(True)
        self.act_ortho.toggled.connect(lambda v: setattr(self.canvas_2d, "ortho_mode", v))
        tb.addAction(self.act_ortho)

        self.act_snap = QAction("🧲 Привязки", self)
        self.act_snap.setCheckable(True)
        self.act_snap.setChecked(True)
        self.act_snap.toggled.connect(lambda enabled: self.canvas_2d.set_snap_enabled(enabled))
        tb.addAction(self.act_snap)

        tb.addSeparator()

        act_clear = QAction("🗑 Очистить", self)
        act_clear.triggered.connect(self.clear_workspace)
        tb.addAction(act_clear)

        act_export = QAction("📦 Экспорт STL / STEP", self)
        act_export.triggered.connect(self.export_3d_file)
        tb.addAction(act_export)

        tb.addSeparator()

        act_settings = QAction("⚙ Оформление", self)
        act_settings.triggered.connect(self.open_settings)
        tb.addAction(act_settings)

        act_update = QAction("⬆ Обновления", self)
        act_update.setToolTip("Проверить наличие новой версии CraftCAD")
        act_update.triggered.connect(self.check_for_updates)
        tb.addAction(act_update)

    def _init_tool_palette(self):
        """Постоянная левая палитра CAD-инструментов с понятными подсказками."""
        dock = QDockWidget("Инструменты 2D", self)
        dock.setObjectName("craftcad_tool_palette")
        dock.setFeatures(QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetFloatable)
        dock.setMinimumWidth(190)
        dock.setMaximumWidth(230)

        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(7, 7, 7, 7)
        root.setSpacing(8)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        groups = [
            ("ГЕОМЕТРИЯ", [
                ("↖", "Выбор", "select", True, "Выделение и перемещение объектов"),
                ("╱", "Линия", "line", True, "Построение отрезка"),
                ("⌁", "Полилиния", "polyline", True, "Непрерывный контур из сегментов"),
                ("▭", "Прямоугольник", "rect", True, "Построение прямоугольника"),
                ("◯", "Окружность", "circle", True, "Окружность по центру и радиусу"),
                ("⌒", "Дуга", "arc", True, "Полуокружность по центру и радиусу (180°)"),
                ("⬭", "Эллипс", "ellipse", True, "Построение эллипса"),
                ("⬡", "Многоугольник", "polygon", True, "Правильный многоугольник"),
                ("T", "Текст", "text", True, "Текстовая надпись на чертеже"),
                ("↗", "Луч", "ray", True, "Луч с начальной точкой"),
                ("↔", "Вспом. линия", "xline", True, "Бесконечная направляющая"),
            ]),
            ("РЕДАКТИРОВАНИЕ", [
                ("＋", "Копировать", "copy", True, "Копирование выбранных объектов"),
                ("↻", "Повернуть", "rotate", True, "Поворот вокруг базовой точки"),
                ("⇋", "Зеркало", "mirror", True, "Зеркальное отражение"),
                ("⤢", "Масштаб", "scale", True, "Масштабирование относительно точки"),
                ("‖", "Смещение", "offset", True, "Смещение отрезка, прямоугольника, окружности или эллипса"),
                ("✂", "Обрезать", "trim", True, "Обрезка по пересекающим объектам"),
                ("↦", "Удлинить", "extend", True, "Продление до границы"),
                ("◜", "Скруглить", "fillet", True, "Скругление угла заданным радиусом"),
                ("⌟", "Фаска", "chamfer", True, "Фаска между сегментами"),
                ("▦", "Массив", "array", True, "Линейный массив копий с заданным шагом"),
                ("⛓", "Объединить", "join", True, "Объединение сегментов в контур"),
                ("⑂", "Разобрать", "explode", True, "Разложить фигуру на отдельные отрезки"),
            ]),
            ("РАЗМЕРЫ И ОФОРМЛЕНИЕ", [
                ("↔", "Размер", "dimension", True, "Линейный размер с размещением размерной линии"),
                ("R", "Радиус", "dim_radius", True, "Размер радиуса дуги или окружности"),
                ("Ø", "Диаметр", "dim_diameter", True, "Размер диаметра окружности"),
                ("∠", "Угол", "dim_angle", True, "Угловой размер"),
                ("➤", "Выноска", "leader", True, "Выноска со стрелкой и текстом"),
                ("▧", "Штриховка", "hatch", True, "Штриховка замкнутой области"),
                ("▰", "Заливка", "solid", True, "Сплошная заливка области"),
                ("┄", "Осевая", "centerline", True, "Осевые линии детали"),
            ]),
            ("ИЗМЕРЕНИЯ И УПРАВЛЕНИЕ", [
                ("⌖", "Измерить", "measure", True, "Измерение расстояния и угла"),
                ("▱", "Площадь", "area", True, "Расчёт площади и периметра"),
                ("◎", "Слои", "layers", True, "Управление слоями и их видимостью"),
                ("▣", "Блоки", "blocks", True, "Повторно используемые группы объектов"),
                ("◉", "Похожие", "select_similar", True, "Выбрать объекты с похожими свойствами"),
                ("≋", "Свойства", "match_properties", True, "Копировать свойства объекта"),
                ("⌕", "К объектам", "zoom_selection", True, "Приблизить выбранный объект"),
            ]),
        ]

        for title, entries in groups:
            heading = QLabel(title)
            heading.setStyleSheet("font-weight: 700; color: palette(highlight); padding: 5px 2px 2px 2px;")
            layout.addWidget(heading)
            grid_host = QWidget()
            grid = QGridLayout(grid_host)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setSpacing(5)
            for index, (glyph, name, code, available, tip) in enumerate(entries):
                button = QPushButton(glyph)
                button.setFixedSize(48, 43)
                button.setToolTip(f"{name} — {tip}" if available else f"{name} — запланировано к реализации")
                button.setAccessibleName(name)
                button.setProperty("cadTool", code)
                button.setCheckable(available)
                button.setEnabled(available)
                button.setStyleSheet("QPushButton { font-size: 19px; font-weight: 600; border: 1px solid palette(mid); border-radius: 5px; } QPushButton:checked { border: 2px solid palette(highlight); background: palette(alternate-base); }")
                if available:
                    button.clicked.connect(lambda checked=False, c=code: self._activate_palette_tool(c))
                grid.addWidget(button, index // 3, index % 3)
                if available:
                    self.tool_actions[code] = button
            layout.addWidget(grid_host)
        layout.addStretch(1)
        scroll.setWidget(body)
        root.addWidget(scroll)
        dock.setWidget(content)
        self.addDockWidget(Qt.LeftDockWidgetArea, dock)
        self.tool_palette_dock = dock
        if "select" in self.tool_actions:
            self.tool_actions["select"].setChecked(True)

    def _activate_palette_tool(self, code):
        self.canvas_2d.set_tool(code)
        active = self.canvas_2d.current_tool
        for tool_code, button in self.tool_actions.items():
            button.setChecked(tool_code == active)
        for tool_code, button in self.tool_actions.items():
            button.setChecked(tool_code == code)
        self.statusBar().showMessage(f"Инструмент: {next((b.accessibleName() for b in self.tool_actions.values() if b.property('cadTool') == code), code)}")

    def _init_workspace(self):
        self.splitter = QSplitter(Qt.Horizontal)

        self.canvas_2d = CADCanvas2D(self.theme)
        self.canvas_2d.cursor_moved.connect(self.on_cursor_moved)
        self.canvas_2d.report_message.connect(lambda msg: self.statusBar().showMessage(msg, 8000))
        self.canvas_2d.shape_selected.connect(self.on_shape_selected)
        self.canvas_2d.scene_modified.connect(lambda: self.rebuild_3d(preserve_camera=True) if self.view_3d.isVisible() else None)

        self.view_3d = CADView3D(self.theme, self)
        self.view_3d.selection_changed.connect(lambda msg: self.statusBar().showMessage(msg))

        self.splitter.addWidget(self.canvas_2d)
        self.splitter.addWidget(self.view_3d)
        # 3D-view remains instantiated for project compatibility, but is hidden
        # while CraftCAD is developed as a focused 2D drafting application.
        self.view_3d.hide()
        self.splitter.setSizes([1400, 0])

        self.setCentralWidget(self.splitter)
        self.statusBar().showMessage("Готово. Подсказка: при черчении набирайте цифры на клавиатуре для точного размера.")

    def _init_inspector_dock(self):
        dock = QDockWidget("Свойства чертежа", self)
        dock.setFeatures(QDockWidget.DockWidgetMovable)
        dock.setMinimumWidth(300)

        root = QWidget()
        layout = QVBoxLayout(root)

        # --- 1. Свойства выделенного 2D-элемента и его 3D-роль ---
        self.prop_group = QGroupBox("Выделенный контур")
        prop_form = QFormLayout(self.prop_group)

        self.lbl_type = QLabel("Не выбрано")
        prop_form.addRow("Элемент:", self.lbl_type)

        self.spin_x = QDoubleSpinBox()
        self.spin_x.setRange(-5000, 5000)
        self.spin_x.setSuffix(" мм")
        self.spin_x.valueChanged.connect(self.on_prop_edited)
        prop_form.addRow("Центр X:", self.spin_x)

        self.spin_y = QDoubleSpinBox()
        self.spin_y.setRange(-5000, 5000)
        self.spin_y.setSuffix(" мм")
        self.spin_y.valueChanged.connect(self.on_prop_edited)
        prop_form.addRow("Центр Y:", self.spin_y)

        self.spin_w = QDoubleSpinBox()
        self.spin_w.setRange(0.1, 5000)
        self.spin_w.setSuffix(" мм")
        self.spin_w.valueChanged.connect(self.on_prop_edited)
        prop_form.addRow("Ширина / Ø:", self.spin_w)

        self.spin_h = QDoubleSpinBox()
        self.spin_h.setRange(0.1, 5000)
        self.spin_h.setSuffix(" мм")
        self.spin_h.valueChanged.connect(self.on_prop_edited)
        prop_form.addRow("Высота:", self.spin_h)

        # Роль конкретного контура в 3D!
        self.combo_op_3d = QComboBox()
        self.combo_op_3d.addItem("Авто (Основа / Сквозное отв.)", "auto")
        self.combo_op_3d.addItem("Выступ вверх (Boss)", "boss")
        self.combo_op_3d.addItem("Карман / Вырез сверху (Cut)", "cut")
        self.combo_op_3d.currentIndexChanged.connect(self.on_prop_edited)
        prop_form.addRow("3D-операция:", self.combo_op_3d)

        self.spin_op_depth = QDoubleSpinBox()
        self.spin_op_depth.setRange(0.2, 1000)
        self.spin_op_depth.setValue(5.0)
        self.spin_op_depth.setSuffix(" мм")
        self.spin_op_depth.valueChanged.connect(self.on_prop_edited)
        prop_form.addRow("Высота/глубина:", self.spin_op_depth)

        self.prop_group.setEnabled(False)
        layout.addWidget(self.prop_group)

        # --- 2. Параметры 3D-детали ---
        solid_group = QGroupBox("Параметры 3D-модели")
        solid_form = QFormLayout(solid_group)

        self.spin_extrude = QDoubleSpinBox()
        self.spin_extrude.setRange(0.5, 1000)
        self.spin_extrude.setValue(12.0)
        self.spin_extrude.setSuffix(" мм")
        self.spin_extrude.valueChanged.connect(lambda: self.rebuild_3d(preserve_camera=True))
        solid_form.addRow("Базовая толщина:", self.spin_extrude)

        self.spin_shell = QDoubleSpinBox()
        self.spin_shell.setRange(0.0, 100.0)
        self.spin_shell.setSingleStep(0.5)
        self.spin_shell.setValue(0.0)
        self.spin_shell.setSuffix(" мм")
        self.spin_shell.setToolTip("0 = сплошная деталь; > 0 = полый корпус со стенкой заданной толщины")
        self.spin_shell.valueChanged.connect(self._on_3d_modifiers_changed)
        solid_form.addRow("Стенка (Полость):", self.spin_shell)

        self.combo_edge_mod = QComboBox()
        self.combo_edge_mod.addItem("Острые края", "none")
        self.combo_edge_mod.addItem("Скругление (Fillet)", "fillet")
        self.combo_edge_mod.addItem("Фаска (Chamfer)", "chamfer")
        self.combo_edge_mod.currentIndexChanged.connect(self._on_3d_modifiers_changed)
        solid_form.addRow("Обработка краёв:", self.combo_edge_mod)

        self.spin_edge_r = QDoubleSpinBox()
        self.spin_edge_r.setRange(0.2, 50.0)
        self.spin_edge_r.setSingleStep(0.5)
        self.spin_edge_r.setValue(1.5)
        self.spin_edge_r.setSuffix(" мм")
        self.spin_edge_r.valueChanged.connect(self._on_3d_modifiers_changed)
        solid_form.addRow("Радиус / Фаска:", self.spin_edge_r)

        layout.addWidget(solid_group)
        solid_group.hide()  # 3D controls are intentionally parked for now.

        # --- 3. Камера и визуализация 3D ---
        cam_group = QGroupBox("Камера и вид 3D")
        cam_layout = QVBoxLayout(cam_group)

        # Кнопки стандартных проекций
        views_row = QHBoxLayout()
        for title, code in [("Изометрия", "iso"), ("Сверху", "top"), ("Спереди", "front"), ("Справа", "right")]:
            btn = QPushButton(title)
            btn.clicked.connect(lambda checked=False, c=code: self.view_3d.set_standard_view(c))
            views_row.addWidget(btn)
        cam_layout.addLayout(views_row)

        vis_form = QFormLayout()
        self.combo_view_mode = QComboBox()
        self.combo_view_mode.addItem("Сплошной + Рёбра", "shaded_edges")
        self.combo_view_mode.addItem("Сплошной гладкий", "shaded")
        self.combo_view_mode.addItem("Каркас (Wireframe)", "wireframe")
        self.combo_view_mode.addItem("Полупрозрачный (X-Ray)", "xray")
        self.combo_view_mode.currentIndexChanged.connect(self._on_visual_style_changed)
        vis_form.addRow("Отображение:", self.combo_view_mode)

        self.combo_material = QComboBox()
        self.combo_material.addItem("Цвет темы", "accent")
        self.combo_material.addItem("Сталь (металл)", "steel")
        self.combo_material.addItem("Алюминий", "aluminum")
        self.combo_material.addItem("Латунь", "brass")
        self.combo_material.addItem("Пластик (3D-печать)", "plastic")
        self.combo_material.currentIndexChanged.connect(self._on_visual_style_changed)
        vis_form.addRow("Материал:", self.combo_material)

        cam_layout.addLayout(vis_form)
        layout.addWidget(cam_group)
        cam_group.hide()  # 3D controls are intentionally parked for now.

        self.lbl_3d_info = QLabel("Начертите контур слева для создания 3D")
        self.lbl_3d_info.setWordWrap(True)
        layout.addWidget(self.lbl_3d_info)
        self.lbl_3d_info.hide()

        layout.addStretch()
        dock.setWidget(root)
        self.addDockWidget(Qt.RightDockWidgetArea, dock)

    # --- Обработчики свойств ---
    def on_shape_selected(self, shape: dict | None):
        self._blocking_ui = True
        if shape is None:
            self.prop_group.setEnabled(False)
            self.lbl_type.setText("Не выбрано")
            self._blocking_ui = False
            return

        self.prop_group.setEnabled(True)
        stype = shape["type"]
        # Reset controls first so selecting a different entity never inherits
        # enabled fields from the previously selected entity.
        for control in (self.spin_x, self.spin_y, self.spin_w, self.spin_h):
            control.setEnabled(False)

        op_idx = self.combo_op_3d.findData(shape.get("op_3d", "auto"))
        self.combo_op_3d.setCurrentIndex(max(0, op_idx))
        self.spin_op_depth.setValue(float(shape.get("depth_3d", 5.0)))
        self.spin_op_depth.setEnabled(shape.get("op_3d", "auto") != "auto")

        if stype == "rect":
            self.lbl_type.setText("Прямоугольник")
            for control in (self.spin_x, self.spin_y, self.spin_w, self.spin_h): control.setEnabled(True)
            self.spin_x.setValue(shape["center"][0]); self.spin_y.setValue(shape["center"][1])
            self.spin_w.setValue(shape["width"]); self.spin_h.setValue(shape["height"])
        elif stype == "circle":
            self.lbl_type.setText("Окружность")
            self.spin_x.setEnabled(True); self.spin_y.setEnabled(True); self.spin_w.setEnabled(True)
            self.spin_x.setValue(shape["center"][0]); self.spin_y.setValue(shape["center"][1])
            self.spin_w.setValue(shape["radius"] * 2.0)
        elif stype == "ellipse":
            self.lbl_type.setText("Эллипс")
            for control in (self.spin_x, self.spin_y, self.spin_w, self.spin_h): control.setEnabled(True)
            self.spin_x.setValue(shape["center"][0]); self.spin_y.setValue(shape["center"][1])
            self.spin_w.setValue(shape["rx"] * 2.0); self.spin_h.setValue(shape["ry"] * 2.0)
        elif stype == "line":
            self.lbl_type.setText("Отрезок")
        elif stype == "polyline":
            self.lbl_type.setText("Полилиния")
        elif stype == "polygon":
            self.lbl_type.setText("Многоугольник")
        elif stype == "arc":
            self.lbl_type.setText("Дуга 180°")
        elif stype == "ray":
            self.lbl_type.setText("Луч")
        elif stype == "xline":
            self.lbl_type.setText("Вспомогательная линия")
        elif stype == "text":
            self.lbl_type.setText("Текст")
            self.spin_x.setEnabled(True); self.spin_y.setEnabled(True)
            self.spin_x.setValue(shape["position"][0]); self.spin_y.setValue(shape["position"][1])
        else:
            self.lbl_type.setText(str(stype))

        self._blocking_ui = False

    def on_prop_edited(self):
        if self._blocking_ui or not self.canvas_2d.selected_shape:
            return
        shape = self.canvas_2d.selected_shape
        op_code = self.combo_op_3d.currentData()
        shape["op_3d"] = op_code
        shape["depth_3d"] = self.spin_op_depth.value()
        self.spin_op_depth.setEnabled(op_code != "auto")

        if shape["type"] == "rect":
            shape["center"] = (self.spin_x.value(), self.spin_y.value())
            shape["width"] = self.spin_w.value()
            shape["height"] = self.spin_h.value()
            self.canvas_2d.sync_item_from_data(shape)

        elif shape["type"] == "circle":
            shape["center"] = (self.spin_x.value(), self.spin_y.value())
            shape["radius"] = self.spin_w.value() / 2.0
            self.canvas_2d.sync_item_from_data(shape)

        elif shape["type"] == "ellipse":
            shape["center"] = (self.spin_x.value(), self.spin_y.value())
            shape["rx"] = self.spin_w.value() / 2.0
            shape["ry"] = self.spin_h.value() / 2.0
            self.canvas_2d.sync_item_from_data(shape)

        elif shape["type"] == "text":
            shape["position"] = (self.spin_x.value(), self.spin_y.value())
            self.canvas_2d.sync_item_from_data(shape)

        self.rebuild_3d(preserve_camera=True)

    def _on_3d_modifiers_changed(self):
        self.view_3d.shell_thickness = self.spin_shell.value()
        self.view_3d.edge_mod_type = self.combo_edge_mod.currentData()
        self.view_3d.edge_mod_radius = self.spin_edge_r.value()
        self.rebuild_3d(preserve_camera=True)

    def _on_visual_style_changed(self):
        self.view_3d.view_mode = self.combo_view_mode.currentData()
        self.view_3d.material_preset = self.combo_material.currentData()
        self.rebuild_3d(preserve_camera=True)

    def rebuild_3d(self, preserve_camera=True):
        ok, msg = self.view_3d.build_from_2d(
            self.canvas_2d.shapes_data,
            self.spin_extrude.value(),
            preserve_camera=preserve_camera
        )
        self.lbl_3d_info.setText(msg)

    def on_cursor_moved(self, x: float, y: float, snap_hint: str):
        hint = f" | Привязка: {snap_hint}" if snap_hint else ""
        self.statusBar().showMessage(f"X: {x:.2f} мм  |  Y: {y:.2f} мм{hint}")

    def clear_workspace(self):
        self.canvas_2d.clear_all()
        self.view_3d.clear_view()
        self.lbl_3d_info.setText("Холст очищен")

    def open_settings(self):
        dlg = SettingsDialog(self.theme, self.apply_theme, self)
        dlg.exec()

    def apply_theme(self):
        self.app.setStyle("Fusion")
        self.app.setStyleSheet(self.theme.build_qss())
        self._apply_native_titlebar_theme()
        self.canvas_2d.refresh_theme()
        self.view_3d.refresh_theme()
        if self.view_3d.current_solid is not None:
            self.rebuild_3d(preserve_camera=True)

    def _apply_native_titlebar_theme(self):
        """Ask Windows 10/11 to render the native title bar in dark mode."""
        if sys.platform != "win32":
            return
        try:
            import ctypes
            hwnd = int(self.winId())
            value = ctypes.c_int(1 if self.theme.config.get("mode") == "dark" else 0)
            dwm = ctypes.windll.dwmapi
            # Attribute 20 is DWMWA_USE_IMMERSIVE_DARK_MODE on current Windows;
            # attribute 19 is used by some earlier Windows 10 builds.
            result = dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))
            if result != 0:
                dwm.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(value), ctypes.sizeof(value))
        except Exception:
            # Qt widget styling still applies if the OS does not support DWM dark title bars.
            pass

    def _run_update_worker(self, mode, update_info=None):
        current_thread = getattr(self, "_update_thread", None)
        if current_thread is not None and current_thread.isRunning():
            # The user can accept an update while the check worker is still
            # shutting down. Queue the download instead of silently dropping it.
            self._pending_update_job = (mode, update_info)
            if not getattr(self, "_pending_update_hooked", False):
                self._pending_update_hooked = True
                current_thread.finished.connect(self._start_pending_update_worker)
            return
        self._update_thread = QThread(self)
        self._update_worker = UpdateWorker(mode, update_info)
        self._update_worker.moveToThread(self._update_thread)
        self._update_thread.started.connect(self._update_worker.run)
        self._update_worker.finished.connect(self._update_finished)
        self._update_worker.failed.connect(self._update_failed)
        self._update_worker.progress.connect(self._update_progress)
        self._update_worker.finished.connect(self._update_thread.quit)
        self._update_worker.failed.connect(self._update_thread.quit)
        self._update_thread.finished.connect(self._update_worker.deleteLater)
        self._update_thread.start()

    def _start_pending_update_worker(self):
        self._pending_update_hooked = False
        pending = getattr(self, "_pending_update_job", None)
        self._pending_update_job = None
        if pending is not None:
            mode, update_info = pending
            QTimer.singleShot(0, lambda: self._run_update_worker(mode, update_info))

    def check_for_updates(self, silent=False):
        self._silent_update_check = bool(silent)
        self.statusBar().showMessage("Проверяем обновления CraftCAD...")
        self._run_update_worker("check")

    def _update_finished(self, result):
        if result.get("staged"):
            QMessageBox.information(self, "Обновление подготовлено",
                "Обновление загружено и проверено. CraftCAD сейчас закроется, установит новую версию и запустится снова.\n\nВаши settings.json и папки пользовательских проектов не затрагиваются.")
            self.app.quit()
            return
        if not result.get("is_update"):
            if not getattr(self, "_silent_update_check", False):
                QMessageBox.information(self, "Обновления", f"У вас актуальная версия CraftCAD {APP_VERSION}.\nПоследняя опубликованная версия: {result.get('version', '—')}.")
            self.statusBar().showMessage("CraftCAD обновлён до последней версии")
            return
        version = result.get("version", "новая версия")
        notes = result.get("changelog", "")
        message = f"Доступна CraftCAD {version}.\n\n{notes}\n\nСкачать и установить обновление?"
        answer = QMessageBox.question(self, "Доступно обновление", message,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        if answer == QMessageBox.Yes:
            self._update_info = result
            self._update_progress_dialog = QProgressDialog("Загрузка обновления...", "", 0, 100, self)
            self._update_progress_dialog.setWindowTitle("Обновление CraftCAD")
            self._update_progress_dialog.setWindowModality(Qt.WindowModal)
            self._update_progress_dialog.setValue(0)
            self._update_progress_dialog.show()
            self._run_update_worker("download", result)

    def _update_progress(self, value):
        dialog = getattr(self, "_update_progress_dialog", None)
        if dialog is not None:
            dialog.setValue(value)

    def _update_failed(self, error):
        dialog = getattr(self, "_update_progress_dialog", None)
        if dialog is not None:
            dialog.close()
        if not getattr(self, "_silent_update_check", False):
            QMessageBox.warning(self, "Не удалось обновить CraftCAD", str(error))
        self.statusBar().showMessage("Не удалось проверить/установить обновление")

    def save_project(self):
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить проект", "detail.ccad", "CraftCAD Project (*.ccad)")
        if not path:
            return
        serializable = []
        for s in self.canvas_2d.shapes_data:
            copy_s = {k: v for k, v in s.items() if k != "item"}
            serializable.append(copy_s)
        payload = {
            "extrude": self.spin_extrude.value(),
            "shell": self.spin_shell.value(),
            "edge_mod": self.combo_edge_mod.currentData(),
            "edge_r": self.spin_edge_r.value(),
            "shapes": serializable,
            "dimensions": [d["data"] for d in self.canvas_2d.dimension_items],
            "layers": self.canvas_2d.layers,
            "active_layer": self.canvas_2d.active_layer,
            "blocks": self.canvas_2d.block_library
        }
        Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        self.statusBar().showMessage(f"Проект сохранён: {path}")

    def open_project(self):
        path, _ = QFileDialog.getOpenFileName(self, "Открыть проект", "", "CraftCAD Project (*.ccad)")
        if not path:
            return
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
            self.canvas_2d.load_shapes(payload.get("shapes", []), payload.get("dimensions", []), payload.get("layers"), payload.get("active_layer", "0"), payload.get("blocks"))
            self.spin_extrude.setValue(payload.get("extrude", 12.0))
            self.spin_shell.setValue(payload.get("shell", 0.0))
            idx = self.combo_edge_mod.findData(payload.get("edge_mod", "none"))
            self.combo_edge_mod.setCurrentIndex(max(0, idx))
            self.spin_edge_r.setValue(payload.get("edge_r", 1.5))
            self.rebuild_3d(preserve_camera=False)
        except Exception as e:
            QMessageBox.warning(self, "Ошибка открытия", str(e))

    def export_3d_file(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Экспорт 3D-модели", "part.stl", "STL Mesh (*.stl);;STEP CAD (*.step)"
        )
        if path:
            ok, msg = self.view_3d.export_model(path)
            self.statusBar().showMessage(msg)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setApplicationName("CraftCAD 2D Pro")
    app.setOrganizationName("MAXIM CORPORATION")

    base_dir = Path(__file__).resolve().parent
    asset_dir = base_dir / "assets"
    splash_path = asset_dir / "craftcad_splash.png"
    icon_path = asset_dir / "craftcad_icon.png"

    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    splash = None
    if splash_path.exists():
        splash_pixmap = QPixmap(str(splash_path))
        if not splash_pixmap.isNull():
            splash_pixmap = splash_pixmap.scaled(
                1100, 620, Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
            splash = StartupSplash(splash_pixmap)
            splash.set_progress(2, "Запуск CraftCAD...")
            splash.show()
            app.processEvents()

    def startup_progress(value, message):
        if splash is not None:
            splash.set_progress(value, message)

    # Import the application's heavier modules only after the splash is visible.
    startup_progress(8, "Загрузка системных модулей...")
    from theme import ThemeManager, ACCENTS
    startup_progress(25, "Загрузка графического ядра...")
    from canvas_2d import CADCanvas2D
    startup_progress(43, "Загрузка 2D-инструментов...")
    from engine_3d import CADView3D
    startup_progress(56, "Подготовка интерфейса...")

    window = CraftCADWindow(app, startup_progress=startup_progress)
    window.showMaximized()
    startup_progress(100, "CraftCAD готов к работе")
    app.processEvents()
    if splash is not None:
        splash.finish(window)
    # Проверка выполняется после показа окна и не блокирует запуск приложения.
    QTimer.singleShot(5000, lambda: window.check_for_updates(silent=True))
    sys.exit(app.exec())
