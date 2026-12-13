"""Settings window. Changes apply (and save) immediately; there is no Save button to forget."""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRectF, QSize, Qt, QTimer, Signal, Property
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter
from PySide6.QtWidgets import (
    QAbstractButton, QButtonGroup, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QPlainTextEdit,
    QProgressBar, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from . import audio, config
from .downloads import human

ASSETS = Path(__file__).resolve().parent.parent / "assets"

STYLE = """
QWidget#root { background: #0E1014; }
QWidget { color: #E9ECF2; font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif; font-size: 10pt; }
QScrollArea { border: none; background: transparent; }
QScrollArea > QWidget > QWidget { background: transparent; }
QFrame#card { background: #161920; border: 1px solid #232833; border-radius: 14px; }
QLabel#title { font-size: 17pt; font-weight: 600; }
QLabel#subtitle, QLabel#muted { color: #8A93A3; }
QLabel#section { font-size: 11pt; font-weight: 600; }
QLabel#fieldlabel { color: #C5CBD6; }
QLabel#error { color: #FF7A85; }
QLabel#welcome { background: #1B2240; border: 1px solid #2D3A73; border-radius: 12px; padding: 12px 14px; color: #DDE3FF; }
QComboBox, QPlainTextEdit {
    background: #0F1217; border: 1px solid #2A303C; border-radius: 9px; padding: 7px 10px;
    selection-background-color: #3A4BB0;
}
QComboBox:hover, QPlainTextEdit:hover { border-color: #3A4253; }
QComboBox:focus, QPlainTextEdit:focus { border-color: #7C93FF; }
QComboBox::drop-down { border: none; width: 26px; }
QComboBox::down-arrow { image: url("@CHEVRON@"); width: 12px; height: 8px; margin-right: 10px; }
QComboBox QAbstractItemView { background: #161920; border: 1px solid #2A303C; outline: none;
    selection-background-color: #26304F; padding: 4px; }
QPushButton { background: #222734; border: 1px solid #2E3544; border-radius: 9px; padding: 7px 14px; }
QPushButton:hover { background: #2A3040; }
QPushButton:pressed { background: #1E2330; }
QPushButton#hotkey { background: #0F1217; border: 1px solid #2A303C; font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 11pt; padding: 10px 14px; text-align: left; }
QPushButton#hotkey:hover { border-color: #3A4253; }
QPushButton#hotkey[capturing="true"] { border: 1px solid #7C93FF; background: #141A2E; color: #AFC0FF; }
QPushButton#seg { background: transparent; border: none; border-radius: 8px; padding: 8px 6px; color: #A9B1BF; }
QPushButton#seg:hover { color: #E9ECF2; }
QPushButton#seg:checked { background: #2B3350; color: #FFFFFF; font-weight: 600; }
QFrame#segwrap { background: #0F1217; border: 1px solid #2A303C; border-radius: 10px; }
QProgressBar { background: #0F1217; border: 1px solid #2A303C; border-radius: 5px; max-height: 10px; }
QProgressBar::chunk { background: #3DDC97; border-radius: 4px; }
QProgressBar#dl { max-height: 6px; border-radius: 3px; border: none; background: #232833; }
QProgressBar#dl::chunk { background: #7C93FF; border-radius: 3px; }
QProgressBar#dl[paused="true"]::chunk { background: #5D6575; }
QFrame#row { background: #12151B; border: 1px solid #20242E; border-radius: 10px; }
QLabel#rowtitle { font-weight: 600; }
QLabel#mono { color: #8A93A3; font-family: "Cascadia Mono", "Consolas", monospace; font-size: 9pt; }
QLabel#ok { color: #3DDC97; }
QLabel#warn { color: #FFB547; }
QPushButton#small { padding: 5px 12px; font-size: 9pt; }
QPushButton#primary { background: #3A4BB0; border: 1px solid #4A5CC8; color: white; }
QPushButton#primary:hover { background: #4558C4; }
QPushButton#danger:hover { background: #3A1E24; border-color: #6B2B36; color: #FF9AA3; }
QPushButton:disabled { color: #5D6575; background: #1A1E26; border-color: #232833; }
QFrame#row QPushButton { padding: 5px 12px; font-size: 9pt; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 4px; }
QScrollBar::handle:vertical { background: #2A303C; border-radius: 4px; min-height: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
"""


class Switch(QAbstractButton):
    """An iOS/Windows-11 style toggle."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(42, 24)
        self._pos = 0.0
        self._anim = QPropertyAnimation(self, b"knob", self)
        self._anim.setDuration(120)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self.toggled.connect(self._animate)

    def _get(self):
        return self._pos

    def _set(self, v):
        self._pos = v
        self.update()

    knob = Property(float, _get, _set)

    def _animate(self, on):
        self._anim.stop()
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def setChecked(self, on):  # noqa: N802 (Qt naming)
        super().setChecked(on)
        self._anim.stop()
        self._pos = 1.0 if on else 0.0
        self.update()

    def sizeHint(self):
        return QSize(42, 24)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        off, on = QColor("#2A303C"), QColor("#7C93FF")
        track = QColor(
            int(off.red() + (on.red() - off.red()) * self._pos),
            int(off.green() + (on.green() - off.green()) * self._pos),
            int(off.blue() + (on.blue() - off.blue()) * self._pos),
        )
        p.setPen(Qt.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(0, 0, 42, 24), 12, 12)
        p.setBrush(QColor("#FFFFFF"))
        x = 3 + self._pos * 18
        p.drawEllipse(QRectF(x, 3, 18, 18))
        p.end()


class HotkeyButton(QPushButton):
    """Click, then press the new key combination. Esc cancels."""

    captured = Signal(int, int, str)  # vk, mods, label
    capturing = Signal(bool)

    def __init__(self, label: str):
        super().__init__(label)
        self.setObjectName("hotkey")
        self.setCursor(Qt.PointingHandCursor)
        self._label = label
        self._active = False
        self.clicked.connect(self.start)

    def set_label(self, label: str):
        self._label = label
        if not self._active:
            self.setText(label)

    def start(self):
        if self._active:
            return
        self._active = True
        self.setProperty("capturing", True)
        self.style().unpolish(self)
        self.style().polish(self)
        self.setText("Press your new shortcut…   (Esc to cancel)")
        self.capturing.emit(True)
        self.setFocus()

    def stop(self):
        if not self._active:
            return
        self._active = False
        self.setProperty("capturing", False)
        self.style().unpolish(self)
        self.style().polish(self)
        self.setText(self._label)
        self.capturing.emit(False)

    def focusOutEvent(self, e):
        self.stop()
        super().focusOutEvent(e)

    def event(self, e):
        # Grab Tab too while capturing, instead of moving focus.
        if getattr(self, "_active", False) and e.type() == e.Type.KeyPress:
            self.keyPressEvent(e)
            return True
        return super().event(e)

    def keyPressEvent(self, e):
        if not self._active:
            return super().keyPressEvent(e)
        key = e.key()
        if key == Qt.Key_Escape:
            self.stop()
            return
        if key in (Qt.Key_Control, Qt.Key_Alt, Qt.Key_Shift, Qt.Key_Meta, Qt.Key_AltGr):
            return  # wait for the real key
        q = e.modifiers()
        mods = 0
        if q & Qt.ControlModifier:
            mods |= config.MOD_CONTROL
        if q & Qt.AltModifier:
            mods |= config.MOD_ALT
        if q & Qt.ShiftModifier:
            mods |= config.MOD_SHIFT
        if q & Qt.MetaModifier:
            mods |= config.MOD_WIN
        vk = int(e.nativeVirtualKey()) if sys.platform == "win32" else 0
        name = QKeySequence(key).toString(QKeySequence.NativeText) or f"Key {vk}"
        if not config.is_valid_hotkey(vk, mods):
            self.setText("Use Ctrl, Alt or Win plus a key, e.g. Ctrl + Alt + Space")
            return
        label = config.hotkey_label(vk, mods, name)[: config.MAX_LABEL_CHARS]
        self._label = label
        self.stop()
        self.captured.emit(vk, mods, label)


def _card(title: str, subtitle: str = ""):
    card = QFrame()
    card.setObjectName("card")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(18, 16, 18, 18)
    lay.setSpacing(10)
    t = QLabel(title)
    t.setObjectName("section")
    lay.addWidget(t)
    if subtitle:
        s = QLabel(subtitle)
        s.setObjectName("muted")
        s.setWordWrap(True)
        lay.addWidget(s)
    return card, lay


def _toggle_row(text: str, hint: str, switch: Switch):
    row = QHBoxLayout()
    row.setSpacing(12)
    col = QVBoxLayout()
    col.setSpacing(1)
    a = QLabel(text)
    a.setObjectName("fieldlabel")
    col.addWidget(a)
    if hint:
        b = QLabel(hint)
        b.setObjectName("muted")
        b.setWordWrap(True)
        col.addWidget(b)
    row.addLayout(col, 1)
    row.addWidget(switch, 0, Qt.AlignVCenter)
    return row


def _fmt_eta(seconds):
    if seconds is None:
        return ""
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} s left"
    if seconds < 3600:
        return f"{seconds // 60} min left"
    return f"{seconds // 3600} h {seconds % 3600 // 60} min left"


def model_title(name: str) -> tuple[str, str]:
    if name == "distil-large-v3.5":
        return "Old Accurate · English (no longer used)", "~1.5 GB"
    for _q, (en, multi, size, label) in config.MODELS.items():
        if name == en == multi:
            return f"{label} · English + Bangla", size
        if name == en:
            return f"{label} · English", size
        if name == multi:
            return f"{label} · Multilingual (Bangla)", size
    return name, ""


class DownloadRow(QFrame):
    """One download: title, status line, progress bar and the right buttons for its state."""

    action = Signal(str, str)  # key, verb: start|pause|cancel|delete

    def __init__(self, key: str, title: str, mono: str, approx: str):
        super().__init__()
        self.key, self.approx = key, approx
        self.setObjectName("row")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(8)
        col = QVBoxLayout()
        col.setSpacing(1)
        t = QHBoxLayout()
        t.setSpacing(8)
        self.title = QLabel(title)
        self.title.setObjectName("rowtitle")
        t.addWidget(self.title)
        m = QLabel(mono)
        m.setObjectName("mono")
        t.addWidget(m)
        t.addStretch(1)
        col.addLayout(t)
        self.sub = QLabel()
        self.sub.setObjectName("muted")
        self.sub.setWordWrap(True)
        col.addWidget(self.sub)
        top.addLayout(col, 1)
        self.b1, self.b2 = QPushButton(), QPushButton()
        for b in (self.b1, self.b2):
            b.setObjectName("small")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, btn=b: self._clicked(btn))
            top.addWidget(b, 0, Qt.AlignTop)
        lay.addLayout(top)
        self.bar = QProgressBar()
        self.bar.setObjectName("dl")
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        lay.addWidget(self.bar)
        self._verbs = {}

    def _clicked(self, btn):
        verb = self._verbs.get(btn)
        if verb:
            self.action.emit(self.key, verb)

    def _buttons(self, *specs):
        for btn, spec in zip((self.b1, self.b2), list(specs) + [None, None]):
            if spec is None:
                btn.hide()
                self._verbs[btn] = None
                continue
            text, verb, kind, enabled = (spec + (True,))[:4] if len(spec) == 3 else spec
            btn.setText(text)
            btn.setObjectName({"primary": "primary", "danger": "danger"}.get(kind, "small"))
            btn.setProperty("class", kind)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
            btn.setEnabled(enabled)
            btn.show()
            self._verbs[btn] = verb

    def update_job(self, job, in_use: bool = False):
        st = job.state
        pct = int(job.done * 1000 / job.total) if job.total else 0
        self.bar.setValue(pct)
        self.bar.setProperty("paused", st in ("paused", "error"))
        self.bar.style().unpolish(self.bar)
        self.bar.style().polish(self.bar)
        self.bar.setVisible(st in ("running", "queued", "verifying", "paused", "error") and job.total > 0)
        self.sub.setObjectName("muted")
        if st == "missing":
            self.sub.setText(f"Not downloaded · {self.approx}")
            self._buttons(("Download", "start", "primary"))
        elif st == "queued":
            self.sub.setText("Waiting for the current download to finish…")
            self._buttons(("Cancel", "cancel", "danger"))
        elif st == "running":
            parts = [f"{human(job.done)} of {human(job.total)}" if job.total else "Starting…"]
            if job.speed > 1:
                parts.append(f"{human(job.speed)}/s")
            if job.eta is not None:
                parts.append(_fmt_eta(job.eta))
            self.sub.setText(f"{pct / 10:.0f}% · " + " · ".join(parts) if job.total else parts[0])
            self._buttons(("Pause", "pause", "small"), ("Cancel", "cancel", "danger"))
        elif st == "verifying":
            self.sub.setText("Checking the downloaded files…")
            self._buttons(("Pause", "pause", "small", False), ("Cancel", "cancel", "danger"))
        elif st == "paused":
            done = f" · {human(job.done)} of {human(job.total)} ({pct / 10:.0f}%)" if job.total else ""
            self.sub.setText(f"Paused{done}")
            self._buttons(("Resume", "start", "primary"), ("Cancel", "cancel", "danger"))
        elif st == "done":
            size = human(job.installed_bytes) if job.installed_bytes else ""
            self.sub.setText(f"✓ Downloaded{' · ' + size if size else ''}{' · in use' if in_use else ''}")
            self.sub.setObjectName("ok")
            self._buttons(("Delete", "delete", "danger", not in_use))
            if in_use:
                self.b1.setToolTip("In use right now. Switch to another model first.")
        elif st == "error":
            self.sub.setText(job.error or "Download failed")
            self.sub.setObjectName("error")
            self._buttons(("Retry", "start", "primary"), ("Cancel", "cancel", "danger"))
        self.sub.style().unpolish(self.sub)
        self.sub.style().polish(self.sub)


class Segmented(QFrame):
    """Pill-style exclusive choice."""

    chosen = Signal(str)

    def __init__(self, options: list[tuple[str, str]], current: str):
        super().__init__()
        self.setObjectName("segwrap")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(4)
        self.group = QButtonGroup(self)
        self.buttons = {}
        for key, label in options:
            b = QPushButton(label)
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setChecked(key == current)
            self.group.addButton(b)
            self.buttons[key] = b
            lay.addWidget(b)
            b.clicked.connect(lambda _=False, k=key: self.chosen.emit(k))

    def set_current(self, key: str):
        if key in self.buttons:
            self.buttons[key].setChecked(True)


class SettingsWindow(QWidget):
    changed = Signal(object, set)  # Settings, set of changed field names
    hotkey_capturing = Signal(bool)
    download_action = Signal(str, str)  # key, verb
    storage_requested = Signal(str)  # new folder chosen by the user
    retry_gpu = Signal()

    def __init__(self, settings: config.Settings, icon: QIcon, gpu_info: dict | None):
        super().__init__()
        self.s = settings
        self.gpu_info = gpu_info
        self.rows: dict[str, DownloadRow] = {}
        self.setObjectName("root")
        self.setWindowTitle(config.APP_NAME)
        self.setWindowIcon(icon)
        self.setStyleSheet(STYLE.replace("@CHEVRON@", (ASSETS / "chevron.png").as_posix()))
        self.resize(580, 860)
        self.setMinimumSize(500, 540)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(26, 24, 26, 26)
        lay.setSpacing(14)

        # ---- header ----
        head = QHBoxLayout()
        head.setSpacing(14)
        logo = QLabel()
        logo.setPixmap(icon.pixmap(48, 48))
        head.addWidget(logo, 0, Qt.AlignTop)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        title = QLabel(config.APP_NAME)
        title.setObjectName("title")
        sub = QLabel("Private voice typing that runs entirely on this PC.")
        sub.setObjectName("subtitle")
        tcol.addWidget(title)
        tcol.addWidget(sub)
        head.addLayout(tcol, 1)
        self.status = QLabel()
        self.status.setAlignment(Qt.AlignCenter)
        head.addWidget(self.status, 0, Qt.AlignTop)
        lay.addLayout(head)
        self.set_status("loading", "Starting…")

        self.welcome = QLabel()
        self.welcome.setObjectName("welcome")
        self.welcome.setWordWrap(True)
        self.welcome.setVisible(settings.first_run)
        lay.addWidget(self.welcome)

        # ---- shortcut ----
        card, c = _card("Shortcut", "")
        self.hotkey = HotkeyButton(settings.hotkey_label)
        self.hotkey.captured.connect(self._on_hotkey)
        self.hotkey.capturing.connect(self.hotkey_capturing)
        c.addWidget(self.hotkey)
        self.hotkey_error = QLabel()
        self.hotkey_error.setObjectName("error")
        self.hotkey_error.setWordWrap(True)
        self.hotkey_error.hide()
        c.addWidget(self.hotkey_error)
        how = QLabel(
            "<b>Hold</b> the shortcut and speak, <b>release</b> to type.<br>"
            "<b>Tap</b> it once for hands-free mode, tap again to finish.<br>"
            "<b>Esc</b> cancels. Click the box above to change the shortcut."
        )
        how.setObjectName("muted")
        how.setWordWrap(True)
        c.addWidget(how)
        lay.addWidget(card)

        # ---- recognition ----
        card, c = _card("Speech recognition")
        lab = QLabel("Language")
        lab.setObjectName("fieldlabel")
        c.addWidget(lab)
        self.language = QComboBox()
        for code, name in config.LANGUAGES.items():
            self.language.addItem(name, code)
        self.language.setCurrentIndex(list(config.LANGUAGES).index(settings.language))
        self.language.currentIndexChanged.connect(self._on_language)
        c.addWidget(self.language)

        lab = QLabel("Accuracy")
        lab.setObjectName("fieldlabel")
        c.addWidget(lab)
        self.quality = Segmented([(k, v[3]) for k, v in config.MODELS.items()], settings.quality)
        self.quality.chosen.connect(self._on_quality)
        c.addWidget(self.quality)
        hint_row = QHBoxLayout()
        self.quality_hint = QLabel()
        self.quality_hint.setObjectName("muted")
        self.quality_hint.setWordWrap(True)
        hint_row.addWidget(self.quality_hint, 1)
        self.model_btn = QPushButton()
        self.model_btn.setObjectName("primary")
        self.model_btn.setCursor(Qt.PointingHandCursor)
        self.model_btn.clicked.connect(self._download_wanted)
        hint_row.addWidget(self.model_btn, 0, Qt.AlignVCenter)
        c.addLayout(hint_row)

        lab = QLabel("Custom words")
        lab.setObjectName("fieldlabel")
        c.addWidget(lab)
        self.vocab = QPlainTextEdit(settings.vocabulary)
        self.vocab.setPlaceholderText("Names and terms it should spell right, separated by commas — "
                                      "e.g. AIUB, ASP.NET Core, Entity Framework, NestJS")
        self.vocab.setFixedHeight(72)
        self._vocab_timer = QTimer(self, singleShot=True, interval=600, timeout=self._on_vocab)
        self.vocab.textChanged.connect(self._vocab_timer.start)
        c.addWidget(self.vocab)
        lay.addWidget(card)

        # ---- processor ----
        card, c = _card("Processor", "Where the speech model runs. The GPU is much faster; "
                                     "switch back to CPU any time, e.g. while gaming.")
        self.device = Segmented([("cpu", "CPU"), ("gpu", "NVIDIA GPU")], settings.device)
        self.device.chosen.connect(self._on_device)
        c.addWidget(self.device)
        self.gpu_label = QLabel()
        self.gpu_label.setObjectName("muted")
        self.gpu_label.setWordWrap(True)
        c.addWidget(self.gpu_label)
        prow = QHBoxLayout()
        self.proc_status = QLabel()
        self.proc_status.setWordWrap(True)
        prow.addWidget(self.proc_status, 1)
        self.retry_btn = QPushButton("Retry GPU test")
        self.retry_btn.setObjectName("small")
        self.retry_btn.setCursor(Qt.PointingHandCursor)
        self.retry_btn.clicked.connect(self.retry_gpu)
        self.retry_btn.hide()
        prow.addWidget(self.retry_btn, 0, Qt.AlignVCenter)
        c.addLayout(prow)
        self.gpu_row = DownloadRow("gpu", "GPU support files", "cuBLAS 12",
                                   human(config.GPU_RUNTIME["size"]) + " download, "
                                   + human(config.GPU_RUNTIME["installed_size"]) + " on disk")
        self.gpu_row.action.connect(self.download_action)
        self.rows["gpu"] = self.gpu_row
        c.addWidget(self.gpu_row)
        lay.addWidget(card)
        self._apply_gpu_info()

        # ---- downloads & storage ----
        card, c = _card("Downloads", "Speech models are downloaded once and checked before use. "
                                     "Pause or cancel any time; paused downloads continue where they stopped.")
        lab = QLabel("Download folder")
        lab.setObjectName("fieldlabel")
        c.addWidget(lab)
        frow = QHBoxLayout()
        self.folder = QLabel()
        self.folder.setObjectName("mono")
        self.folder.setWordWrap(True)
        self.folder.setTextInteractionFlags(Qt.TextSelectableByMouse)
        frow.addWidget(self.folder, 1)
        change = QPushButton("Change…")
        change.setObjectName("small")
        change.setCursor(Qt.PointingHandCursor)
        change.clicked.connect(self._choose_folder)
        frow.addWidget(change)
        self.open_btn = QPushButton("Open")
        self.open_btn.setObjectName("small")
        self.open_btn.setCursor(Qt.PointingHandCursor)
        self.open_btn.clicked.connect(self._open_folder)
        frow.addWidget(self.open_btn)
        c.addLayout(frow)
        self.free_label = QLabel()
        self.free_label.setObjectName("muted")
        c.addWidget(self.free_label)
        self.move_label = QLabel()
        self.move_label.setObjectName("warn")
        self.move_label.hide()
        c.addWidget(self.move_label)
        self.move_bar = QProgressBar()
        self.move_bar.setObjectName("dl")
        self.move_bar.setTextVisible(False)
        self.move_bar.setRange(0, 1000)
        self.move_bar.hide()
        c.addWidget(self.move_bar)
        for name in ("small.en", "large-v3-turbo", "base.en", "small", "base", "distil-large-v3.5"):
            title_text, approx = model_title(name)
            row = DownloadRow(f"model:{name}", title_text, name, approx)
            row.action.connect(self.download_action)
            self.rows[row.key] = row
            c.addWidget(row)
        lay.addWidget(card)

        # ---- microphone ----
        card, c = _card("Microphone")
        row = QHBoxLayout()
        self.mic = QComboBox()
        self.mic.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        row.addWidget(self.mic, 1)
        self.test_btn = QPushButton("Test")
        self.test_btn.setCursor(Qt.PointingHandCursor)
        self.test_btn.clicked.connect(self._toggle_test)
        row.addWidget(self.test_btn)
        c.addLayout(row)
        self.meter = QProgressBar()
        self.meter.setRange(0, 100)
        self.meter.setTextVisible(False)
        self.meter.setValue(0)
        c.addWidget(self.meter)
        self.mic_hint = QLabel("Press Test and talk: the bar should move. A headset mic is more accurate than a laptop mic.")
        self.mic_hint.setObjectName("muted")
        self.mic_hint.setWordWrap(True)
        c.addWidget(self.mic_hint)
        self._test_rec = None
        self._test_timer = QTimer(self, interval=40, timeout=self._test_tick)
        self._test_stop = QTimer(self, singleShot=True, interval=15000, timeout=self._stop_test)
        self.refresh_mics()
        self.mic.currentIndexChanged.connect(self._on_mic)
        lay.addWidget(card)

        # ---- behaviour ----
        card, c = _card("Behaviour")
        self.sw_fillers = Switch()
        self.sw_space = Switch()
        self.sw_sounds = Switch()
        self.sw_autostart = Switch()
        for sw, name in ((self.sw_fillers, "remove_fillers"), (self.sw_space, "trailing_space"),
                         (self.sw_sounds, "sounds"), (self.sw_autostart, "autostart")):
            sw.setChecked(getattr(settings, name))
            sw.toggled.connect(lambda on, n=name: self._set(n, on))
        c.addLayout(_toggle_row("Remove filler words", "Drops “um”, “uh”, “erm” from what gets typed.", self.sw_fillers))
        c.addLayout(_toggle_row("Add a space after each dictation", "So back-to-back dictations don't run together.", self.sw_space))
        c.addLayout(_toggle_row("Sound cues", "A soft click when listening starts and stops.", self.sw_sounds))
        c.addLayout(_toggle_row("Start with Windows", "Runs quietly in the system tray.", self.sw_autostart))
        lay.addWidget(card)

        # ---- privacy ----
        card, c = _card("Privacy")
        p = QLabel(
            "• Speech is recognised on this PC. Nothing you say is uploaded.<br>"
            "• Audio is kept in memory only and wiped after each dictation. Nothing is saved to disk.<br>"
            "• The shortcut is registered with Windows. LocalVoice can't see any other keys you press.<br>"
            "• Your clipboard is never read or changed (unless you click Copy last dictation).<br>"
            "• The last dictation stays in memory for 5 minutes so you can copy it, then it's forgotten.<br>"
            "• The internet is only used for the downloads you start here, and every file is checked."
        )
        p.setObjectName("muted")
        p.setWordWrap(True)
        p.setTextFormat(Qt.RichText)
        c.addWidget(p)
        lay.addWidget(card)

        foot = QLabel(f"{config.APP_NAME} {config.APP_VERSION} · settings & log: {config.data_dir()}")
        foot.setObjectName("muted")
        foot.setWordWrap(True)
        foot.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(foot)
        lay.addStretch(1)

        self.installed: set[str] = set()
        self.wanted_job = None
        self.set_storage(str(config.storage_root(settings)), None)
        self._update_quality_hint()
        self._update_welcome()

    # ---------- external updates ----------
    def set_status(self, kind: str, text: str):
        colors = {"ready": ("#3DDC97", "#12291F"), "error": ("#FF7A85", "#2E1519"),
                  "paused": ("#8A93A3", "#1C2029")}
        fg, bg = colors.get(kind, ("#FFB547", "#2D2412"))
        short = text if len(text) <= 34 else text[:32] + "…"
        self.status.setText(f"●  {short}")
        self.status.setStyleSheet(f"color:{fg}; background:{bg}; border-radius:11px; padding:4px 10px; font-weight:600;")
        self.status.setToolTip(text)

    def set_hotkey_error(self, message: str):
        self.hotkey_error.setText(message)
        self.hotkey_error.setVisible(bool(message))

    def set_storage(self, path: str, free_bytes):
        self.folder.setText(path)
        if free_bytes is None:
            self.free_label.setText("")
        else:
            drive = (path[:2] if len(path) > 1 and path[1] == ":" else path)
            self.free_label.setText(f"{human(free_bytes)} free on {drive}")

    def set_move_progress(self, text: str | None, done: int = 0, total: int = 0):
        self.move_label.setVisible(bool(text))
        self.move_bar.setVisible(bool(text) and total > 0)
        if text:
            self.move_label.setText(text)
            self.move_bar.setValue(int(done * 1000 / total) if total else 0)

    def update_job(self, job, active_model: str | None):
        row = self.rows.get(job.key)
        if row:
            in_use = job.key == f"model:{active_model}"
            row.update_job(job, in_use)
            if job.key == "model:distil-large-v3.5":
                row.setVisible(job.state != "missing")  # retired model: only shown so it can be deleted
        if job.key.startswith("model:"):
            name = job.key.split(":", 1)[1]
            (self.installed.add if job.state == "done" else self.installed.discard)(name)
            if name == config.model_name(self.s.quality, self.s.language):
                self.wanted_job = job
                self._update_quality_hint()
        if job.key == "gpu":
            self._apply_gpu_info()

    def set_model_note(self, note: str):
        self._model_note = note
        self._update_quality_hint()

    def set_processor_status(self, kind: str, text: str, can_retry: bool = False):
        self.proc_status.setObjectName({"ok": "ok", "error": "error", "warn": "warn"}.get(kind, "muted"))
        self.proc_status.style().unpolish(self.proc_status)
        self.proc_status.style().polish(self.proc_status)
        self.proc_status.setText(text)
        self.retry_btn.setVisible(can_retry)

    def refresh_mics(self):
        self.mic.blockSignals(True)
        self.mic.clear()
        self.mic.addItem("Windows default microphone", "")
        for name in audio.list_input_devices():
            self.mic.addItem(name, name)
        idx = self.mic.findData(self.s.microphone)
        self.mic.setCurrentIndex(max(0, idx))
        self.mic.blockSignals(False)

    # ---------- handlers ----------
    def _set(self, name, value):
        if getattr(self.s, name) == value:
            return
        setattr(self.s, name, value)
        self.changed.emit(self.s, {name})

    def _on_hotkey(self, vk, mods, label):
        self.s.hotkey_vk, self.s.hotkey_mods, self.s.hotkey_label = vk, mods, label
        self._update_welcome()
        self.changed.emit(self.s, {"hotkey"})

    def _on_language(self, _):
        self._set("language", self.language.currentData())
        self._update_quality_hint()

    def _on_quality(self, key):
        self._set("quality", key)
        self._update_quality_hint()

    def _on_device(self, key):
        self._set("device", key)
        self._apply_gpu_info()

    def _on_vocab(self):
        self._set("vocabulary", config.clean_vocabulary(self.vocab.toPlainText()))

    def _on_mic(self, _):
        self._set("microphone", self.mic.currentData() or "")

    def _download_wanted(self):
        name = config.model_name(self.s.quality, self.s.language)
        self.download_action.emit(f"model:{name}", "start")

    def _choose_folder(self):
        start = self.folder.text() or str(config.default_storage())
        path = QFileDialog.getExistingDirectory(self, "Choose where LocalVoice keeps its downloads", start)
        if path:
            self.storage_requested.emit(path)

    def _open_folder(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.folder.text()))

    def _apply_gpu_info(self):
        info = self.gpu_info
        if info:
            self.gpu_label.setText(f"Detected: <b>{info['name']}</b> · {info['vram_gb']} GB · driver supports CUDA {info['cuda']}")
        else:
            self.gpu_label.setText("No NVIDIA GPU detected, so LocalVoice runs on the CPU.")
        self.device.buttons["gpu"].setEnabled(bool(info))
        self.gpu_row.setVisible(bool(info))

    def _update_quality_hint(self):
        name = config.model_name(self.s.quality, self.s.language)
        _, _, size, label = config.MODELS[self.s.quality]
        notes = {
            "fast": "Quickest; fine for short notes on slower PCs.",
            "balanced": "Best default for most PCs.",
            "accurate": "Noticeably more accurate. Best on the GPU.",
        }[self.s.quality]
        extra = ""
        if self.s.language == "bn" and self.s.quality != "accurate":
            extra = "<br><span style='color:#FFB547'>For Bangla, choose Accurate. Smaller models handle it poorly.</span>"
        job = self.wanted_job if (self.wanted_job and self.wanted_job.key == f"model:{name}") else None
        state = job.state if job else ("done" if name in self.installed else "missing")
        if state == "done":
            status = "<span style='color:#3DDC97'>✓ downloaded</span>"
            self.model_btn.hide()
        elif state in ("running", "queued", "verifying"):
            pct = int(job.done * 100 / job.total) if job and job.total else 0
            status = f"<span style='color:#FFB547'>downloading… {pct}%</span>"
            self.model_btn.hide()
        else:
            status = "<span style='color:#FFB547'>not downloaded</span>"
            self.model_btn.setText("Resume download" if state == "paused" else f"Download ({size})")
            self.model_btn.show()
        note = getattr(self, "_model_note", "")
        if note and state != "done":
            extra += f"<br><span style='color:#8A93A3'>{note}.</span>"
        self.quality_hint.setText(f"Model <b>{name}</b> · {status} · {notes}{extra}")

    def _update_welcome(self):
        self.welcome.setText(
            f"<b>Welcome!</b> Click into any text box, hold <b>{self.s.hotkey_label}</b>, speak, then let go.<br>"
            "The speech model downloads once in the background (see Downloads below). "
            "LocalVoice lives in the system tray. Closing this window keeps it running."
        )

    # ---------- mic test ----------
    def _toggle_test(self):
        if self._test_rec:
            self._stop_test()
            return
        self._test_rec = audio.Recorder()
        try:
            self._test_rec.start(self.s.microphone)
        except audio.MicrophoneError as exc:
            self._test_rec = None
            self.mic_hint.setText(f"{exc}. Check Windows Settings › Privacy › Microphone.")
            return
        self.test_btn.setText("Stop")
        self._test_timer.start()
        self._test_stop.start()

    def _test_tick(self):
        if self._test_rec:
            self.meter.setValue(int(self._test_rec.level * 100))

    def _stop_test(self):
        self._test_timer.stop()
        self._test_stop.stop()
        if self._test_rec:
            self._test_rec.cancel()
            self._test_rec = None
        self.meter.setValue(0)
        self.test_btn.setText("Test")

    def hideEvent(self, e):
        self._stop_test()
        self.hotkey.stop()
        super().hideEvent(e)

    def closeEvent(self, e):
        # Closing the window only hides it; the app keeps running in the tray.
        e.ignore()
        self.hide()
