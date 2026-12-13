"""Light and dark themes: one set of named colours per theme, used by every window.

Text colours are chosen to meet WCAG AA contrast (4.5:1) on their backgrounds.
"""
from __future__ import annotations

from string import Template

THEMES = ("dark", "light")

PALETTES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#0E1014", "card": "#161920", "card_border": "#232833",
        "text": "#E9ECF2", "muted": "#8A93A3", "field": "#C5CBD6",
        "input": "#0F1217", "input_border": "#2A303C", "input_hover": "#3A4253",
        "accent": "#7C93FF", "selection": "#3A4BB0", "popup_sel": "#26304F",
        "button": "#222734", "button_border": "#2E3544", "button_hover": "#2A3040", "button_pressed": "#1E2330",
        "capture_bg": "#141A2E", "capture_text": "#AFC0FF",
        "seg_text": "#A9B1BF", "seg_checked": "#2B3350", "seg_checked_text": "#FFFFFF",
        "meter": "#3DDC97", "track": "#232833", "paused": "#5D6575",
        "row": "#12151B", "row_border": "#20242E",
        "ok": "#3DDC97", "warn": "#FFB547", "error": "#FF7A85",
        "primary": "#3A4BB0", "primary_border": "#4A5CC8", "primary_hover": "#4558C4",
        "danger_bg": "#3A1E24", "danger_border": "#6B2B36", "danger_text": "#FF9AA3",
        "disabled_text": "#5D6575", "disabled_bg": "#1A1E26",
        "welcome_bg": "#1B2240", "welcome_border": "#2D3A73", "welcome_text": "#DDE3FF",
        "scroll": "#2A303C", "switch_off": "#2A303C",
        # status chip: (text, background)
        "chip_ready": "#3DDC97,#12291F", "chip_error": "#FF7A85,#2E1519",
        "chip_paused": "#8A93A3,#1C2029", "chip_busy": "#FFB547,#2D2412",
        # floating pill
        "pill_bg": "18,20,26,240", "pill_border": "255,255,255,28", "pill_text": "#F2F4F8",
        "pill_muted": "#9AA3B2", "pill_glyph": "#12141A",
        "pill_red": "#FF4D5E", "pill_green": "#3DDC97", "pill_amber": "#FFB547", "pill_blue": "#7C93FF",
    },
    "light": {
        "bg": "#F4F5F8", "card": "#FFFFFF", "card_border": "#E2E5EC",
        "text": "#1A1D24", "muted": "#5F6776", "field": "#333A46",
        "input": "#FFFFFF", "input_border": "#CDD2DC", "input_hover": "#A9B0BE",
        "accent": "#4F5BD5", "selection": "#C9D1FF", "popup_sel": "#E4E8FF",
        "button": "#EEF0F5", "button_border": "#D5D9E2", "button_hover": "#E4E7EE", "button_pressed": "#DADEE7",
        "capture_bg": "#EEF1FF", "capture_text": "#3A4BB0",
        "seg_text": "#5F6776", "seg_checked": "#DFE4FF", "seg_checked_text": "#1F2A80",
        "meter": "#1E9E6A", "track": "#E4E7EE", "paused": "#A9B0BE",
        "row": "#F8F9FB", "row_border": "#E4E7EE",
        "ok": "#137A4E", "warn": "#A15C00", "error": "#C42B3B",
        "primary": "#4F5BD5", "primary_border": "#4350C2", "primary_hover": "#4350C2",
        "danger_bg": "#FDECEE", "danger_border": "#F3B8BF", "danger_text": "#C42B3B",
        "disabled_text": "#9AA1AE", "disabled_bg": "#F1F2F5",
        "welcome_bg": "#EEF1FF", "welcome_border": "#C9D1FF", "welcome_text": "#1F2A80",
        "scroll": "#CDD2DC", "switch_off": "#C3C8D2",
        "chip_ready": "#137A4E,#E3F5EC", "chip_error": "#C42B3B,#FDECEE",
        "chip_paused": "#5F6776,#EEF0F5", "chip_busy": "#A15C00,#FFF3E0",
        "pill_bg": "255,255,255,245", "pill_border": "0,0,0,32", "pill_text": "#1A1D24",
        "pill_muted": "#5F6776", "pill_glyph": "#FFFFFF",
        "pill_red": "#E5384D", "pill_green": "#1E9E6A", "pill_amber": "#D98200", "pill_blue": "#4F5BD5",
    },
}

