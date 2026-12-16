#!/usr/bin/env python3
#
# FrostByte - Open-source fan & thermal control for Acer Nitro/Predator laptops
# Copyright (C) 2026 FrostByte contributors
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.
#
"""FrostByte GUI - dashboard for the FrostByte daemon.

Options:
    --demo   run against a simulated laptop (no daemon, no hardware access)
    --show   if FrostByte is already running, show it instead of toggling it

Rules this file keeps:
  * the daemon is never called from the GUI thread (a slow reply can't freeze it)
  * updating a control from daemon status never sends a command back
  * nothing polls while the window is hidden
"""

import math
import os
import re
import shlex
import sys
import time
from collections import deque

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PyQt6.QtCore import (
    QObject, QPointF, QRectF, QRunnable, QSettings, QSize, Qt, QThreadPool,
    QProcess, QTimer, pyqtSignal,
)
from PyQt6.QtGui import (
    QAction, QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath,
    QPen,
)
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import (
    QAbstractButton, QApplication, QButtonGroup, QColorDialog, QFileDialog,
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMenu,
    QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSlider, QStackedWidget,
    QSystemTrayIcon, QVBoxLayout, QWidget,
)

try:
    import frostbyte_common as fb
    import frostbyte_gpu as fb_gpu
except ModuleNotFoundError:      # running from a source checkout
    sys.path.insert(0, os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "common"))
    import frostbyte_common as fb
    import frostbyte_gpu as fb_gpu

DEG = "\N{DEGREE SIGN}"
DASH = "\N{EN DASH}"
INSTANCE = f"frostbyte-gui-{os.getuid()}"
ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "frostbyte.svg")
HISTORY_SECONDS = 300

# Curves the daemon ships with, used by "Restore defaults".
DEFAULT_CURVES = {
    "cpu": [[40, 20], [55, 30], [65, 45], [75, 65], [85, 85], [93, 100]],
    "gpu": [[40, 20], [55, 35], [65, 55], [75, 75], [85, 100]],
}

# Thermal profiles from coolest/quietest to fastest/hottest.
PROFILES = (
    ("low-power", "Low power"), ("quiet", "Quiet"), ("balanced", "Balanced"),
    ("balanced-performance", "Balanced performance"),
    ("performance", "Performance (Turbo)"),
)

# --- Themes ------------------------------------------------------------------
# Each theme is two data colours (CPU, GPU). Surfaces are derived from the
# first so every theme has the same contrast.
THEMES = {
    "nitro": ("Nitro Red", "#ff6b6f", "#ffc46b"),
    "ember": ("Ember", "#ffb454", "#ff8066"),
    "solar": ("Solar Yellow", "#f5d547", "#ff9f5a"),
    "volt": ("Volt Green", "#6bd98a", "#74c7f5"),
    "glacier": ("Glacier", "#7fd0f5", "#b5e48c"),
    "abyss": ("Abyss Indigo", "#97a3fb", "#5fc9ee"),
    "ultraviolet": ("Ultraviolet", "#b79dfb", "#f58fc4"),
}
DEFAULT_THEME = "glacier"
WARM, HOT = "#ffb454", "#ff6259"
T = {}      # active palette


def load_theme(key):
    _label, accent, accent2 = THEMES[key]
    hue = QColor(accent).hslHueF()

    def tone(sat, light):
        return QColor.fromHslF(hue, sat, light).name()

    T.update(key=key, cpu=accent, gpu=accent2,
             side=tone(.20, .065), bg=tone(.18, .09), card=tone(.17, .125),
             raised=tone(.16, .18), line=tone(.15, .22), faint=tone(.12, .42),
             muted=tone(.14, .68), text=tone(.25, .94), ink=tone(.30, .08))


def stylesheet():
    return f"""
QWidget {{ color: {T['text']}; font-size: 14px; }}
QMainWindow, QWidget#page, QScrollArea, QWidget#scrolled {{ background: {T['bg']}; border: 0; }}
QWidget#side {{ background: {T['side']}; }}
QDialog {{ background: {T['card']}; }}
QFrame#card {{ background: {T['card']}; border-radius: 14px; }}
QFrame#rule {{ background: {T['line']}; max-height: 1px; border: 0; }}
QLabel {{ background: transparent; }}
QLabel#brand {{ font-size: 18px; font-weight: 600; }}
QLabel#h1 {{ font-size: 24px; font-weight: 600; }}
QLabel#h2 {{ font-size: 15px; font-weight: 600; }}
QLabel#muted {{ color: {T['muted']}; font-size: 13px; }}
QLabel#stat {{ font-size: 30px; font-weight: 300; }}
QLabel#banner {{ background: {HOT}; color: #1d0605; font-weight: 600; padding: 10px 24px; }}
QLabel#toast {{ background: {T['raised']}; padding: 10px 24px; }}
QPushButton {{ background: {T['raised']}; border: 1px solid transparent;
    border-radius: 9px; padding: 8px 16px; min-height: 20px; }}
QPushButton:hover {{ background: {T['line']}; }}
QPushButton:focus {{ border-color: {T['cpu']}; }}
QPushButton:disabled {{ color: {T['faint']}; background: {T['card']}; border-color: {T['line']}; }}
QPushButton#primary {{ background: {T['cpu']}; color: {T['ink']}; font-weight: 600; }}
QPushButton#primary:hover {{ background: {QColor(T['cpu']).lighter(112).name()}; }}
QPushButton#primary:focus {{ border-color: {T['text']}; }}
QPushButton#primary:disabled {{ background: {T['raised']}; color: {T['faint']}; }}
QPushButton#nav {{ background: transparent; text-align: left; color: {T['muted']};
    padding: 9px 14px; font-size: 15px; }}
QPushButton#nav:hover {{ color: {T['text']}; background: {T['bg']}; }}
QPushButton#nav:focus {{ border-color: {T['faint']}; }}
QPushButton#nav:checked {{ color: {T['text']}; background: {T['raised']}; font-weight: 600; }}
QFrame#tray {{ background: {T['bg']}; border-radius: 11px; }}
QPushButton#seg {{ background: transparent; color: {T['muted']}; padding: 7px 14px; }}
QPushButton#seg:hover {{ color: {T['text']}; }}
QPushButton#seg:focus {{ border-color: {T['faint']}; }}
QPushButton#seg:checked {{ background: {T['cpu']}; color: {T['ink']}; font-weight: 600; }}
QPushButton#seg:checked:focus {{ border-color: {T['text']}; }}
QPushButton#seg:checked:disabled {{ background: {T['raised']}; color: {T['faint']}; }}
QPushButton#seg[alt="true"]:checked {{ background: {T['gpu']}; }}
QPushButton#step {{ padding: 0; font-size: 17px; }}
QSlider {{ min-height: 26px; background: transparent; }}
QSlider::groove:horizontal {{ height: 6px; background: {T['line']}; border-radius: 3px; }}
QSlider::sub-page:horizontal {{ background: {T['cpu']}; border-radius: 3px; }}
QSlider#gpu::sub-page:horizontal {{ background: {T['gpu']}; }}
QSlider::handle:horizontal {{ width: 18px; height: 18px; margin: -6px 0; border-radius: 9px;
    background: {T['text']}; }}
QSlider::handle:horizontal:focus {{ background: {T['cpu']}; }}
QSlider::sub-page:horizontal:disabled, QSlider#gpu::sub-page:horizontal:disabled {{ background: {T['faint']}; }}
QLineEdit {{ background: {T['bg']}; border: 1px solid {T['line']}; border-radius: 9px;
    padding: 8px 12px; min-height: 20px; selection-background-color: {T['cpu']};
    selection-color: {T['ink']}; }}
QLineEdit:focus {{ border-color: {T['cpu']}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {T['line']}; border-radius: 3px; min-height: 40px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QMenu {{ background: {T['card']}; border: 1px solid {T['line']}; padding: 6px; }}
QMenu::item {{ padding: 7px 22px; border-radius: 6px; }}
QMenu::item:selected {{ background: {T['raised']}; }}
QToolTip {{ background: {T['raised']}; color: {T['text']}; border: 0; padding: 6px; }}
"""


# --- Small helpers -------------------------------------------------------------

def ui_font(px, weight=QFont.Weight.Normal):
    f = QFont(QApplication.font())
    f.setPixelSize(int(px))
    f.setWeight(weight)
    return f


def alpha(color, a):
    c = QColor(color)
    c.setAlpha(a)
    return c


def label(text="", name=None, wrap=False):
    w = QLabel(text)
    if name:
        w.setObjectName(name)
    w.setWordWrap(wrap)
    return w


