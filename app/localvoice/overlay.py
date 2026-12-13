"""The floating status pill shown at the bottom of the screen while dictating.

It never takes keyboard focus and ignores the mouse, so your text always goes
to the app you were typing in.
"""
from __future__ import annotations

import math
import sys
import time
from collections import deque

from PySide6.QtCore import QEasingCurve, QPointF, QPropertyAnimation, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from . import theme

W, H = 340, 58


class Overlay(QWidget):
    def __init__(self, level_source=None):
        super().__init__(None)
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.NoFocus)
        self.setFixedSize(W, H)

        self._level_source = level_source or (lambda: 0.0)
        self._mode = "idle"  # listening | busy | success | info | error
        self._title = ""
        self._hint = ""
        self._started = 0.0
        self._levels = deque([0.0] * 24, maxlen=24)

        self._tick = QTimer(self, interval=33, timeout=self._on_tick)
        self._hide_timer = QTimer(self, singleShot=True, timeout=self.fade_out)
        self._anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.finished.connect(self._after_anim)

        self._title_font = QFont("Segoe UI Variable Text", 10)
        self._title_font.setWeight(QFont.DemiBold)
        self._hint_font = QFont("Segoe UI Variable Text", 8)
        self._time_font = QFont("Cascadia Mono", 9)
        self.set_theme("dark")

    def set_theme(self, name: str):
        p = theme.palette(name)
        self.c = {
            "bg": QColor(*theme.rgba(p["pill_bg"])), "border": QColor(*theme.rgba(p["pill_border"])),
            "text": QColor(p["pill_text"]), "muted": QColor(p["pill_muted"]), "glyph": QColor(p["pill_glyph"]),
            "red": QColor(p["pill_red"]), "green": QColor(p["pill_green"]),
            "amber": QColor(p["pill_amber"]), "blue": QColor(p["pill_blue"]),
        }
        self.update()

    # ---------- public API ----------
    def listening(self, hint: str, title: str = "Listening", restart: bool = True):
        if restart:
            self._levels.extend([0.0] * 24)
            self._started = time.monotonic()
        self._set("listening", title, hint)

    def busy(self, title: str, hint: str = ""):
        self._set("busy", title, hint)

    def flash(self, mode: str, title: str, hint: str = "", ms: int = 1600):
        self._set(mode, title, hint)
        self._hide_timer.start(ms)

    def hold(self, mode: str, title: str, hint: str = ""):
        """Like flash, but stays until replaced."""
        self._set(mode, title, hint)

    def set_hint(self, hint: str):
        self._hint = hint
        self.update()

    # ---------- internals ----------
    def _set(self, mode, title, hint):
        self._hide_timer.stop()
        self._mode, self._title, self._hint = mode, title, hint
        if not self._tick.isActive():
            self._tick.start()
        if not self.isVisible() or self._anim.endValue() == 0.0:
            self._place()
            if not self.isVisible():
                self.setWindowOpacity(0.0)
                self.show()
                _no_activate(self)
            self._anim.stop()
            self._anim.setStartValue(self.windowOpacity())
            self._anim.setEndValue(1.0)
            self._anim.start()
        self.update()

    def fade_out(self):
        self._anim.stop()
        self._anim.setStartValue(self.windowOpacity())
        self._anim.setEndValue(0.0)
        self._anim.start()

    def hide_now(self):
        self._hide_timer.stop()
        self._anim.stop()
        self._tick.stop()
        self.hide()

    def _after_anim(self):
        if self._anim.endValue() == 0.0:
            self._tick.stop()
            self.hide()
            self._mode = "idle"

    def _place(self):
        screen = QGuiApplication.screenAt(self.cursor().pos()) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        self.move(area.center().x() - W // 2, area.bottom() - H - 48)

    def _on_tick(self):
        if self._mode == "listening":
            self._levels.append(float(self._level_source()))
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(1, 1, W - 2, H - 2)
        path = QPainterPath()
        path.addRoundedRect(rect, H / 2 - 1, H / 2 - 1)
        p.fillPath(path, self.c["bg"])
        p.setPen(QPen(self.c["border"], 1))
        p.drawPath(path)

        t = time.monotonic()
        cx, cy = 30, H / 2
        if self._mode == "listening":
            pulse = 0.5 + 0.5 * math.sin(t * 5)
            halo = QColor(self.c["red"])
            halo.setAlpha(int(50 + 60 * pulse))
            p.setPen(Qt.NoPen)
            p.setBrush(halo)
            p.drawEllipse(QRectF(cx - 11, cy - 11, 22, 22))
            p.setBrush(self.c["red"])
            p.drawEllipse(QRectF(cx - 6, cy - 6, 12, 12))
        elif self._mode == "busy":
            p.setPen(QPen(self.c["blue"], 2.6, Qt.SolidLine, Qt.RoundCap))
            p.setBrush(Qt.NoBrush)
            start = int(-(t * 360 * 1.4) % 360 * 16)
            p.drawArc(QRectF(cx - 9, cy - 9, 18, 18), start, 100 * 16)
            faint = QColor(self.c["blue"])
            faint.setAlpha(50)
            p.setPen(QPen(faint, 2.6))
            p.drawEllipse(QRectF(cx - 9, cy - 9, 18, 18))
        else:
            color = {"success": self.c["green"], "error": self.c["red"]}.get(self._mode, self.c["amber"])
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawEllipse(QRectF(cx - 10, cy - 10, 20, 20))
            p.setPen(QPen(self.c["glyph"], 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            if self._mode == "success":
                p.drawPolyline([QPointF(cx - 5, cy), QPointF(cx - 1.5, cy + 3.5), QPointF(cx + 5, cy - 4)])
            else:
                p.drawLine(QPointF(cx, cy - 5), QPointF(cx, cy + 1))
                p.drawPoint(QPointF(cx, cy + 5))

        # text
        right_reserved = 118 if self._mode == "listening" else 18
        text_w = W - 54 - right_reserved
        p.setPen(self.c["text"])
        p.setFont(self._title_font)
        title_rect = QRectF(52, 10 if self._hint else 0, text_w, 20 if self._hint else H)
        p.drawText(title_rect, Qt.AlignVCenter | Qt.AlignLeft,
                   p.fontMetrics().elidedText(self._title, Qt.ElideRight, int(text_w)))
        if self._hint:
            p.setPen(self.c["muted"])
            p.setFont(self._hint_font)
            p.drawText(QRectF(52, 30, text_w, 16), Qt.AlignVCenter | Qt.AlignLeft,
                       p.fontMetrics().elidedText(self._hint, Qt.ElideRight, int(text_w)))

        if self._mode == "listening":
            # live waveform
            bars = list(self._levels)[-12:]
            x0, bw, gap = W - 120, 3, 3
            p.setPen(Qt.NoPen)
            for i, lv in enumerate(bars):
                h = 4 + min(1.0, lv) * 26
                c = QColor(self.c["text"])
                c.setAlpha(110 + int(145 * min(1.0, lv * 1.4)))
                p.setBrush(c)
                p.drawRoundedRect(QRectF(x0 + i * (bw + gap), cy - h / 2, bw, h), 1.5, 1.5)
            secs = int(t - self._started)
            p.setPen(self.c["muted"])
            p.setFont(self._time_font)
            p.drawText(QRectF(W - 34 - 8, 0, 34, H), Qt.AlignVCenter | Qt.AlignRight,
                       f"{secs // 60}:{secs % 60:02d}")
        p.end()


def _no_activate(widget: QWidget):
    """Belt and braces: mark the native window as never-activate on Windows."""
    if sys.platform != "win32":
        return
    import ctypes

    GWL_EXSTYLE, WS_EX_NOACTIVATE, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW = -20, 0x08000000, 0x20, 0x80
    hwnd = int(widget.winId())
    user32 = ctypes.windll.user32
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW)
