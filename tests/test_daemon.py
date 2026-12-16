"""Daemon tests. Run with: make test

Everything runs on fake hardware and a temporary config file; the real fans,
socket and /etc are never touched.
"""
import importlib.util
import logging
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "common"))
spec = importlib.util.spec_from_file_location(
    "fbd", os.path.join(ROOT, "daemon", "frostbyte-daemon.py"))
fbd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fbd)
logging.disable(logging.CRITICAL)
with open(os.path.join(ROOT, "etc", "frostbyte.conf"), encoding="utf-8") as fh:
    TEMPLATE = fh.read()


class FakeHardware:
    def __init__(self):
        self.available = True
        self.features = {"fan_speed"}
        self.cpu, self.gpu, self.asleep = 50.0, 50.0, False
        self.fans, self.fail, self.writes = (0, 0), False, 0
        self.driver_name = self.driver_version = self.sense_path = "fake"

    def refresh(self): pass
    def detect(self): return self.available
    def cpu_temp(self): return self.cpu
    def gpu_temp(self): return self.gpu
    def gpu_asleep(self): return self.asleep
    def get_fan_speed(self): return self.fans
    def fan_rpms(self): return 3000, 3000
    def ac_online(self): return None
    def get_profile(self): return "balanced"
    def profile_choices(self): return ["balanced"]

    def set_fan_speed(self, cpu, gpu, quiet=False):
        self.writes += 1
        if not self.fail:
            self.fans = (cpu, gpu)
        return not self.fail


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.conf = os.path.join(tmp.name, "frostbyte.conf")
        for name, value in (("CONFIG_PATH", self.conf),
                            ("SOCKET_PATH", os.path.join(tmp.name, "sock")),
                            ("Hardware", FakeHardware)):
            p = mock.patch.object(fbd, name, value)
            p.start()
            self.addCleanup(p.stop)

    def write(self, text):
        with open(self.conf, "w", encoding="utf-8") as fh:
            fh.write(text)

    def read(self):
        with open(self.conf, encoding="utf-8") as fh:
            return fh.read()

    def daemon(self, text=None):
        if text is not None:
            self.write(text)
        return fbd.FrostByteDaemon()

    def ticks(self, d, n):
        for _ in range(n):
            d.tick()

    def overheat(self, d):
        d.tick()
        d.hw.cpu = 99
        self.ticks(d, 3)
        self.assertTrue(d.safety_override)