def card(margins=(22, 18, 22, 18), spacing=12):
    f = QFrame()
    f.setObjectName("card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    return f, lay


def rule():
    f = QFrame()
    f.setObjectName("rule")
    f.setFixedHeight(1)
    return f


def installed_version():
    """Version of the files on disk, which an update may have replaced."""
    try:
        with open(fb.__file__, encoding="utf-8") as fh:
            return re.search(r'^FROSTBYTE_VERSION = "(.+)"', fh.read(),
                             re.M).group(1)
    except (OSError, AttributeError):
        return None


def temp_color(value, limit, normal):
    if value is None:
        return T["faint"]
    if limit and value >= limit:
        return HOT
    if limit and value >= limit - 10:
        return WARM
    return normal


def curve_at(points, temp):
    """Same interpolation as the daemon's evaluate_curve()."""
    if temp is None or len(points) < 2:
        return None
    if temp <= points[0][0]:
        return points[0][1]
    for (t0, p0), (t1, p1) in zip(points, points[1:]):
        if temp <= t1:
            return round(p0 + (temp - t0) / max(1, t1 - t0) * (p1 - p0))
    return points[-1][1]


# --- Backends --------------------------------------------------------------------

class DemoBackend:
    """Simulated laptop for --demo, screenshots and UI tests."""

    def __init__(self):
        self.t0 = time.time()
        self.cpu, self.gpu = 64.0, 55.0
        self.s = {
            "daemon_version": fb.FROSTBYTE_VERSION, "driver_present": True,
            "driver_name": "demo", "driver_version": "demo",
            "fan_setting": [0, 0], "mode": "auto", "safety_override": False,
            "profile": "balanced", "profile_choices": [k for k, _ in PROFILES],
            "ac_online": True, "battery_limiter": True, "backlight_timeout": True,
            "battery_calibration": False, "usb_charging": 20,
            "lcd_override": True, "boot_animation_sound": False,
            "keyboard": True, "profile_manager": None,
            "update": {"state": "idle"},
            "config": {
                "manual_cpu": 55, "manual_gpu": 45,
                "cpu_curve": [list(p) for p in DEFAULT_CURVES["cpu"]],
                "gpu_curve": [list(p) for p in DEFAULT_CURVES["gpu"]],
                "profile_ac": "balanced", "profile_battery": "quiet",
                "follow_power_source": True, "cpu_crit": 95, "gpu_crit": 88,
                "lighting": None, "update_mode": "manual"},
        }

    def temps(self, t):
        return (68 + 11 * math.sin(t / 37) + 4 * math.sin(t / 7.3),
                59 + 7 * math.sin(t / 51 + 1) + 1.5 * math.sin(t / 11))

    def request(self, req):
        s, c, cmd = self.s, self.s["config"], req["cmd"]
        if cmd == "get_status":
            self.cpu, self.gpu = self.temps(time.time() - self.t0)
            duty = {"auto": (0, 0), "max": (100, 100),
                    "manual": (c["manual_cpu"], c["manual_gpu"]),
                    "curve": (curve_at(c["cpu_curve"], self.cpu),
                              curve_at(c["gpu_curve"], self.gpu))}[s["mode"]]
            real = [d or t - 20 for d, t in zip(duty, (self.cpu, self.gpu))]
            s.update(cpu_temp=round(self.cpu), gpu_temp=round(self.gpu),
                     fan_setting=list(duty), cpu_rpm=int(1200 + real[0] * 48),
                     gpu_rpm=int(1250 + real[1] * 50))
            return {"ok": True, "status": dict(s, config=dict(c))}
        if cmd == "set_mode":
            s["mode"] = req["mode"]
        elif cmd == "set_fans":
            s["mode"] = "manual"
            c.update(manual_cpu=req["cpu"], manual_gpu=req["gpu"])
        elif cmd == "set_profile":
            s["profile"] = req["profile"]
        elif cmd == "set_curve":
            c[req["which"] + "_curve"] = req["points"]
        elif cmd == "set_crit":
            c.update(cpu_crit=req["cpu"], gpu_crit=req["gpu"])
        elif cmd == "set_device":
            s[req["name"]] = req["value"]
        elif cmd == "set_update_mode":
            c["update_mode"] = req["mode"]
        elif cmd == "check_update":
            s["update"] = {"state": "current"}
        elif cmd == "set_keyboard":
            c["lighting"] = {k: v for k, v in req.items() if k != "cmd"}
        elif cmd == "set_follow_power":
            c["follow_power_source"] = req["enabled"]
        return {"ok": True}

    @staticmethod
    def gpu_info():
        return ({"name": "NVIDIA GeForce RTX 3050 Ti Laptop GPU",
                 "temperature.gpu": "59", "clocks.sm": "1485",
                 "clocks.mem": "6000", "power.draw": "41.20",
                 "power.limit": "70.00", "utilization.gpu": "63",
                 "memory.used": "2310", "memory.total": "4096"},
                [{"pid": "48211", "name": "/usr/bin/blender", "mem": "1904"},
                 {"pid": "50377", "name": "/usr/bin/llama-server", "mem": "398"}])


class DaemonBackend:
    @staticmethod
    def request(req):
        # The daemon may spend up to 3 s in nvidia-smi before it answers.
        return fb.request(req, timeout=5.0)

    @staticmethod
    def gpu_info():
        status = fb_gpu.gpu_status()
        return status, (fb_gpu.gpu_processes() if status else [])


class _Job(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        self.fn()


class Link(QObject):
    """Talks to the backend from worker threads; results arrive as signals."""
    status = pyqtSignal(dict)
    lost = pyqtSignal(str)
    failed = pyqtSignal(str)
    gpu = pyqtSignal(object, list)
    _polled = pyqtSignal()
    _gpu_polled = pyqtSignal()

    def __init__(self, backend):
        super().__init__()
        self.backend = backend
        self.commands = QThreadPool(self)
        self.commands.setMaxThreadCount(1)     # keeps commands in order
        self.gpu_pool = QThreadPool(self)
        self.gpu_pool.setMaxThreadCount(1)
        self._busy = self._gpu_busy = False
        self._polled.connect(lambda: setattr(self, "_busy", False))
        self._gpu_polled.connect(lambda: setattr(self, "_gpu_busy", False))

    def poll(self):
        if self._busy:
            return
        self._busy = True

        def job():
            try:
                self.status.emit(self.backend.request({"cmd": "get_status"})["status"])
            except fb.DaemonError as exc:
                self.lost.emit(str(exc))
            finally:
                self._polled.emit()
        self.commands.start(_Job(job))

    def send(self, **req):
        def job():
            try:
                self.backend.request(req)
            except fb.DaemonError as exc:
                self.failed.emit(str(exc))
        self.commands.start(_Job(job))
        QTimer.singleShot(60, self.poll)

    def poll_gpu(self):
        if self._gpu_busy:
            return
        self._gpu_busy = True

        def job():
            try:
                self.gpu.emit(*self.backend.gpu_info())
            finally:
                self._gpu_polled.emit()
        self.gpu_pool.start(_Job(job))

    def close(self):
        self.commands.waitForDone(1500)
        self.gpu_pool.waitForDone(1500)


# --- Controls ---------------------------------------------------------------------

class Segmented(QFrame):
    """One-of-n choice. `picked` fires for user clicks only."""
    picked = pyqtSignal(str)

    def __init__(self, items, alt=()):
        super().__init__()
        self.setObjectName("tray")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.buttons = {}
        for key, text in items:
            b = QPushButton(text)
            b.setObjectName("seg")
            b.setProperty("alt", key in alt)
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c, k=key: self.picked.emit(k))
            self.group.addButton(b)
            self.buttons[key] = b
            lay.addWidget(b, 1)

    def set_value(self, key):
        if key in self.buttons:
            self.buttons[key].setChecked(True)


class Switch(QAbstractButton):
    """On/off switch. Connect to `clicked`, which only fires for the user."""

    def __init__(self, name):
        super().__init__()
        self.setCheckable(True)
        self.setAccessibleName(name)
        self.setFixedSize(48, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        on = self.isChecked()
        p.setOpacity(1 if self.isEnabled() else .4)
        p.setPen(QPen(QColor(T["text"]), 1.5) if self.hasFocus()
                 else Qt.PenStyle.NoPen)
        p.setBrush(QColor(T["cpu"] if on else T["line"]))
        p.drawRoundedRect(QRectF(1, 2, 46, 24), 12, 12)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(T["ink"] if on else T["muted"]))
        p.drawEllipse(QPointF(35 if on else 13, 14), 8, 8)


class Stepper(QWidget):
    """- value + with a debounce, so holding the button sends one command."""
    changed = pyqtSignal()

    def __init__(self, name, lo, hi):
        super().__init__()
        self.lo, self.hi, self.value = lo, hi, lo
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.read = label()
        self.read.setFixedWidth(54)
        self.read.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.timer = QTimer(self, singleShot=True, interval=500)
        self.timer.timeout.connect(self.changed)
        for text, step, word in (("\N{MINUS SIGN}", -1, "Lower"),
                                 ("+", 1, "Raise")):
            b = QPushButton(text)
            b.setObjectName("step")
            b.setFixedSize(34, 34)
            b.setAutoRepeat(True)
            b.setAccessibleName(f"{word} {name}")
            b.clicked.connect(lambda _c, d=step: self._bump(d))
            if step > 0:
                lay.addWidget(self.read)
            lay.addWidget(b)

    def _show(self):
        self.read.setText(f"{self.value} {DEG}C")

    def _bump(self, d):
        self.value = max(self.lo, min(self.hi, self.value + d))
        self._show()
        self.timer.start()

    def sync(self, value):
        if not self.timer.isActive():
            self.value = value
            self._show()


class ProfileTrack(QWidget):
    """Thermal profiles as stops on one quiet-to-fast scale."""
    picked = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.items, self.value, self.hover = [], None, -1
        self.setMinimumHeight(82)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Thermal profile")

    def sync(self, choices, value):
        names = dict(PROFILES)
        items = [p for p in PROFILES if p[0] in choices]
        items += [(c, c.replace("-", " ").capitalize())
                  for c in choices if c not in names]
        self.items, self.value = items, value
        self.setAccessibleDescription(names.get(value, value or "unknown"))
        self.update()

    def _x(self, i):
        return (i + .5) * self.width() / max(1, len(self.items))

    def _index(self, x):
        return max(0, min(len(self.items) - 1,
                          int(x / (self.width() / max(1, len(self.items))))))

    def _pick(self, i):
        if self.items and 0 <= i < len(self.items):
            self.value = self.items[i][0]
            self.update()
            self.picked.emit(self.value)

    def mousePressEvent(self, e):
        self._pick(self._index(e.position().x()))

    def mouseMoveEvent(self, e):
        self.hover = self._index(e.position().x())
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update()

    def leaveEvent(self, _e):
        self.hover = -1
        self.update()

    def keyPressEvent(self, e):
        step = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1}.get(e.key())
        keys = [k for k, _ in self.items]
        if step and self.value in keys:
            self._pick(keys.index(self.value) + step)
        else:
            super().keyPressEvent(e)

    def paintEvent(self, _e):
        if not self.items:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        y, n = 16, len(self.items)
        p.setPen(QPen(QColor(T["line"]), 4, cap=Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(self._x(0), y), QPointF(self._x(n - 1), y))
        for i, (key, text) in enumerate(self.items):
            on = key == self.value
            p.setPen(QPen(QColor(T["text"]), 2) if on and self.hasFocus()
                     else Qt.PenStyle.NoPen)
            p.setBrush(QColor(T["cpu"] if on else
                              T["muted"] if i == self.hover else T["faint"]))
            p.drawEllipse(QPointF(self._x(i), y), *((10, 10) if on else (6, 6)))
            p.setPen(QColor(T["text"] if on else T["muted"]))
            p.setFont(ui_font(12, QFont.Weight.DemiBold if on
                              else QFont.Weight.Normal))
            w = self.width() / n
            p.drawText(QRectF(i * w, 36, w, 44),
                       int(Qt.AlignmentFlag.AlignHCenter
                           | Qt.TextFlag.TextWordWrap), text)


class FanSlider(QWidget):
    """Labelled fan-speed slider; reacts to drag, click, wheel and keyboard."""
    edited = pyqtSignal()

    def __init__(self, text, name):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        head = label(text)
        head.setFixedWidth(34)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setObjectName(name)
        self.slider.setRange(0, 100)
        self.slider.setPageStep(5)
        self.slider.setAccessibleName(f"{text} fan speed")
        self.read = label()
        self.read.setFixedWidth(70)
        self.read.setAlignment(Qt.AlignmentFlag.AlignRight
                               | Qt.AlignmentFlag.AlignVCenter)
        self.slider.valueChanged.connect(self._changed)
        lay.addWidget(head)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.read)
        self._show(0)

    def _show(self, v):
        self.read.setText(f"{v}%" if v >= fb.MIN_FAN_PCT else "Firmware")

    def _changed(self, v):
        self._show(v)
        self.edited.emit()

    def sync(self, v):
        self.slider.blockSignals(True)
        self.slider.setValue(v)
        self.slider.blockSignals(False)
        self._show(v)


