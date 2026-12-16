"""GUI tests: the real window, drawn off screen, on a simulated laptop."""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="frostbyte-test-")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "common"), os.path.join(ROOT, "gui")]
try:
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QColor
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication
    import frostbyte_gui as g
except ImportError as exc:
    if os.environ.get("CI"):        # a skipped suite must not look green there
        raise
    raise unittest.SkipTest(f"PyQt6 is not installed: {exc}")

LEFT = Qt.MouseButton.LeftButton


class Backend(g.DemoBackend):
    def __init__(self):
        super().__init__()
        self.sent, self.up, self.delay, self.gpu_calls = [], True, 0, 0

    def request(self, req):
        time.sleep(self.delay)
        if not self.up:
            raise g.fb.DaemonError("down")
        if req["cmd"] != "get_status":
            self.sent.append(req)
        return super().request(req)

    def gpu_info(self):
        self.gpu_calls += 1
        return g.DemoBackend.gpu_info()


class Gui(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")

    def setUp(self):
        self.b = Backend()
        self.w = g.MainWindow(self.b, "glacier", True)
        self.w.timer.setInterval(100)
        self.w.show()
        self.until(lambda: self.w.overview.cpu.rpm is not None)
        self.addCleanup(self.w.deleteLater)
        self.addCleanup(self.w.link.close)
        self.addCleanup(self.w.hide)

    def until(self, check, seconds=5):
        end = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), end, "timed out")
            QTest.qWait(20)

    def click(self, widget):
        QTest.mouseClick(widget, LEFT)

    def page(self, page):
        self.w.go(self.w.pages.index(page))
        QTest.qWait(50)
        return page

    def test_looking_around_sends_nothing(self):
        for page in self.w.pages:
            self.page(page)
        QTest.qWait(1000)
        self.assertEqual(self.b.sent, [])

    def test_nvidia_smi_only_runs_on_its_page(self):
        self.assertEqual(self.b.gpu_calls, 0)
        self.page(self.w.graphics)
        self.until(lambda: self.b.gpu_calls)

    def test_sliders_do_not_undo_each_other(self):
        o = self.w.overview
        self.click(o.mode.buttons["manual"])
        o.cpu_fan.slider.setValue(70)
        o.gpu_fan.slider.setValue(80)
        self.until(lambda: len(self.b.sent) == 2)
        self.assertEqual(self.b.sent[-1],
                         {"cmd": "set_fans", "cpu": 70, "gpu": 80})
        QTest.keyClick(o.cpu_fan.slider, Qt.Key.Key_Right)
        self.until(lambda: len(self.b.sent) == 3)
        self.assertEqual(self.b.sent[-1]["cpu"], 71)
        o.cpu_fan.slider.setValue(19)
        self.assertEqual(o.cpu_fan.read.text(), "Firmware")

    def test_curve_editing(self):
        page = self.page(self.w.curves)
        c = page.canvas
        a, b = (c._pos(*p).toPoint() for p in (c.pts[2], (68, 55)))
        QTest.mousePress(c, LEFT, pos=a)
        QTest.mouseMove(c, b)
        QTest.qWait(300)
        QTest.mouseRelease(c, LEFT, pos=b)
        self.assertAlmostEqual(c.pts[2][0], 68, delta=1)
        c.move_point(2, 200, 0)
        self.assertLess(c.pts[2][0], c.pts[3][0])
        self.assertGreaterEqual(c.pts[2][1], c.pts[1][1])
        QTest.mouseDClick(c, LEFT, pos=c._pos(50, 80).toPoint())
        self.assertEqual(len(c.pts), 7)
        self.click(page.save)
        self.until(lambda: self.b.sent)
        QTest.qWait(200)
        self.assertEqual([r["which"] for r in self.b.sent], ["cpu"])
        self.b.s["config"]["gpu_curve"] = [[50, 30], [80, 90]]
        self.until(lambda: c.curves["gpu"] == [[50, 30], [80, 90]])

    def test_settings(self):
        page = self.page(self.w.settings)
        for _ in range(4):
            page.cpu_crit._bump(-1)
        self.until(lambda: self.b.sent)
        self.click(page.switches["battery_limiter"])
        self.click(page.usb.buttons["30"])
        with mock.patch.object(g.QMessageBox, "question") as ask:
            ask.return_value = g.QMessageBox.StandardButton.No
            self.click(page.calibrate)
            ask.return_value = g.QMessageBox.StandardButton.Yes
            self.click(page.calibrate)
        self.until(lambda: page.calibrate.text() == "Stop")
        self.assertEqual(self.b.sent, [
            {"cmd": "set_crit", "cpu": 91, "gpu": 88},
            {"cmd": "set_device", "name": "battery_limiter", "value": 0},
            {"cmd": "set_device", "name": "usb_charging", "value": 30},
            {"cmd": "set_device", "name": "battery_calibration", "value": 1}])

    def test_unsupported_features_are_disabled(self):
        self.b.s.update(lcd_override=None, usb_charging=None, keyboard=False)
        page = self.page(self.w.settings)
        self.until(lambda: not page.usb.isEnabled())
        self.assertFalse(page.switches["lcd_override"].isEnabled())
        self.assertTrue(page.switches["battery_limiter"].isEnabled())
        self.assertTrue(self.w.nav.button(3).isHidden())

    def test_updates(self):
        page, b = self.page(self.w.settings), self.b
        self.assertEqual(page.update_button.text(), "Check now")
        b.s["update"] = {"state": "available", "version": "9.0.0",
                         "notes": "### New\n- x", "installable": True}
        self.until(lambda: page.update_button.text() == "Install 9.0.0")
        self.assertFalse(self.w.update_nav.isHidden())
        self.click(page.update_button)
        self.until(lambda: b.sent)
        self.click(page.updates.buttons["off"])
        self.until(self.w.update_nav.isHidden)
        self.assertFalse(page.update_button.isEnabled())
        self.assertEqual(b.sent, [{"cmd": "install_update"},
                                  {"cmd": "set_update_mode", "mode": "off"}])
        b.s["update"]["installable"] = False
        self.click(page.updates.buttons["manual"])
        self.until(lambda: "Releases page" in page.update_note.text())
        self.assertEqual(page.update_button.text(), "Check now")

    def test_restarts_itself_once_updated(self):
        w = self.w
        w.demo, w.server = False, mock.Mock()
        with mock.patch.object(g, "installed_version", return_value="9.0.0"), \
                mock.patch.object(g.QProcess, "startDetached") as start, \
                mock.patch.object(g.QApplication, "quit"):
            self.b.s["daemon_version"] = "9.0.0"
            w.keyboard.dirty = True                 # unsaved: wait
            QTest.qWait(300)
            start.assert_not_called()
            w.keyboard.dirty = False
            self.until(lambda: start.called)
            QTest.qWait(300)
            start.assert_called_once()
        w.demo = True

    def test_keyboard_colors(self):
        page = self.page(self.w.keyboard)
        with mock.patch.object(g.QColorDialog, "getColor",
                               return_value=QColor("#ff0000")):
            self.click(page.zones[1])
        page.sliders["brightness"].setValue(60)
        QTest.qWait(300)                        # polling keeps unsaved edits
        self.click(page.apply)
        self.until(lambda: self.b.sent)
        self.assertEqual(self.b.sent, [{
            "cmd": "set_keyboard", "effect": "static", "brightness": 60,
            "speed": 5, "direction": "right",
            "colors": ["ffffff", "ff0000", "ffffff", "ffffff"]}])
        self.click(page.effect.buttons["neon"])
        self.assertFalse(page.zones[0].isEnabled())
        self.assertFalse(page.rows["direction"].isEnabled())

    def test_slow_daemon_does_not_freeze_the_window(self):
        self.b.delay = 1
        QTest.qWait(200)
        start = time.monotonic()
        self.app.processEvents()
        self.assertLess(time.monotonic() - start, .5)
        self.b.delay = 0

    def test_override_and_lost_daemon(self):
        w, b = self.w, self.b
        b.s["safety_override"] = True
        self.until(w.banner.isVisible)
        self.assertFalse(w.overview.cpu_fan.slider.isEnabled())
        b.s["safety_override"] = False
        self.until(lambda: not w.banner.isVisible())
        b.up = False
        self.until(lambda: not w.stack.isEnabled())
        self.assertIsNone(w.overview.cpu.temp)
        b.up = True
        self.until(lambda: w.stack.isEnabled() and not w.banner.isVisible())

    def test_hidden_window_does_not_poll(self):
        self.w.hide()
        self.assertFalse(self.w.timer.isActive())
        self.w.show()
        self.assertTrue(self.w.timer.isActive())


if __name__ == "__main__":
    unittest.main()