class Safety(Base):
    def test_spike_is_ignored_but_sustained_heat_is_not(self):
        d = self.daemon()
        d.hw.cpu = 99
        self.ticks(d, 2)
        self.assertEqual(d.hw.fans, (0, 0))
        d.tick()
        self.assertEqual(d.hw.fans, (100, 100))
        d.hw.cpu = 90
        self.ticks(d, 5)
        self.assertTrue(d.safety_override)
        d.hw.cpu = 80
        self.ticks(d, 5)
        self.assertEqual((d.safety_override, d.hw.fans), (False, (0, 0)))

    def test_failed_override_write_is_retried(self):
        d = self.daemon()
        d.tick()
        d.hw.fail = True
        d.hw.cpu = 99
        self.ticks(d, 5)
        self.assertTrue(d.status()["fan_error"])
        d.hw.fail = False
        d.tick()
        self.assertEqual(d.hw.fans, (100, 100))
        self.assertFalse(d.status()["fan_error"])

    def test_commands_cannot_cancel_override(self):
        d = self.daemon()
        self.overheat(d)
        d.hw.cpu = 94
        for req in ({"cmd": "set_fans", "cpu": 1, "gpu": 1},
                    {"cmd": "set_mode", "mode": "auto"}):
            reply = d.dispatch(req)
            self.assertTrue(reply["ok"] and reply["safety_override"])
            self.ticks(d, 5)
            self.assertEqual(d.hw.fans, (100, 100))

    def test_chosen_speed_returns_after_override(self):
        d = self.daemon()
        self.overheat(d)
        d.dispatch({"cmd": "set_fans", "cpu": 40, "gpu": 45})
        d.hw.cpu = 60
        self.ticks(d, 5)
        self.assertEqual(d.hw.fans, (40, 45))

    def test_override_needs_steady_cooling_to_end(self):
        d = self.daemon()
        self.overheat(d)
        for cpu in (80, 80, 80, 80, 92, 80, 80, 80, 80):
            d.hw.cpu = cpu
            d.tick()
            self.assertEqual(d.hw.fans, (100, 100))
        d.tick()
        self.assertEqual(d.hw.fans, (0, 0))

    def test_lost_sensor_keeps_override(self):
        d = self.daemon()
        self.overheat(d)
        d.hw.cpu = None
        self.ticks(d, 20)
        self.assertTrue(d.safety_override)
        self.assertEqual(d.hw.fans, (100, 100))

    def test_gap_in_readings_does_not_restart_the_count(self):
        d = self.daemon()
        for cpu in (50, 99, 99, None, 99):
            d.hw.cpu = cpu
            d.tick()
        self.assertTrue(d.safety_override)

    def test_gpu_that_never_had_a_sensor_does_not_hold_override(self):
        d = self.daemon()
        d.hw.gpu = None
        self.overheat(d)
        d.hw.cpu = 60
        self.ticks(d, 5)
        self.assertFalse(d.safety_override)

    def test_lost_sensor_returns_that_fan_to_firmware(self):
        for mode in ("manual", "curve"):
            with self.subTest(mode):
                d = self.daemon(f"[fans]\nmode={mode}\nmanual_cpu=10\n"
                                "manual_gpu=10\n")
                d.tick()
                before = d.hw.fans
                d.hw.cpu = None
                self.ticks(d, 2)
                self.assertEqual(d.hw.fans, before)
                d.tick()
                self.assertEqual(d.hw.fans, (0, before[1]))
                self.assertEqual(d.status()["sensors_lost"], ["cpu"])

    def test_sleeping_gpu_is_not_a_lost_sensor(self):
        d = self.daemon("[fans]\nmode=curve\n")
        d.hw.gpu = 80
        d.tick()
        d.hw.asleep = True
        with mock.patch.object(d.hw, "gpu_temp",
                               side_effect=AssertionError("woke the GPU")):
            self.ticks(d, 10)
        self.assertEqual(d.hw.fans[1], 20)
        self.assertEqual(d.status()["sensors_lost"], [])


class FanState(Base):
    def test_resume_applies_setting_again(self):
        d = self.daemon("[fans]\nmode=max\n")
        self.ticks(d, 2)
        n = d.hw.writes
        with mock.patch.object(d, "_suspended_seconds",
                               return_value=d._sleep_offset + 60):
            self.ticks(d, 3)
        self.assertEqual(d.hw.writes, n + 1)

    def test_reset_setting_is_restored(self):
        d = self.daemon("[fans]\nmode=max\n")
        d.tick()
        d.hw.fans = (0, 0)
        d.tick()
        self.assertEqual(d.hw.fans, (100, 100))

    def test_choosing_a_mode_always_writes(self):
        d = self.daemon("[fans]\nmode=max\n")
        d.tick()
        n = d.hw.writes
        d.dispatch({"cmd": "set_mode", "mode": "max"})
        self.assertEqual(d.hw.writes, n + 1)

    def test_rewrites_occasionally_but_not_in_auto(self):
        for mode, most in (("max", 5), ("auto", 1)):
            with self.subTest(mode):
                d = self.daemon(f"[fans]\nmode={mode}\n")
                self.ticks(d, 60)
                self.assertLessEqual(d.hw.writes, most)
                self.assertGreaterEqual(d.hw.writes, most - 1)

    def test_shutdown_frees_fans_and_keeps_hand_edits(self):
        d = self.daemon(TEMPLATE.replace("mode = auto", "mode = max"))
        d.tick()
        edited = self.read().replace("cpu_crit = 95", "cpu_crit = 90")
        self.write(edited)
        with mock.patch.object(fbd.os, "_exit"):
            d.shutdown()
        self.assertEqual(d.hw.fans, (0, 0))
        self.assertEqual(self.read(), edited)