# --- Pictures ----------------------------------------------------------------------

class Reading(QWidget):
    """One processor: large temperature on the left, fan dial on the right."""
    max_rpm = 8000      # shared by both dials; grows if a fan is faster

    def __init__(self, title, color_key):
        super().__init__()
        self.title, self.color_key = title, color_key
        self.temp = self.rpm = self.duty = self.limit = None
        self.mode = None
        self.asleep = False
        self.setMinimumSize(300, 168)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed)

    def set_state(self, temp=None, rpm=None, duty=None, limit=None, mode=None):
        self.temp, self.rpm, self.duty = temp, rpm, duty
        self.limit, self.mode = limit, mode
        Reading.max_rpm = max(Reading.max_rpm, rpm or 0)
        self.setAccessibleName(
            f"{self.title}: {temp} degrees, fan {rpm} rpm")
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        h, own = self.height(), T[self.color_key]
        left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        mid = Qt.AlignmentFlag.AlignCenter
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(T["card"]))
        p.drawRoundedRect(QRectF(self.rect()), 14, 14)

        p.setBrush(QColor(own))
        p.drawEllipse(QPointF(27, 30), 5, 5)
        p.setPen(QColor(T["text"]))
        p.setFont(ui_font(15, QFont.Weight.DemiBold))
        p.drawText(QRectF(40, 18, 160, 24), left, self.title)

        p.setPen(QColor(temp_color(self.temp, self.limit, T["text"])))
        p.setFont(ui_font(72, QFont.Weight.Light))
        p.drawText(QRectF(18, 46, 190, 80), left,
                   DASH if self.temp is None else f"{self.temp:.0f}{DEG}")
        p.setPen(QColor(T["muted"]))
        p.setFont(ui_font(13))
        if self.temp is None:
            note = "Powered down" if self.asleep else "No reading"
        elif self.limit and self.temp >= self.limit:
            note = f"At the {self.limit}{DEG} safety limit"
        elif self.limit:
            note = f"{self.limit - self.temp:.0f}{DEG} below safety limit"
        else:
            note = ""
        p.drawText(QRectF(22, 128, 200, 22), left, note)

        # fan dial
        r = min(62, (self.width() - 200) / 2)
        c = QPointF(self.width() - r - 26, h / 2 + 5)
        box = QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r)
        pen = QPen(QColor(T["line"]), 8, cap=Qt.PenCapStyle.RoundCap)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen)
        p.drawArc(box, 225 * 16, -270 * 16)
        if self.rpm:
            pen.setColor(QColor(own))
            p.setPen(pen)
            p.drawArc(box, 225 * 16,
                      int(-270 * 16 * min(1, self.rpm / self.max_rpm)))
        p.setPen(QColor(T["text"] if self.rpm is not None else T["faint"]))
        p.setFont(ui_font(24, QFont.Weight.Medium))
        p.drawText(QRectF(c.x() - r, c.y() - 22, 2 * r, 28), mid,
                   DASH if self.rpm is None else f"{self.rpm:,}")
        p.setPen(QColor(T["muted"]))
        p.setFont(ui_font(12))
        p.drawText(QRectF(c.x() - r, c.y() + 5, 2 * r, 18), mid, "rpm")
        if self.rpm is not None:
            p.drawText(QRectF(c.x() - r, c.y() + r - 18, 2 * r, 20), mid,
                       f"{self.duty}%" if self.duty else "Firmware")


class History(QWidget):
    """Both temperatures over the last five minutes, with the safety limits."""
    LO, HI = 30, 105

    def __init__(self):
        super().__init__()
        self.data = deque()          # (time, cpu, gpu)
        self.limits = (None, None)
        self.mouse_x = None
        self.setMinimumHeight(170)
        self.setMouseTracking(True)
        self.setAccessibleName("Temperature history, last five minutes")

    def push(self, cpu, gpu, when=None):
        now = when or time.monotonic()
        self.data.append((now, cpu, gpu))
        while self.data and now - self.data[0][0] > HISTORY_SECONDS + 5:
            self.data.popleft()
        self.update()

    def mouseMoveEvent(self, e):
        self.mouse_x = e.position().x()
        self.update()

    def leaveEvent(self, _e):
        self.mouse_x = None
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        L, R, top, bot = 36, self.width() - 62, 8, self.height() - 24
        now = self.data[-1][0] if self.data else 0

        def X(t):
            return R - (now - t) / HISTORY_SECONDS * (R - L)

        def Y(v):
            v = max(self.LO, min(self.HI, v))
            return bot - (v - self.LO) / (self.HI - self.LO) * (bot - top)

        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        p.setFont(ui_font(12))
        for v in (40, 60, 80, 100):
            p.setPen(QPen(QColor(T["line"]), 1))
            p.drawLine(QPointF(L, Y(v)), QPointF(R, Y(v)))
            p.setPen(QColor(T["muted"]))
            p.drawText(QRectF(0, Y(v) - 9, L - 8, 18), right, f"{v}{DEG}")
        p.drawText(QRectF(L, bot + 5, 100, 18), left, "5 min ago")
        p.drawText(QRectF(R - 100, bot + 5, 100, 18), right, "Now")
        marks = [Y(v) for v in self.limits if v]
        if marks:
            p.drawText(QRectF(R + 12, sum(marks) / len(marks) - 10, 50, 20),
                       left, "Limits")

        p.save()
        p.setClipRect(QRectF(L, 0, R - L + 6, self.height()))
        ends = []
        for idx, key in ((2, "gpu"), (1, "cpu")):
            color, limit = T[key], self.limits[idx - 1]
            if limit:
                p.setPen(QPen(alpha(color, 120), 1, Qt.PenStyle.DashLine))
                p.drawLine(QPointF(L, Y(limit)), QPointF(R, Y(limit)))
            runs, prev = [], None
            for row in self.data:
                if row[idx] is None:
                    prev = None
                    continue
                if prev is None or row[0] - prev > 6:    # gap: window hidden
                    runs.append([])
                runs[-1].append(QPointF(X(row[0]), Y(row[idx])))
                prev = row[0]
            for pts in runs:
                path = QPainterPath(pts[0])
                for q in pts[1:]:
                    path.lineTo(q)
                area = QPainterPath(path)
                area.lineTo(pts[-1].x(), bot)
                area.lineTo(pts[0].x(), bot)
                grad = QLinearGradient(0, top, 0, bot)
                grad.setColorAt(0, alpha(color, 46))
                grad.setColorAt(1, alpha(color, 0))
                p.fillPath(area, grad)
                p.setPen(QPen(QColor(color), 2.2,
                              join=Qt.PenJoinStyle.RoundJoin))
                p.drawPath(path)
            if self.data and self.data[-1][idx] is not None:
                y = Y(self.data[-1][idx])
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(color))
                p.drawEllipse(QPointF(R, y), 4, 4)
                p.setBrush(Qt.BrushStyle.NoBrush)
                ends.append([y, key])
        p.restore()

        ends.sort()
        if len(ends) == 2 and ends[1][0] - ends[0][0] < 16:
            m = (ends[0][0] + ends[1][0]) / 2
            ends[0][0], ends[1][0] = m - 8, m + 8
        p.setFont(ui_font(13, QFont.Weight.DemiBold))
        for y, key in ends:
            p.setPen(QColor(T[key]))
            p.drawText(QRectF(R + 12, y - 10, 50, 20), left, key.upper())

        if self.mouse_x is not None and self.data and L <= self.mouse_x <= R:
            t, cpu, gpu = min(self.data, key=lambda d: abs(X(d[0]) - self.mouse_x))
            x = X(t)
            if abs(x - self.mouse_x) < 12:
                p.setPen(QPen(QColor(T["faint"]), 1))
                p.drawLine(QPointF(x, top), QPointF(x, bot))
                ago = int(now - t)
                show = " / ".join(DASH if v is None else f"{v:.0f}{DEG}"
                                  for v in (cpu, gpu))
                text = f"{show}   " + (f"{ago // 60}:{ago % 60:02d} ago"
                                       if ago else "now")
                w = p.fontMetrics().horizontalAdvance(text) + 20
                bx = min(max(L, x - w / 2), R - w)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(T["raised"]))
                p.drawRoundedRect(QRectF(bx, bot - 34, w, 26), 7, 7)
                p.setPen(QColor(T["text"]))
                p.drawText(QRectF(bx, bot - 34, w, 26),
                           Qt.AlignmentFlag.AlignCenter, text)


