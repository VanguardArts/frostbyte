#!/usr/bin/env python3
"""Redraw the README screenshots in docs/screenshots/ from the demo laptop.

Needs only PyQt6, no display. Run from anywhere: scripts/screenshots.py [dir]
"""
import os
import sys
import tempfile
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "gui"))

import frostbyte_gui as g                        # noqa: E402
from PyQt6.QtGui import QFont                    # noqa: E402
from PyQt6.QtTest import QTest                   # noqa: E402
from PyQt6.QtWidgets import QApplication         # noqa: E402

out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    ROOT, "docs", "screenshots")
app = QApplication([])
app.setStyle("Fusion")
font = QFont()
font.setFamilies(["IBM Plex Sans", "Inter", "Noto Sans"])
app.setFont(font)
demo = g.DemoBackend()
demo.s["config"]["lighting"] = g.fb.check_lighting(
    "static", colors=["7fd0f5", "97a3fb", "b79dfb", "f58fc4"])
win = g.MainWindow(demo, g.DEFAULT_THEME, True)
now = time.monotonic()
for i in range(g.HISTORY_SECONDS, 0, -1):
    win.overview.history.push(*demo.temps(-i), when=now - i)
win.show()
for i, name in enumerate(("overview", "curves", "graphics", "keyboard",
                          "settings")):
    win.go(i)
    win.stack.setFocus()
    QTest.qWait(400)
    win.grab().save(os.path.join(out, name + ".png"))
win.link.close()