_STYLE = Template("""
QWidget#root { background: $bg; }
QWidget { color: $text; font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif; font-size: 10pt; }
QScrollArea { border: none; background: transparent; }
QScrollArea > QWidget > QWidget { background: transparent; }
QFrame#card { background: $card; border: 1px solid $card_border; border-radius: 14px; }
QLabel#title { font-size: 17pt; font-weight: 600; }
QLabel#subtitle, QLabel#muted { color: $muted; }
QLabel#section { font-size: 11pt; font-weight: 600; }
QLabel#fieldlabel { color: $field; }
QLabel#error { color: $error; }
QLabel#welcome { background: $welcome_bg; border: 1px solid $welcome_border; border-radius: 12px; padding: 12px 14px; color: $welcome_text; }
QComboBox, QPlainTextEdit {
    background: $input; border: 1px solid $input_border; border-radius: 9px; padding: 7px 10px;
    selection-background-color: $selection;
}
QComboBox:hover, QPlainTextEdit:hover { border-color: $input_hover; }
QComboBox:focus, QPlainTextEdit:focus { border-color: $accent; }
QComboBox::drop-down { border: none; width: 26px; }
QComboBox::down-arrow { image: url("$chevron"); width: 12px; height: 8px; margin-right: 10px; }
QComboBox QAbstractItemView { background: $card; border: 1px solid $input_border; outline: none;
    selection-background-color: $popup_sel; selection-color: $text; padding: 4px; }
QPushButton { background: $button; border: 1px solid $button_border; border-radius: 9px; padding: 7px 14px; }
QPushButton:hover { background: $button_hover; }
QPushButton:pressed { background: $button_pressed; }
QPushButton#hotkey { background: $input; border: 1px solid $input_border; font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 11pt; padding: 10px 14px; text-align: left; }
QPushButton#hotkey:hover { border-color: $input_hover; }
QPushButton#hotkey[capturing="true"] { border: 1px solid $accent; background: $capture_bg; color: $capture_text; }
QPushButton#seg { background: transparent; border: none; border-radius: 8px; padding: 8px 6px; color: $seg_text; }
QPushButton#seg:hover { color: $text; }
QPushButton#seg:checked { background: $seg_checked; color: $seg_checked_text; font-weight: 600; }
QFrame#segwrap { background: $input; border: 1px solid $input_border; border-radius: 10px; }
QProgressBar { background: $input; border: 1px solid $input_border; border-radius: 5px; max-height: 10px; }
QProgressBar::chunk { background: $meter; border-radius: 4px; }
QProgressBar#dl { max-height: 6px; border-radius: 3px; border: none; background: $track; }
QProgressBar#dl::chunk { background: $accent; border-radius: 3px; }
QProgressBar#dl[paused="true"]::chunk { background: $paused; }
QFrame#row { background: $row; border: 1px solid $row_border; border-radius: 10px; }
QLabel#rowtitle { font-weight: 600; }
QLabel#mono { color: $muted; font-family: "Cascadia Mono", "Consolas", monospace; font-size: 9pt; }
QLabel#ok { color: $ok; }
QLabel#warn { color: $warn; }
QPushButton#small { padding: 5px 12px; font-size: 9pt; }
QPushButton#primary { background: $primary; border: 1px solid $primary_border; color: white; }
QPushButton#primary:hover { background: $primary_hover; }
QPushButton#danger:hover { background: $danger_bg; border-color: $danger_border; color: $danger_text; }
QPushButton:disabled { color: $disabled_text; background: $disabled_bg; border-color: $card_border; }
QFrame#row QPushButton { padding: 5px 12px; font-size: 9pt; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 4px; }
QScrollBar::handle:vertical { background: $scroll; border-radius: 4px; min-height: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
QMessageBox { background: $bg; }
""")

_MENU = Template(
    "QMenu{background:$card;color:$text;border:1px solid $input_border;padding:6px;}"
    "QMenu::item{padding:7px 22px;border-radius:6px;}"
    "QMenu::item:selected{background:$popup_sel;}"
    "QMenu::item:disabled{color:$disabled_text;}"
    "QMenu::separator{height:1px;background:$input_border;margin:5px 8px;}"
)


def palette(name: str) -> dict[str, str]:
    return PALETTES.get(name, PALETTES["dark"])


def window_style(name: str, chevron_path: str) -> str:
    return _STYLE.substitute(palette(name), chevron=chevron_path)


def menu_style(name: str) -> str:
    return _MENU.substitute(palette(name))


def chip(name: str, kind: str) -> tuple[str, str]:
    key = {"ready": "chip_ready", "error": "chip_error", "paused": "chip_paused"}.get(kind, "chip_busy")
    fg, bg = palette(name)[key].split(",")
    return fg, bg


def rgba(value: str) -> tuple[int, ...]:
    return tuple(int(v) for v in value.split(","))