class CurveCanvas(QWidget):
    """Direct-manipulation fan curve editor."""
    edited = pyqtSignal()
    TMIN, TMAX, MAX_POINTS = 30, 105, 10

    def __init__(self):
        super().__init__()
        self.curves = {k: [list(p) for p in v] for k, v in DEFAULT_CURVES.items()}
        self.which, self.sel, self.drag = "cpu", 0, False
        self.temps = {"cpu": None, "gpu": None}
        self.limits = {"cpu": None, "gpu": None}
        self.setMinimumHeight(330)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setAccessibleName("Fan curve editor")

    @property
    def pts(self):
        return self.curves[self.which]

    def _area(self):
        return QRectF(50, 16, self.width() - 74, self.height() - 62)

    def _pos(self, t, pct):
        a = self._area()
        return QPointF(
            a.left() + (t - self.TMIN) / (self.TMAX - self.TMIN) * a.width(),
            a.bottom() - pct / 100 * a.height())

    def _value(self, pos):
        a = self._area()
        return (self.TMIN + (pos.x() - a.left()) / a.width()
                * (self.TMAX - self.TMIN),
                (a.bottom() - pos.y()) / a.height() * 100)

    def _hit(self, pos):
        best = min(range(len(self.pts)), key=lambda i: (
            self._pos(*self.pts[i]) - pos).manhattanLength())
        d = (self._pos(*self.pts[best]) - pos).manhattanLength()
        return best if d < 24 else None

    def select_curve(self, which):
        self.which, self.sel = which, 0
        self.update()

    def move_point(self, i, t, pct):
        """Move a point, keeping temps ascending and speed never falling."""
        pts = self.pts
        lo_t = pts[i - 1][0] + 1 if i else self.TMIN
        hi_t = pts[i + 1][0] - 1 if i < len(pts) - 1 else self.TMAX
        lo_p = pts[i - 1][1] if i else 0
        hi_p = pts[i + 1][1] if i < len(pts) - 1 else 100
        new = [int(max(lo_t, min(hi_t, round(t)))),
               int(max(lo_p, min(hi_p, round(pct))))]
        if new != pts[i]:
            pts[i] = new
            self.edited.emit()
            self.update()

    def add_point(self, t):
        t = int(round(t))
        if len(self.pts) >= self.MAX_POINTS or not self.TMIN <= t <= self.TMAX \
                or any(q[0] == t for q in self.pts):
            return
        self.pts.append([t, curve_at(self.pts, t)])
        self.pts.sort()
        self.sel = next(i for i, q in enumerate(self.pts) if q[0] == t)
        self.edited.emit()
        self.update()

    def add_in_widest_gap(self):
        gaps = [(b[0] - a[0], a[0]) for a, b in zip(self.pts, self.pts[1:])]
        width, start = max(gaps)
        self.add_point(start + width / 2)

    def remove_point(self, i):
        if len(self.pts) > 2 and i is not None:
            del self.pts[i]
            self.sel = min(self.sel, len(self.pts) - 1)
            self.edited.emit()
            self.update()

    def mousePressEvent(self, e):
        hit = self._hit(e.position())
        if hit is None:
            return
        self.sel = hit
        if e.button() == Qt.MouseButton.RightButton:
            self.remove_point(hit)
        else:
            self.drag = True
        self.update()

    def mouseMoveEvent(self, e):
        if self.drag:
            self.move_point(self.sel, *self._value(e.position()))
        else:
            self.setCursor(Qt.CursorShape.CrossCursor
                           if self._hit(e.position()) is None
                           else Qt.CursorShape.SizeAllCursor)

    def mouseReleaseEvent(self, _e):
        self.drag = False

    def mouseDoubleClickEvent(self, e):
        if self._hit(e.position()) is None:
            self.add_point(self._value(e.position())[0])

    def keyPressEvent(self, e):
        t, pct = self.pts[self.sel]
        k, K = e.key(), Qt.Key
        big = 5 if e.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
        if k == K.Key_Left:
            self.move_point(self.sel, t - big, pct)
        elif k == K.Key_Right:
            self.move_point(self.sel, t + big, pct)
        elif k == K.Key_Up:
            self.move_point(self.sel, t, pct + big)
        elif k == K.Key_Down:
            self.move_point(self.sel, t, pct - big)
        elif k in (K.Key_PageUp, K.Key_PageDown):
            self.sel = (self.sel + (1 if k == K.Key_PageDown else -1)) \
                % len(self.pts)
            self.update()
        elif k in (K.Key_Delete, K.Key_Backspace):
            self.remove_point(self.sel)
        else:
            super().keyPressEvent(e)

    def _line(self, pts):
        a = self._area()
        path = QPainterPath(QPointF(a.left(), self._pos(0, pts[0][1]).y()))
        for q in pts:
            path.lineTo(self._pos(*q))
        path.lineTo(a.right(), self._pos(0, pts[-1][1]).y())
        return path

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        a, color = self._area(), QColor(T[self.which])
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        mid = Qt.AlignmentFlag.AlignCenter
        limit = self.limits[self.which]

        if limit:      # everything right of this is the daemon's to decide
            x = self._pos(limit, 0).x()
            p.fillRect(QRectF(x, a.top(), a.right() - x, a.height()),
                       alpha(HOT, 26))
        p.setFont(ui_font(12))
        for v in range(0, 101, 25):
            y = self._pos(0, v).y()
            p.setPen(QPen(QColor(T["line"]), 1))
            p.drawLine(QPointF(a.left(), y), QPointF(a.right(), y))
            p.setPen(QColor(T["muted"]))
            p.drawText(QRectF(0, y - 9, 42, 18), right, f"{v}%")
        for t in range(40, 101, 10):
            x = self._pos(t, 0).x()
            p.drawText(QRectF(x - 20, a.bottom() + 8, 40, 18), mid, f"{t}{DEG}")
        p.drawText(QRectF(a.left(), a.bottom() + 26, a.width(), 18), mid,
                   "Temperature")

        other = "gpu" if self.which == "cpu" else "cpu"
        p.setPen(QPen(alpha(T[other], 80), 2))
        p.drawPath(self._line(self.curves[other]))

        path = self._line(self.pts)
        area = QPainterPath(path)
        area.lineTo(a.bottomRight())
        area.lineTo(a.bottomLeft())
        grad = QLinearGradient(0, a.top(), 0, a.bottom())
        grad.setColorAt(0, alpha(color, 70))
        grad.setColorAt(1, alpha(color, 6))
        p.fillPath(area, grad)
        p.setPen(QPen(color, 3, join=Qt.PenJoinStyle.RoundJoin))
        p.drawPath(path)

        now = self.temps[self.which]
        if now is not None:
            pct = curve_at(self.pts, now)
            at = self._pos(max(self.TMIN, min(self.TMAX, now)), pct)
            p.setPen(QPen(QColor(T["text"]), 1.5, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(at.x(), a.bottom()), at)
            text = f"Now {now:.0f}{DEG}, {pct}%" if pct >= fb.MIN_FAN_PCT else \
                f"Now {now:.0f}{DEG}, firmware"
            p.setFont(ui_font(13, QFont.Weight.DemiBold))
            w = p.fontMetrics().horizontalAdvance(text) + 20
            bx = min(at.x() + 12, a.right() - w)
            by = min(at.y() + 16, a.bottom() - 32)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(T["text"]))
            p.drawRoundedRect(QRectF(bx, by, w, 26), 7, 7)
            p.setPen(QColor(T["ink"]))
            p.drawText(QRectF(bx, by, w, 26), mid, text)

        for i, q in enumerate(self.pts):
            c = self._pos(*q)
            on = i == self.sel
            if on and self.hasFocus():
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(alpha(color, 70))
                p.drawEllipse(c, 15, 15)
            p.setPen(QPen(color, 3))
            p.setBrush(color if on else QColor(T["card"]))
            p.drawEllipse(c, 7, 7)
        if self.hasFocus() or self.drag:
            q = self.pts[self.sel]
            c = self._pos(*q)
            p.setPen(QColor(T["text"]))
            p.setFont(ui_font(13, QFont.Weight.DemiBold))
            above = c.y() - 32 > a.top()
            p.drawText(QRectF(c.x() - 92, c.y() - 34 if above else c.y() - 10,
                              80 if not above else 100, 20), right,
                       f"{q[0]}{DEG}, {q[1]}%")


