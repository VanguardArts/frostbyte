"""frostctl and frostbyte-gpu-run tests; the daemon is replaced by a fake."""
import contextlib
import io
import os
import subprocess
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "common"), os.path.join(ROOT, "cli")]
import frostctl  # noqa: E402

fb = frostctl.fb
STATUS = {"fan_setting": [0, 50], "cpu_temp": 60.0, "gpu_temp": None,
          "cpu_rpm": 3000, "gpu_rpm": None, "mode": "auto"}


class Cli(unittest.TestCase):
    def run_cli(self, *argv, answer=None):
        """Return (exit code, output, requests sent)."""
        out, sent = io.StringIO(), []

        def request(req, *_a):
            sent.append(req)
            return {"ok": True}
        with mock.patch.object(fb, "request", request), \
                mock.patch.object(sys, "argv", ["frostctl", *argv]), \
                mock.patch("builtins.input", return_value=answer), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                frostctl.main()
                code = 0
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), sent

    def test_laptop_settings(self):
        for argv, name, value in (
                (("limiter", "on"), "battery_limiter", 1),
                (("boot-sound", "off"), "boot_animation_sound", 0),
                (("usb-charging", "20"), "usb_charging", 20),
                (("usb-charging", "off"), "usb_charging", 0),
                (("calibrate", "start", "--yes"), "battery_calibration", 1),
                (("calibrate", "stop"), "battery_calibration", 0)):
            code, _out, sent = self.run_cli(*argv)
            self.assertEqual((code, sent), (0, [
                {"cmd": "set_device", "name": name, "value": value}]))

    def test_calibration_asks_first(self):
        self.assertEqual(self.run_cli("calibrate", "start", answer="")[2], [])
        self.assertEqual(
            len(self.run_cli("calibrate", "start", answer="y")[2]), 1)

    def test_keyboard(self):
        _c, _o, sent = self.run_cli("keyboard", "static", "#FF0000",
                                    "--brightness", "40")
        self.assertEqual(sent[0]["colors"], ["ff0000"] * 4)
        code, out, sent = self.run_cli("keyboard", "static", "red")
        self.assertEqual((code, sent), (1, []))
        self.assertIn("not a color", out)

    def test_update_waits_through_the_restart(self):
        states = [{"update": {"state": "downloading"}}, fb.DaemonError("gone"),
                  {"update": {"state": "updated", "version": "9.0.0"}}]
        with mock.patch.object(fb, "get_status", side_effect=states), \
                mock.patch.object(frostctl.time, "sleep"):
            code, out, sent = self.run_cli("update", "install")
        self.assertEqual((code, sent), (0, [{"cmd": "install_update"}]))
        self.assertIn("Updated to FrostByte 9.0.0", out)

    def test_watch_outlives_a_daemon_restart(self):
        replies = [STATUS, STATUS, fb.DaemonError("gone"), STATUS,
                   KeyboardInterrupt]
        with mock.patch.object(fb, "get_status", side_effect=replies), \
                mock.patch.object(frostctl.time, "sleep"):
            code, out, _sent = self.run_cli("watch")
        self.assertEqual(code, 0)
        self.assertIn("waiting", out)
        self.assertEqual(out.count("3000RPM"), 2)

    def test_help_for_every_command(self):
        for sub in frostctl.build_parser()._subparsers._group_actions[0].choices:
            self.assertEqual(self.run_cli(sub, "--help")[0], 0)
        self.assertEqual(self.run_cli("--help")[0], 0)


class GpuRun(unittest.TestCase):
    def run_it(self, *argv):
        env = dict(os.environ, PYTHONPATH=os.path.join(ROOT, "common"))
        return subprocess.run(
            [sys.executable, os.path.join(ROOT, "cli", "frostbyte-gpu-run"),
             *argv], capture_output=True, text=True, env=env, timeout=20)

    def test_behaves_like_the_app(self):
        r = self.run_it("sh", "-c", "echo $__NV_PRIME_RENDER_OFFLOAD; exit 7")
        self.assertEqual((r.returncode, r.stdout), (7, "1\n"))
        self.assertEqual(self.run_it("no-such-app").returncode, 127)


if __name__ == "__main__":
    unittest.main()
