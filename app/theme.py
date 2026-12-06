import json
from pathlib import Path

SETTINGS_DIR = Path.home() / ".craftcad"
SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
SETTINGS_FILE = SETTINGS_DIR / "settings.json"

PALETTES = {
    "dark": {
        "bg": "#18191e",
        "panel": "#21232b",
        "panel_alt": "#292c36",
        "border": "#363a47",
        "text": "#eceef4",
        "text_muted": "#8b92a5",
        "canvas_bg": "#121317",
        "grid_minor": "#1d1f26",
        "grid_major": "#2d313d",
        "snap": "#10b981",
    },
    "light": {
        "bg": "#f0f2f5",
        "panel": "#ffffff",
        "panel_alt": "#f8f9fa",
        "border": "#d1d5db",
        "text": "#111827",
        "text_muted": "#6b7280",
        "canvas_bg": "#fcfcfd",
        "grid_minor": "#eef0f4",
        "grid_major": "#d5d9e2",
        "snap": "#059669",
    },
}

ACCENTS = {
    "Синий (CAD)": "#3b82f6",
    "Оранжевый (Fusion)": "#f97316",
    "Изумрудный": "#10b981",
    "Фиолетовый": "#8b5cf6",
}


class ThemeManager:
    def __init__(self):
        self.config = {
            "mode": "dark",
            "accent_name": "Синий (CAD)",
            "font_family": "Segoe UI",
            "font_size": 10,
        }
        self.load()

    def load(self):
        if SETTINGS_FILE.exists():
            try:
                data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                self.config.update(data)
            except Exception:
                pass

    def save(self):
        SETTINGS_FILE.write_text(
            json.dumps(self.config, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )

    @property
    def colors(self) -> dict:
        palette = PALETTES[self.config["mode"]].copy()
        palette["accent"] = ACCENTS.get(self.config["accent_name"], "#3b82f6")
        return palette

    def build_qss(self) -> str:
        c = self.colors
        font = self.config["font_family"]
        size = self.config["font_size"]

        return f"""
        QWidget {{
            background-color: {c['bg']};
            color: {c['text']};
            font-family: "{font}";
            font-size: {size}pt;
        }}
        QToolBar {{
            background-color: {c['panel']};
            border-bottom: 1px solid {c['border']};
            spacing: 4px;
            padding: 4px 6px;
        }}
        QToolButton, QPushButton {{
            background-color: {c['panel_alt']};
            border: 1px solid {c['border']};
            border-radius: 4px;
            padding: 5px 10px;
        }}
        QToolButton:hover, QPushButton:hover {{
            border-color: {c['accent']};
        }}
        QToolButton:checked, QPushButton#PrimaryBtn {{
            background-color: {c['accent']};
            color: #ffffff;
            border-color: {c['accent']};
            font-weight: bold;
        }}
        QGroupBox {{
            border: 1px solid {c['border']};
            border-radius: 6px;
            margin-top: 10px;
            padding-top: 10px;
            font-weight: bold;
        }}
        QGroupBox::title {{
            subcontrol-origin: margin;
            left: 10px;
            padding: 0 4px;
            color: {c['text_muted']};
        }}
        QDockWidget::title {{
            background-color: {c['panel']};
            padding: 6px 8px;
            border-bottom: 1px solid {c['border']};
            font-weight: bold;
        }}
        QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {{
            background-color: {c['bg']};
            border: 1px solid {c['border']};
            border-radius: 4px;
            padding: 4px 6px;
        }}
        QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QLineEdit:focus {{
            border-color: {c['accent']};
        }}
        QSplitter::handle {{
            background-color: {c['border']};
            width: 3px;
        }}
        QStatusBar {{
            background-color: {c['panel']};
            border-top: 1px solid {c['border']};
            color: {c['text_muted']};
        }}
        QMenuBar {{ background-color: {c['panel']}; color: {c['text']}; border-bottom: 1px solid {c['border']}; }}
        QMenuBar::item {{ padding: 6px 10px; background: transparent; }}
        QMenuBar::item:selected {{ background-color: {c['panel_alt']}; color: {c['text']}; }}
        QMenu {{ background-color: {c['panel']}; color: {c['text']}; border: 1px solid {c['border']}; padding: 4px; }}
        QMenu::item {{ padding: 6px 26px 6px 22px; border-radius: 3px; }}
        QMenu::item:selected {{ background-color: {c['accent']}; color: #ffffff; }}
        QMenu::separator {{ height: 1px; background: {c['border']}; margin: 4px 8px; }}
        QScrollBar:vertical {{ background: {c['bg']}; width: 11px; margin: 0; }}
        QScrollBar::handle:vertical {{ background: {c['border']}; min-height: 24px; border-radius: 5px; }}
        QScrollBar::handle:vertical:hover {{ background: {c['text_muted']}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollBar:horizontal {{ background: {c['bg']}; height: 11px; margin: 0; }}
        QScrollBar::handle:horizontal {{ background: {c['border']}; min-width: 24px; border-radius: 5px; }}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
        QToolTip {{ background: {c['panel_alt']}; color: {c['text']}; border: 1px solid {c['border']}; padding: 5px; }}
        QHeaderView::section {{ background: {c['panel_alt']}; color: {c['text']}; border: 0; border-right: 1px solid {c['border']}; padding: 5px; }}
        QMainWindow::separator {{ background: {c['border']}; width: 3px; height: 3px; }}
        """