# --- Pages ---------------------------------------------------------------------------

class Page(QWidget):
    def __init__(self, title, link):
        super().__init__()
        self.setObjectName("page")
        self.link = link
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(26, 22, 26, 24)
        self.lay.setSpacing(16)
        self.head = QHBoxLayout()
        self.head.addWidget(label(title, "h1"))
        self.head.addStretch(1)
        self.lay.addLayout(self.head)


class Overview(Page):
    HINTS = {
        "auto": "The laptop's firmware controls both fans.",
        "curve": "FrostByte sets each fan from its temperature, using the "
                 "curves on the Fan curves page.",
        "max": "Both fans at full speed until you choose another mode.",
    }

    def __init__(self, link):
        super().__init__("Overview", link)
        self.power = label("", "muted")
        self.head.addWidget(self.power)

        row = QHBoxLayout()
        row.setSpacing(16)
        self.cpu = Reading("Processor", "cpu")
        self.gpu = Reading("Graphics", "gpu")
        row.addWidget(self.cpu)
        row.addWidget(self.gpu)
        self.lay.addLayout(row)

        box, lay = card((20, 16, 14, 12), 8)
        lay.addWidget(label("Temperature", "h2"))
        self.history = History()
        lay.addWidget(self.history, 1)
        self.lay.addWidget(box, 1)

        low = QHBoxLayout()
        low.setSpacing(16)
        box, lay = card()
        lay.addWidget(label("Fans", "h2"))
        self.mode = Segmented((("auto", "Auto"), ("curve", "Curve"),
                               ("manual", "Manual"), ("max", "Max")))
        self.mode.picked.connect(self._pick_mode)
        lay.addWidget(self.mode)
        self.detail = QStackedWidget()
        self.detail.setFixedHeight(64)
        self.hint = label("", "muted", wrap=True)
        self.hint.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.detail.addWidget(self.hint)
        sliders = QWidget()
        sl = QVBoxLayout(sliders)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(4)
        self.cpu_fan = FanSlider("CPU", "cpu")
        self.gpu_fan = FanSlider("GPU", "gpu")
        for s in (self.cpu_fan, self.gpu_fan):
            s.edited.connect(self._slid)
            sl.addWidget(s)
        self.detail.addWidget(sliders)
        lay.addWidget(self.detail)
        low.addWidget(box, 4)

        box, lay = card()
        lay.addWidget(label("Thermal profile", "h2"))
        self.profile = ProfileTrack()
        self.profile.picked.connect(
            lambda k: self.link.send(cmd="set_profile", profile=k))
        lay.addStretch(1)
        lay.addWidget(self.profile)
        lay.addStretch(1)
        low.addWidget(box, 5)
        self.lay.addLayout(low)

        self._hold = 0.0
        self._send_fans = QTimer(self, singleShot=True, interval=250)
        self._send_fans.timeout.connect(self._push_fans)
        self._show_mode("auto")

    def _show_mode(self, mode):
        self.mode.set_value(mode)
        self.detail.setCurrentIndex(1 if mode == "manual" else 0)
        self.hint.setText(self.HINTS.get(mode, ""))

    def _pick_mode(self, mode):
        self._send_fans.stop()
        self._show_mode(mode)
        self._hold = time.monotonic() + .8
        self.link.send(cmd="set_mode", mode=mode)

    def _slid(self):
        self._hold = time.monotonic() + 1.5
        self._send_fans.start()

    def _push_fans(self):
        # Always send both sliders, so moving one can't undo the other.
        self.link.send(cmd="set_fans", cpu=self.cpu_fan.slider.value(),
                       gpu=self.gpu_fan.slider.value())

    def sync(self, s):
        c, (cd, gd) = s["config"], s["fan_setting"]
        self.cpu.set_state(s["cpu_temp"], s["cpu_rpm"], cd, c["cpu_crit"])
        self.gpu.set_state(s["gpu_temp"], s["gpu_rpm"], gd, c["gpu_crit"])
        self.gpu.asleep = s.get("gpu_asleep", False)
        self.history.limits = (c["cpu_crit"], c["gpu_crit"])
        self.history.push(s["cpu_temp"], s["gpu_temp"])
        self.profile.sync(s["profile_choices"], s["profile"])
        ac = s["ac_online"]
        self.power.setText("Plugged in" if ac else
                           "On battery" if ac is False else "")
        # While the safety override holds the fans, don't offer sliders that
        # would cancel it.
        for f in (self.cpu_fan, self.gpu_fan):
            f.slider.setEnabled(not s["safety_override"])
        if time.monotonic() > self._hold:
            self._show_mode(s["mode"])
            self.cpu_fan.sync(c["manual_cpu"])
            self.gpu_fan.sync(c["manual_gpu"])

    def lost(self):
        self.cpu.set_state()
        self.gpu.set_state()


class Curves(Page):
    def __init__(self, link):
        super().__init__("Fan curves", link)
        self.saved, self.mode = None, None
        self.which = Segmented((("cpu", "CPU fan"), ("gpu", "GPU fan")),
                               alt=("gpu",))
        self.which.set_value("cpu")
        self.head.addWidget(self.which)

        box, lay = card((14, 18, 14, 14))
        self.canvas = CurveCanvas()
        self.canvas.edited.connect(self._refresh)
        self.which.picked.connect(self.canvas.select_curve)
        lay.addWidget(self.canvas, 1)
        self.lay.addWidget(box, 1)

        self.lay.addWidget(label(
            "Drag a point to move it. Double-click to add one, right-click to "
            "remove it. With the keyboard, use the arrow keys, Page Up and "
            f"Page Down to change point, and Delete. Below {fb.MIN_FAN_PCT}% the "
            "firmware controls that fan. In the shaded area the safety limit forces "
            "both fans to full speed.", "muted", wrap=True))

        row = QHBoxLayout()
        row.setSpacing(10)
        add = QPushButton("Add point")
        add.clicked.connect(self.canvas.add_in_widest_gap)
        reset = QPushButton("Restore defaults")
        reset.clicked.connect(self._defaults)
        self.revert = QPushButton("Discard changes")
        self.revert.clicked.connect(self._revert)
        self.use = QPushButton("Use curve mode")
        self.use.clicked.connect(
            lambda: self.link.send(cmd="set_mode", mode="curve"))
        self.save = QPushButton("Save curves")
        self.save.setObjectName("primary")
        self.save.clicked.connect(self._save)
        for w in (add, reset):
            row.addWidget(w)
        row.addStretch(1)
        for w in (self.revert, self.use, self.save):
            row.addWidget(w)
        self.lay.addLayout(row)
        self._refresh()

    def dirty(self):
        return self.saved is not None and self.canvas.curves != self.saved

    def _refresh(self):
        d = self.dirty()
        self.save.setEnabled(d)
        self.revert.setVisible(d)
        self.use.setVisible(not d and self.mode not in (None, "curve"))

    def _defaults(self):
        self.canvas.curves[self.canvas.which] = [
            list(p) for p in DEFAULT_CURVES[self.canvas.which]]
        self.canvas.sel = 0
        self.canvas.update()
        self._refresh()

    def _load(self, curves):
        self.saved = {k: [list(p) for p in v] for k, v in curves.items()}
        self.canvas.curves = {k: [list(p) for p in v]
                              for k, v in curves.items()}
        self.canvas.sel = min(self.canvas.sel, len(self.canvas.pts) - 1)
        self.canvas.update()

    def _revert(self):
        self._load(self.saved)
        self._refresh()

    def _save(self):
        new = self.canvas.curves
        for which in ("cpu", "gpu"):
            if new[which] != self.saved[which]:
                self.link.send(cmd="set_curve", which=which,
                               points=[list(p) for p in new[which]])
        self.saved = {k: [list(p) for p in v] for k, v in new.items()}
        self._refresh()

    def sync(self, s):
        c = s["config"]
        remote = {"cpu": [list(p) for p in c["cpu_curve"]],
                  "gpu": [list(p) for p in c["gpu_curve"]]}
        self.mode = s["mode"]
        # Follow changes made elsewhere (frostctl), never over unsaved edits.
        if not self.canvas.drag and not self.dirty() and remote != self.saved:
            self._load(remote)
        self.canvas.temps = {"cpu": s["cpu_temp"], "gpu": s["gpu_temp"]}
        self.canvas.limits = {"cpu": c["cpu_crit"], "gpu": c["gpu_crit"]}
        self.canvas.update()
        self._refresh()

    def lost(self):
        self.canvas.temps = {"cpu": None, "gpu": None}
        self.canvas.update()


class Bar(QWidget):
    def __init__(self):
        super().__init__()
        self.frac = 0.0
        self.setFixedHeight(10)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(T["line"]))
        p.drawRoundedRect(QRectF(self.rect()), 5, 5)
        if self.frac > 0:
            p.setBrush(QColor(T["gpu"]))
            p.drawRoundedRect(QRectF(0, 0, max(10, self.width() * self.frac),
                                     10), 5, 5)


