"""Dark theme matching the design mockup."""

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

BG = "#0f1216"
PANEL = "#171b21"
BORDER = "#262c35"
TEXT = "#e6e9ee"
MUTED = "#9aa4b2"
AMBER = "#f5a524"
BLUE = "#5cb8ff"
GREEN = "#3ddc84"
RED = "#ff8f8f"

STYLESHEET = f"""
QWidget {{ background: {BG}; color: {TEXT}; font-size: 13px; }}
QToolBar, QStatusBar {{ background: {PANEL}; border: none; spacing: 8px; padding: 6px; }}
QStatusBar QLabel {{ color: {MUTED}; padding: 0 4px; font-family: 'JetBrains Mono', Consolas, monospace; font-size: 11px; }}
QPushButton, QComboBox {{
    background: {BG}; border: 1px solid {BORDER}; border-radius: 8px;
    padding: 6px 12px; min-height: 20px;
}}
QPushButton:hover, QComboBox:hover {{ border-color: #3a4250; }}
QPushButton:disabled, QComboBox:disabled {{ color: #5b6472; }}
QPushButton#primary {{ background: {AMBER}; color: #0b0d10; border: none; font-weight: 600; }}
QPushButton#primary:disabled {{ background: #4a3d22; color: #8a7a5a; }}
QPushButton#dutOn {{ color: {GREEN}; border-color: #2c5a40; }}
QPushButton#dutOff {{ color: {MUTED}; }}
QPushButton#dutFault {{ color: #0b0d10; background: {RED}; border: none; font-weight: 600; }}
QComboBox QAbstractItemView {{ background: {PANEL}; selection-background-color: #2a313b; }}
QCheckBox, QWidget#spacer {{ background: transparent; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid #3a4250; border-radius: 4px; background: {BG}; }}
QCheckBox::indicator:checked {{ background: {AMBER}; border-color: {AMBER}; }}
QCheckBox:disabled {{ color: #5b6472; }}
QFrame#card QLabel, QFrame#card QRadioButton, QFrame#card QCheckBox {{ background: transparent; }}
QRadioButton {{ background: transparent; spacing: 8px; }}
QRadioButton::indicator {{ width: 14px; height: 14px; border: 1px solid #3a4250; border-radius: 8px; background: {BG}; }}
QRadioButton::indicator:checked {{ background: {AMBER}; border-color: {AMBER}; }}
QRadioButton:disabled {{ color: #5b6472; }}
QFrame#card {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 10px; }}
QLabel#cardTitle {{ color: {MUTED}; font-size: 11px; font-weight: 600; letter-spacing: 1px; background: transparent; }}
QLabel#cardSource {{ color: #5b6472; font-size: 10px; background: transparent; }}
QLabel#cardValue {{ font-family: 'JetBrains Mono', Consolas, monospace; font-size: 22px; background: transparent; }}
QMenuBar {{ background: {PANEL}; color: {MUTED}; padding: 2px 6px; }}
QMenuBar::item:selected {{ background: #1d222a; color: {TEXT}; border-radius: 4px; }}
QMenu {{ background: {PANEL}; border: 1px solid {BORDER}; padding: 4px; }}
QMenu::item {{ padding: 6px 18px; border-radius: 4px; }}
QMenu::item:selected {{ background: #2a313b; }}
QMenu::item:disabled {{ color: #5b6472; }}
QPushButton#rec {{ color: {RED}; }}
QPushButton#recording {{ color: #0b0d10; background: {RED}; border: none; font-weight: 600;
    font-family: 'JetBrains Mono', Consolas, monospace; }}
QPushButton#live {{ color: {GREEN}; border-color: #2c5a40; font-weight: 600; }}
QLabel#hint {{ color: #7d8796; font-size: 11px; background: transparent; }}
QLabel#chargeCell {{ font-family: 'JetBrains Mono', Consolas, monospace; font-size: 12px; background: transparent; }}
QLineEdit {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 6px; padding: 4px 8px; }}
QLineEdit:focus {{ border-color: #3a4250; }}
QTabWidget::pane {{ border: none; }}
QTabBar::tab {{ background: transparent; color: {MUTED}; padding: 6px 14px; border: none; border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {AMBER}; }}
QTableView, QTableWidget {{
    background: {PANEL}; border: 1px solid {BORDER}; border-radius: 10px; color: #c3cad4;
    selection-background-color: #2a313b; selection-color: {TEXT}; gridline-color: {BORDER};
}}
QHeaderView::section {{ background: {PANEL}; color: {MUTED}; border: none; border-bottom: 1px solid {BORDER}; padding: 4px 6px; font-size: 11px; }}
QSplitter::handle {{ background: transparent; height: 6px; }}
QDialog {{ background: {BG}; }}
QLabel#wizTitle {{ font-size: 20px; font-weight: 600; background: transparent; }}
QLabel#wizBody {{ color: #c3cad4; background: transparent; }}
QLabel#wiring {{ font-family: 'JetBrains Mono', Consolas, monospace; font-size: 12px; color: {BLUE};
    background: {PANEL}; border: 1px solid {BORDER}; border-radius: 8px; padding: 8px 10px; }}
QListWidget#steps {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 10px; padding: 6px; }}
QListWidget#steps::item {{ padding: 8px; border-radius: 6px; color: {MUTED}; }}
QListWidget#steps::item:selected {{ background: #1d222a; color: {TEXT}; border: 1px solid {AMBER}; }}
QProgressBar {{ background: {PANEL}; border: none; border-radius: 3px; }}
QProgressBar::chunk {{ background: {AMBER}; border-radius: 3px; }}
QPlainTextEdit {{
    background: {PANEL}; border: 1px solid {BORDER}; border-radius: 10px;
    font-family: 'JetBrains Mono', Consolas, monospace; font-size: 12px; color: #c3cad4;
}}
"""


def apply(app: QApplication) -> None:
    app.setStyle("Fusion")
    pal = QPalette()
    for role, color in [
        (QPalette.Window, BG), (QPalette.Base, PANEL), (QPalette.AlternateBase, BG),
        (QPalette.Text, TEXT), (QPalette.WindowText, TEXT), (QPalette.Button, BG),
        (QPalette.ButtonText, TEXT), (QPalette.Highlight, "#2a313b"),
        (QPalette.HighlightedText, TEXT), (QPalette.ToolTipBase, PANEL), (QPalette.ToolTipText, TEXT),
    ]:
        pal.setColor(role, QColor(color))
    app.setPalette(pal)
    app.setStyleSheet(STYLESHEET)