class ConfigFile(Base):
    def test_shipped_config_loads_as_the_defaults(self):
        self.write(TEMPLATE)
        self.assertEqual(fbd.Config.load()._values(), fbd.Config()._values())

    def test_save_changes_only_what_changed(self):
        d = self.daemon(TEMPLATE)
        edited = TEMPLATE.replace("gpu_crit = 88", "gpu_crit = 80")
        self.write(edited)
        self.assertTrue(d.dispatch({"cmd": "set_mode", "mode": "max"})["saved"])
        self.assertEqual(self.read(),
                         edited.replace("\nmode = auto", "\nmode = max"))
        self.assertEqual(os.listdir(self.dir), ["frostbyte.conf"])

    def test_bad_values_fall_back_one_by_one(self):
        self.write("[fans]\nmode = turbo\nmanual_cpu = fast\nmanual_gpu = 60%\n"
                   "[curves]\ncpu = 40:inf,x\ngpu = 40:90,80:10\n"
                   "[profiles]\nfollow_power_source = maybe\n"
                   "[safety]\ncpu_crit = 500\ngpu_crit = 80\n")
        c = fbd.Config.load()
        self.assertEqual((c.mode, c.manual_cpu, c.manual_gpu),
                         ("auto", 50, 60))
        self.assertEqual(c.cpu_curve, fbd.DEFAULT_CPU_CURVE)
        self.assertEqual(c.gpu_curve, fbd.DEFAULT_GPU_CURVE)
        self.assertEqual((c.follow_power_source, c.cpu_crit, c.gpu_crit),
                         (True, 105, 80))

    def test_unreadable_files_do_not_stop_the_daemon(self):
        self.write("no section here\n")
        d = self.daemon()
        d.dispatch({"cmd": "set_mode", "mode": "max"})
        self.assertTrue(os.path.exists(self.conf + ".broken"))
        self.assertEqual(fbd.Config.load().mode, "max")
        with open(self.conf, "wb") as fh:
            fh.write(b"\xff\xfe\x00bad")
        self.assertEqual(fbd.Config.load().mode, "auto")

    def test_missing_file_section_and_key_are_created(self):
        d = self.daemon()
        d.dispatch({"cmd": "set_crit", "cpu": 90, "gpu": 85})
        self.assertEqual(fbd.Config.load().cpu_crit, 90)
        d = self.daemon("[hotkey]\nkeycodes = 99\n[fans]\n# mine\n")
        d.dispatch({"cmd": "set_mode", "mode": "max"})
        d.dispatch({"cmd": "set_crit", "cpu": 91, "gpu": 85})
        c = fbd.Config.load()
        self.assertEqual((c.mode, c.cpu_crit), ("max", 91))
        self.assertIn("keycodes = 99", self.read())
        self.assertIn("# mine", self.read())

    def test_failed_save_is_reported_and_retried(self):
        d = self.daemon(TEMPLATE)
        with mock.patch.object(fbd.os, "replace", side_effect=OSError):
            reply = d.dispatch({"cmd": "set_mode", "mode": "max"})
        self.assertEqual((reply["ok"], reply["saved"]), (True, False))
        d.dispatch({"cmd": "set_crit", "cpu": 90, "gpu": 88})
        self.assertEqual(fbd.Config.load().mode, "max")


class Commands(Base):
    def test_unsafe_curves_are_rejected(self):
        d = self.daemon()
        for pts in ([[200, 40], [300, 80]], [[40, 100], [90, 5]], [[50, 50]],
                    [[50, 20], [50, 40]], [[40, 20], [60]], [["a", 1], [2, 3]]):
            with self.subTest(pts):
                reply = d.dispatch({"cmd": "set_curve", "which": "cpu",
                                    "points": pts})
                self.assertFalse(reply["ok"])
                self.assertEqual(d.config.cpu_curve, fbd.DEFAULT_CPU_CURVE)

    def test_good_curve_is_saved(self):
        d = self.daemon()
        self.assertTrue(d.dispatch({"cmd": "set_curve", "which": "gpu",
                                    "points": [[80, 90], [40, 20]]})["ok"])
        self.assertEqual(fbd.Config.load().gpu_curve, [(40, 20), (80, 90)])

    def test_request_must_be_an_object(self):
        self.assertFalse(self.daemon().dispatch([])["ok"])


if __name__ == "__main__":
    unittest.main()