class Graphics(Page):
    STATS = (("temperature.gpu", "Temperature", f"{DEG}C"),
             ("utilization.gpu", "Load", "%"),
             ("power.draw", "Power", " W"),
             ("clocks.sm", "Core clock", " MHz"))

    def __init__(self, link):
        super().__init__("Graphics card", link)
        self.name = label("", "muted")
        self.head.addWidget(self.name)

        box, lay = card(spacing=18)
        grid = QGridLayout()
        grid.setHorizontalSpacing(24)
        self.vals = {}
        for i, (key, text, _u) in enumerate(self.STATS):
            v = label(DASH, "stat")
            grid.addWidget(v, 0, i)
            grid.addWidget(label(text, "muted"), 1, i)
            grid.setColumnStretch(i, 1)
            self.vals[key] = v
        lay.addLayout(grid)
        lay.addWidget(rule())
        row = QHBoxLayout()
        row.addWidget(label("Video memory", "h2"))
        row.addStretch(1)
        self.vram = label(DASH, "muted")
        row.addWidget(self.vram)
        lay.addLayout(row)
        self.bar = Bar()
        lay.addWidget(self.bar)
        self.lay.addWidget(box)

        box, lay = card()
        lay.addWidget(label("Compute apps using it now", "h2"))
        self.procs = label("", wrap=True)
        self.procs.setTextFormat(Qt.TextFormat.PlainText)
        lay.addWidget(self.procs)
        self.lay.addWidget(box)

        box, lay = card()
        lay.addWidget(label("Run an app on this card", "h2"))
        row = QHBoxLayout()
        row.setSpacing(10)
        self.cmd = QLineEdit()
        self.cmd.setPlaceholderText("Command or path, for example: blender")
        self.cmd.setAccessibleName("Command to run")
        self.cmd.returnPressed.connect(self._launch)
        browse = QPushButton("Browse")
        browse.clicked.connect(self._browse)
        self.run = QPushButton("Launch")
        self.run.setObjectName("primary")
        self.run.clicked.connect(self._launch)
        row.addWidget(self.cmd, 1)
        row.addWidget(browse)
        row.addWidget(self.run)
        lay.addLayout(row)
        self.note = label("Other apps keep using the built-in graphics.",
                          "muted", wrap=True)
        lay.addWidget(self.note)
        self.lay.addWidget(box)
        self.lay.addStretch(1)
        link.gpu.connect(self.show_gpu)

    def show_gpu(self, st, procs):
        self.run.setEnabled(st is not None)
        if st is None:
            self.name.setText("No NVIDIA card found")
            for v in self.vals.values():
                v.setText(DASH)
            self.vram.setText(DASH)
            self.bar.frac = 0
            self.bar.update()
            self.procs.setText("nvidia-smi isn't installed or didn't answer.")
            return
        self.name.setText(st["name"].replace("NVIDIA ", ""))
        for key, _t, unit in self.STATS:
            try:
                self.vals[key].setText(f"{float(st[key]):.0f}{unit}")
            except ValueError:
                self.vals[key].setText(DASH)
        try:
            used, total = float(st["memory.used"]), float(st["memory.total"])
            self.vram.setText(f"{used / 1024:.1f} of {total / 1024:.1f} GB")
            self.bar.frac = used / total
        except (ValueError, ZeroDivisionError):
            self.vram.setText(DASH)
            self.bar.frac = 0
        self.bar.update()
        self.procs.setText("\n".join(
            f"{os.path.basename(p['name'])}   {p['mem']} MB   "
            f"process {p['pid']}" for p in procs) or "None")

    def _browse(self):
        path, _f = QFileDialog.getOpenFileName(
            self, "Choose an app or game", "/usr/bin", "All files (*)")
        if path:
            self.cmd.setText(shlex.quote(path))

    def _launch(self):
        try:
            argv = shlex.split(self.cmd.text())
            if not argv:
                return
            fb_gpu.launch_on_gpu(argv)
            self.note.setText(f"Started {os.path.basename(argv[0])}.")
        except ValueError:
            self.note.setText("That command has an unclosed quote.")
        except OSError as exc:
            self.note.setText(f"Couldn't start it: {exc.strerror or exc}.")

    def sync(self, _s):
        pass

    def lost(self):
        pass


class Zone(QAbstractButton):
    """A quarter of the keyboard, drawn in its color."""

    def __init__(self, name):
        super().__init__()
        self.color, self.level = "ffffff", 1.0
        self.setAccessibleName(name)
        self.setMinimumHeight(150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(T["text"]), 1.5) if self.hasFocus()
                 else Qt.PenStyle.NoPen)
        p.setBrush(QColor(T["bg"]))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 10, 10)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(T["raised"]))
        w, h = (self.width() - 20) / 4, (self.height() - 20) / 4
        glow = alpha("#" + self.color, int(255 * self.level))
        for row in range(4):
            for col in range(4):
                key = QRectF(10 + col * w + 3, 10 + row * h + 3, w - 6, h - 6)
                p.setBrush(QColor(T["raised"]))
                p.drawRoundedRect(key, 5, 5)
                p.setBrush(glow if self.isEnabled() else
                           alpha(T["faint"], 120))
                p.drawRoundedRect(QRectF(key.center().x() - w * .18,
                                         key.center().y() - 2, w * .36, 4),
                                  2, 2)


class Keyboard(Page):
    def __init__(self, link):
        super().__init__("Keyboard", link)
        self.light = fb.check_lighting("static")
        self.saved, self.dirty = None, False

        box, lay = card(spacing=16)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.zones = []
        for i, name in enumerate(("Left", "Middle left", "Middle right",
                                  "Right")):
            z = Zone(f"{name} zone color")
            z.clicked.connect(lambda _c, n=i: self._choose(n))
            self.zones.append(z)
            row.addWidget(z)
        lay.addLayout(row)
        self.note = label("", "muted", wrap=True)
        lay.addWidget(self.note)
        self.lay.addWidget(box)

        box, lay = card(spacing=14)
        lay.addWidget(label("Effect", "h2"))
        self.effect = Segmented([(k, k.capitalize())
                                 for k in fb.KEYBOARD_EFFECTS])
        self.effect.picked.connect(lambda k: self._set(effect=k))
        lay.addWidget(self.effect)
        self.sliders, self.rows = {}, {}
        for key, text, top in (("brightness", "Brightness", 100),
                               ("speed", "Speed", 9)):
            s = QSlider(Qt.Orientation.Horizontal)
            s.setRange(0, top)
            s.setAccessibleName(text)
            s.valueChanged.connect(lambda v, k=key: self._set(**{k: v}))
            self.sliders[key] = s
            self._row(lay, key, text, s)
        self.direction = Segmented((("left", "To the left"),
                                    ("right", "To the right")))
        self.direction.picked.connect(lambda k: self._set(direction=k))
        self._row(lay, "direction", "Direction", self.direction)
        self.lay.addWidget(box)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.state = label("", "muted")
        row.addWidget(self.state)
        row.addStretch(1)
        self.apply = QPushButton("Apply")
        self.apply.setObjectName("primary")
        self.apply.clicked.connect(self._apply)
        row.addWidget(self.apply)
        self.lay.addLayout(row)
        self.lay.addStretch(1)
        self._show()

    def _row(self, lay, key, text, control):
        w = QWidget()
        row = QHBoxLayout(w)
        row.setContentsMargins(0, 0, 0, 0)
        head = label(text)
        head.setFixedWidth(100)
        row.addWidget(head)
        row.addWidget(control, 1)
        self.rows[key] = w
        lay.addWidget(w)

    def _set(self, **changes):
        self.light = dict(self.light, **changes)
        self.dirty = True
        self._show()

    def _choose(self, i):
        old = self.light["colors"]
        new = QColorDialog.getColor(QColor("#" + old[i]), self,
                                    "Keyboard color")
        if new.isValid():
            colors = [new.name()[1:]] * 4
            if self.light["effect"] == "static":
                colors = old[:i] + colors[:1] + old[i + 1:]
            self._set(colors=colors)

    def _show(self):
        light, uses = self.light, fb.KEYBOARD_EFFECTS[self.light["effect"]]
        self.effect.set_value(light["effect"])
        self.direction.set_value(light["direction"])
        for key, s in self.sliders.items():
            s.blockSignals(True)
            s.setValue(light[key])
            s.blockSignals(False)
        for key in ("speed", "direction"):
            self.rows[key].setEnabled(key in uses)
        static, colored = "zones" in uses, "color" in uses
        for z, c in zip(self.zones, light["colors"]):
            z.color = c if static else light["colors"][0]
            z.level = light["brightness"] / 100
            z.setEnabled(static or colored)
            z.update()
        self.note.setText(
            ("Click a zone to choose its color. " if static else
            "This effect uses one color. Click the keyboard to choose it. "
            if colored else "This effect uses its own colors. ")
            + "Some laptops only have a red backlight, which can't change "
            "color.")
        self.apply.setEnabled(self.dirty or self.saved is None)
        self.state.setText("" if self.saved or self.dirty else
                           "FrostByte hasn't changed this keyboard's lighting.")

    def _apply(self):
        self.link.send(cmd="set_keyboard", **self.light)
        self.saved, self.dirty = self.light, False
        self._show()

    def sync(self, s):
        remote = s["config"].get("lighting")
        if not self.dirty and remote != self.saved:
            self.saved = remote
            if remote:
                self.light = remote
            self._show()

    def lost(self):
        pass


class Settings(Page):
    themed = pyqtSignal(str)

    def __init__(self, link):
        super().__init__("Settings", link)
        self.lay.setContentsMargins(0, 22, 0, 0)
        self.head.setContentsMargins(26, 0, 26, 0)
        area = self.area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName("scrolled")
        self.body = QVBoxLayout(inner)
        self.body.setContentsMargins(26, 0, 26, 24)
        self.body.setSpacing(16)
        area.setWidget(inner)
        self.lay.addWidget(area, 1)

        def row(text, note, name):
            w = Switch(text)
            w.clicked.connect(lambda on: link.send(
                cmd="set_device", name=name, value=int(on)))
            self.switches[name] = w
            return text, note, w

        self.switches = {}
        self.follow = Switch("Switch thermal profile with the charger")
        self.follow.clicked.connect(
            lambda on: link.send(cmd="set_follow_power", enabled=on))
        self.follow_note = label("", "muted", wrap=True)
        self.usb = Segmented((("0", "Off"), ("10", "10%"), ("20", "20%"),
                              ("30", "30%")))
        self.usb.picked.connect(lambda k: link.send(
            cmd="set_device", name="usb_charging", value=int(k)))
        self.calibrating = False
        self.calibrate_note = label("", "muted", wrap=True)
        self.calibrate = QPushButton("Start")
        self.calibrate.clicked.connect(self._calibrate)
        self._section("Power", [
            row("Stop charging at 80%", "Slows battery wear on a laptop that "
                "stays plugged in.", "battery_limiter"),
            ("Switch thermal profile with the charger", self.follow_note,
             self.follow),
            ("Charge USB devices while the laptop is off",
             "Stops when the battery drops to this level.", self.usb),
            ("Calibrate the battery", self.calibrate_note, self.calibrate)])
        self._section("Laptop", [
            row("Turn off the keyboard light when idle",
                "After 30 seconds without typing.", "backlight_timeout"),
            row("Faster screen response", "LCD overdrive: less blur in motion, "
                "sometimes with faint halos.", "lcd_override"),
            row("Boot animation and sound", "Acer's logo and sound when the "
                "laptop starts.", "boot_animation_sound")])

        self.cpu_crit = Stepper("processor safety limit", 85, 105)
        self.gpu_crit = Stepper("graphics safety limit", 75, 100)
        for s in (self.cpu_crit, self.gpu_crit):
            s.changed.connect(lambda: link.send(
                cmd="set_crit", cpu=self.cpu_crit.value,
                gpu=self.gpu_crit.value))
        self._section("Safety limits", [
            ("Processor", "Both fans go to full speed after about 6 seconds "
             "at this temperature.", self.cpu_crit),
            ("Graphics", "The same, for the graphics card.", self.gpu_crit)])

        self.updates = Segmented((("auto", "Automatic"), ("manual", "Manual"),
                                  ("off", "Off")))
        self.updates.picked.connect(
            lambda k: link.send(cmd="set_update_mode", mode=k))
        self.mode_note = label("", "muted", wrap=True)
        self.update_note = label("", "muted", wrap=True)
        self.update_note.setTextFormat(Qt.TextFormat.MarkdownText)
        self.update_note.setOpenExternalLinks(True)
        self.update_button = QPushButton("Check now")
        self.update_button.clicked.connect(self._update)
        self.update_action = "check_update"
        self._section("Updates", [
            ("New versions", self.mode_note, self.updates),
            (f"FrostByte {fb.FROSTBYTE_VERSION}", self.update_note,
             self.update_button)])

        swatches = QWidget()
        sl = QHBoxLayout(swatches)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(8)
        self.swatches = {}
        for key, (name, _a, _b) in THEMES.items():
            b = Swatch(key, name)
            b.clicked.connect(lambda _c, k=key: self.themed.emit(k))
            self.swatches[key] = b
            sl.addWidget(b)
        self.theme_note = label("", "muted")
        self._section("Appearance", [("Colors", self.theme_note, swatches)])

        self.about = label("", "muted", wrap=True)
        self.body.addWidget(self.about)
        self.body.addStretch(1)

    def _section(self, title, rows):
        box, lay = card(spacing=14)
        lay.addWidget(label(title, "h2"))
        for i, (name, note, control) in enumerate(rows):
            if i:
                lay.addWidget(rule())
            row = QHBoxLayout()
            row.setSpacing(20)
            words = QVBoxLayout()
            words.setSpacing(2)
            words.addWidget(label(name))
            words.addWidget(note if isinstance(note, QLabel)
                            else label(note, "muted", wrap=True))
            row.addLayout(words, 1)
            row.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
            lay.addLayout(row)
        self.body.addWidget(box)

    MODE_NOTES = {
        "auto": "Checks GitHub every six hours and installs new versions by "
                "itself.",
        "manual": "Connects to GitHub only when you press Check now.",
        "off": "Never checks for new versions.",
    }

    def _update(self):
        self.update_button.setEnabled(False)
        self.link.send(cmd=self.update_action)

    def _sync_update(self, mode, u):
        state, version = u.get("state"), u.get("version")
        self.updates.set_value(mode)
        self.mode_note.setText(self.MODE_NOTES.get(mode, ""))
        # An update that failed to install can be tried again.
        ready = state in ("available", "error") and version and \
            u.get("installable")
        self.update_action = "install_update" if ready else "check_update"
        self.update_button.setText(f"Install {version}" if ready
                                   else "Check now")
        self.update_button.setEnabled(mode != "off"
                                      and state not in fb.UPDATE_BUSY)
        text = {"checking": "Looking for a new version.",
                "downloading": f"Downloading {version}: "
                               f"{u.get('progress', 0) * 100:.0f}%",
                "installing": f"Installing {version}. The fans go to firmware "
                              "control for a moment.",
                "current": "This is the latest version.",
                "updated": f"Updated to {version}.",
                "error": f"That didn't work: {u.get('error')}."}.get(state, "")
        if state == "available":
            notes = re.sub(r"^#+ (.*)$", r"**\1**", u.get("notes", ""),
                           flags=re.M)
            text = f"Version {version} is available. " + (
                "" if ready else "This copy wasn't installed from a package, "
                f"so get it from the [Releases page]({fb.RELEASES_URL}). "
                ) + "\n\n" + notes
        if text != self.update_note.text():
            self.update_note.setText(text)

    def _calibrate(self):
        if not self.calibrating and QMessageBox.question(
                self, "Calibrate the battery",
                "This charges the battery to 100%, drains it to 0% and charges "
                "it again. It takes hours.\n\nKeep the charger plugged in the "
                "whole time. Start now?") != QMessageBox.StandardButton.Yes:
            return
        self.link.send(cmd="set_device", name="battery_calibration",
                       value=int(not self.calibrating))

    def show_theme(self, key):
        self.theme_note.setText(THEMES[key][0])
        for k, b in self.swatches.items():
            b.setChecked(k == key)

    def sync(self, s):
        c, names = s["config"], dict(PROFILES)
        controls = {**self.switches, "usb_charging": self.usb,
                    "battery_calibration": self.calibrate}
        for name, w in controls.items():
            known = s.get(name) is not None
            w.setEnabled(known)
            w.setToolTip("" if known else "Not supported on this laptop")
        for name, w in self.switches.items():
            w.setChecked(bool(s.get(name)))
        self.usb.set_value(str(s.get("usb_charging")))
        self._sync_update(c.get("update_mode", "manual"), s.get("update", {}))
        self.calibrating = bool(s.get("battery_calibration"))
        self.calibrate.setText("Stop" if self.calibrating else "Start")
        self.calibrate_note.setText(
            "Running. Keep the charger plugged in until it finishes."
            if self.calibrating else
            "Corrects a wrong battery percentage. Takes hours.")
        self.follow.setChecked(bool(c["follow_power_source"]))
        ac, bat = (names.get(c[k], c[k])
                   for k in ("profile_ac", "profile_battery"))
        self.follow_note.setText(
            f"Plugged in: {ac}. On battery: {bat}. Choosing a profile on the "
            "Overview page sets it for the current power source." +
            (" So does your desktop's power menu."
             if s.get("profile_manager") else ""))
        self.cpu_crit.sync(c["cpu_crit"])
        self.gpu_crit.sync(c["gpu_crit"])
        self.about.setText(f"FrostByte {fb.FROSTBYTE_VERSION}, service "
                           f"{s['daemon_version']}, driver "
                           f"{s['driver_version'] or 'not loaded'}. "
                           "Made by Vanguard Arts SRL, vanguardarts.vip"
                           )

    def lost(self):
        pass


class Swatch(QAbstractButton):
    def __init__(self, key, name):
        super().__init__()
        self.key = key
        self.setCheckable(True)
        self.setToolTip(name)
        self.setAccessibleName(name)
        self.setFixedSize(34, 34)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        _n, a, b = THEMES[self.key]
        if self.isChecked() or self.hasFocus():
            p.setPen(QPen(QColor(T["text"] if self.isChecked()
                                 else T["faint"]), 2))
            p.drawEllipse(QRectF(2, 2, 30, 30))
        p.setPen(Qt.PenStyle.NoPen)
        box = QRectF(6, 6, 22, 22)
        p.setBrush(QColor(a))
        p.drawPie(box, 45 * 16, 180 * 16)
        p.setBrush(QColor(b))
        p.drawPie(box, 225 * 16, 180 * 16)


# --- Window -----------------------------------------------------------------------------

class MainWindow(QMainWindow):
    def __init__(self, backend, theme=DEFAULT_THEME, demo=False):
        super().__init__()
        self.demo = demo
        self.setWindowTitle("FrostByte" + (" (demo)" if demo else ""))
        self.resize(1080, 760)
        self.setMinimumSize(1000, 720)
        self.link = Link(backend)
        self.link.status.connect(self.on_status)
        self.link.lost.connect(self.on_lost)
        self.link.failed.connect(self.on_failed)

        root = QWidget()
        row = QHBoxLayout(root)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        side = QWidget()
        side.setObjectName("side")
        side.setFixedWidth(196)
        nav = QVBoxLayout(side)
        nav.setContentsMargins(14, 22, 14, 20)
        nav.setSpacing(4)
        brand = QHBoxLayout()
        brand.setContentsMargins(10, 0, 0, 16)
        icon = QIcon(ICON_PATH).pixmap(QSize(24, 24))
        if not icon.isNull():
            mark = label()
            mark.setPixmap(icon)
            brand.addWidget(mark)
        brand.addWidget(label("FrostByte", "brand"), 1)
        nav.addLayout(brand)

        right = QVBoxLayout()
        right.setSpacing(0)
        self.banner = label("", "banner", wrap=True)
        self.banner.hide()
        self.toast = label("", "toast", wrap=True)
        self.toast.hide()
        self.toast_timer = QTimer(self, singleShot=True, interval=6000)
        self.toast_timer.timeout.connect(self.toast.hide)
        self.stack = QStackedWidget()
        right.addWidget(self.banner)
        right.addWidget(self.stack, 1)
        right.addWidget(self.toast)

        self.overview = Overview(self.link)
        self.curves = Curves(self.link)
        self.graphics = Graphics(self.link)
        self.keyboard = Keyboard(self.link)
        self.settings = Settings(self.link)
        self.pages = (self.overview, self.curves, self.graphics, self.keyboard,
                      self.settings)
        self.nav = QButtonGroup(self)
        for i, (text, page) in enumerate(zip(
                ("Overview", "Fan curves", "Graphics card", "Keyboard",
                 "Settings"),
                self.pages)):
            self.stack.addWidget(page)
            b = QPushButton(text)
            b.setObjectName("nav")
            b.setCheckable(True)
            b.setShortcut(f"Ctrl+{i + 1}")
            b.clicked.connect(lambda _c, n=i: self.go(n))
            self.nav.addButton(b, i)
            nav.addWidget(b)
        nav.addStretch(1)
        self.update_nav = QPushButton()
        self.update_nav.setObjectName("primary")
        self.update_nav.clicked.connect(self._show_update)
        self.update_nav.hide()
        nav.addWidget(self.update_nav)
        self.state = label("Connecting\N{HORIZONTAL ELLIPSIS}", "muted", wrap=True)
        self.state.setContentsMargins(10, 0, 0, 0)
        nav.addWidget(self.state)
        row.addWidget(side)
        row.addLayout(right, 1)
        self.setCentralWidget(root)
        self.settings.themed.connect(self.apply_theme)

        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self.link.poll)
        self.gpu_timer = QTimer(self, interval=2500)
        self.gpu_timer.timeout.connect(self.link.poll_gpu)
        self._build_tray()
        self.apply_theme(theme if theme in THEMES else DEFAULT_THEME, False)
        self.go(0)

    def go(self, i):
        self.nav.button(i).setChecked(True)
        self.stack.setCurrentIndex(i)
        self._pace()

    def _show_update(self):
        self.go(self.pages.index(self.settings))
        self.settings.area.ensureWidgetVisible(self.settings.update_button,
                                               0, 120)

    def _pace(self):
        """Poll only what is on screen; nvidia-smi keeps the dGPU awake."""
        seen = self.isVisible() and not self.isMinimized()
        for timer, want, first in (
                (self.timer, seen, self.link.poll),
                (self.gpu_timer,
                 seen and self.stack.currentWidget() is self.graphics,
                 self.link.poll_gpu)):
            if want and not timer.isActive():
                first()
                timer.start()
            elif not want:
                timer.stop()

    def showEvent(self, e):
        super().showEvent(e)
        self._pace()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._pace()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == e.Type.WindowStateChange:
            self._pace()

    def apply_theme(self, key, save=True):
        load_theme(key)
        QApplication.instance().setStyleSheet(stylesheet())
        self.settings.show_theme(key)
        for w in self.findChildren(QWidget):
            w.update()
        if save and not self.demo:
            QSettings("FrostByte", "FrostByte").setValue("theme", key)

    # -- status ---------------------------------------------------------------

    def _banner(self, text):
        self.banner.setText(text)
        self.banner.setVisible(bool(text))

    def on_status(self, s):
        self.stack.setEnabled(True)
        for page in self.pages:
            page.sync(s)
        self.nav.button(self.pages.index(self.keyboard)).setVisible(
            bool(s.get("keyboard")))
        if not s["driver_present"]:
            self._banner("The Acer fan driver isn't loaded, so fan control is "
                         "off. Run \"dkms status\" to check it.")
        elif s.get("fan_error"):
            self._banner("The driver is refusing fan changes. FrostByte keeps "
                         "trying. Firmware cooling may still be working.")
        elif s.get("sensors_lost"):
            self._banner("Temperature reading lost. The firmware now controls "
                         "the fan for it: " +
                         ", ".join(s["sensors_lost"]).upper())
        elif s["safety_override"]:
            self._banner("Safety limit reached. Both fans stay at full speed "
                         "until the laptop cools down.")
        else:
            self._banner("")
        self.state.setText("Demo data" if self.demo else "Service running")
        new = s.get("update", {})
        self.update_nav.setText(f"Update to {new.get('version')}")
        self.update_nav.setVisible(new.get("state") == "available"
                               and s["config"].get("update_mode") != "off")
        if s["daemon_version"] != fb.FROSTBYTE_VERSION:
            self._restart_if_replaced(s["daemon_version"])

    def _restart_if_replaced(self, version):
        """After an update this window still runs the old code: start anew,
        but never over unsaved changes."""
        if self.demo or installed_version() != version or \
                self.curves.dirty() or self.keyboard.dirty:
            return
        self.timer.stop()
        self.server.close()         # so the new window doesn't just wake us
        QProcess.startDetached(sys.executable, [os.path.abspath(__file__),
                                                "--show"])
        QApplication.instance().quit()

    def on_lost(self, _why):
        self.stack.setEnabled(False)
        for page in self.pages:
            page.lost()
        self._banner("FrostByte's background service isn't answering. Start it "
                     "with: sudo systemctl start frostbyte-daemon")
        self.state.setText("Service offline")

    def on_failed(self, why):
        self.toast.setText(f"That change wasn't applied: {why}")
        self.toast.show()
        self.toast_timer.start()

    # -- tray and single instance -----------------------------------------------

    def _build_tray(self):
        self.tray = QSystemTrayIcon(QIcon(ICON_PATH), self)
        self.tray.setToolTip("FrostByte")
        self.menu = QMenu()
        for text, fn in (
                ("Open FrostByte", self.bring_up), (None, None),
                ("Fans: Auto", lambda: self.link.send(cmd="set_mode", mode="auto")),
                ("Fans: Curve", lambda: self.link.send(cmd="set_mode", mode="curve")),
                ("Fans: Max", lambda: self.link.send(cmd="set_mode", mode="max")),
                (None, None), ("Quit", QApplication.instance().quit)):
            if text is None:
                self.menu.addSeparator()
                continue
            act = QAction(text, self)
            act.triggered.connect(lambda _c=False, f=fn: f())
            self.menu.addAction(act)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(
            lambda r: self.toggle()
            if r == QSystemTrayIcon.ActivationReason.Trigger else None)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def bring_up(self):
        self.setWindowState(self.windowState()
                            & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def toggle(self):
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self.bring_up()

    def listen(self):
        self.server = QLocalServer(self)
        QLocalServer.removeServer(INSTANCE)        # stale socket
        if self.server.listen(INSTANCE):
            self.server.newConnection.connect(self._incoming)

    def _incoming(self):
        while self.server.hasPendingConnections():
            sock = self.server.nextPendingConnection()

            def read(s=sock):
                msg = bytes(s.readAll())
                if msg:
                    self.bring_up() if msg == b"show" else self.toggle()
                    s.disconnectFromServer()
            sock.readyRead.connect(read)
            if sock.bytesAvailable():
                read()

    def closeEvent(self, event):
        # Keep running in the tray so the NitroSense key can bring it back -
        # but only where a tray actually exists.
        if not self.demo and QSystemTrayIcon.isSystemTrayAvailable():
            event.ignore()
            self.hide()
        else:
            event.accept()
            QApplication.instance().quit()


def main():
    demo = "--demo" in sys.argv
    app = QApplication(sys.argv)
    app.setApplicationName("FrostByte")
    app.setDesktopFileName("frostbyte")
    app.setStyle("Fusion")
    font = QFont()
    font.setFamilies(["IBM Plex Sans", "Inter", "Noto Sans", "sans-serif"])
    app.setFont(font)
    app.setWindowIcon(QIcon(ICON_PATH))
    app.setQuitOnLastWindowClosed(False)

    if not demo:
        probe = QLocalSocket()
        probe.connectToServer(INSTANCE)
        if probe.waitForConnected(300):
            probe.write(b"show" if "--show" in sys.argv else b"toggle")
            probe.waitForBytesWritten(300)
            probe.disconnectFromServer()
            return 0

    theme = QSettings("FrostByte", "FrostByte").value("theme", DEFAULT_THEME)
    win = MainWindow(DemoBackend() if demo else DaemonBackend(), theme, demo)
    if not demo:
        win.listen()
    win.show()
    code = app.exec()
    win.link.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
