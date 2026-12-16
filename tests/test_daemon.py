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


RealHardware = fbd.Hardware


class FakeHardware:
    def __init__(self):
        self.available = True
        self.features = {"fan_speed"}
        self.cpu, self.gpu, self.asleep = 50.0, 50.0, False
        self.fans, self.fail, self.writes = (0, 0), False, 0
        self.driver_name = self.driver_version = self.sense_path = "fake"

        self.ac, self.profile, self.settings = None, "balanced", {}
        self.keyboard, self.kb_writes = True, []

    def refresh(self): return False
    def detect(self): return self.available
    def cpu_temp(self): return self.cpu
    def gpu_temp(self): return self.gpu
    def gpu_asleep(self): return self.asleep
    def get_fan_speed(self): return self.fans
    def fan_rpms(self): return 3000, 3000
    def ac_online(self): return self.ac
    def get_profile(self): return self.profile
    def profile_choices(self): return ["quiet", "balanced", "performance"]
    def profile_manager(self): return None
    def get_setting(self, name): return self.settings.get(name)
    def has_keyboard(self): return self.keyboard

    def set_profile(self, name):
        self.profile = name
        return True

    def set_setting(self, name, value):
        self.settings[name] = value
        return True

    def set_keyboard(self, lighting):
        self.kb_writes.append(lighting)
        return True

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
                d = self.daemon(f"[fans]\nmode={mode}\nmanual_cpu=30\n"
                                "manual_gpu=30\n")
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


class Updates(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(fbd.sys.modules["frostbyte_common"],
                              "UPDATE_STATE_PATH",
                              os.path.join(self.dir, "update.json"))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(fbd.subprocess, "run")
        self.run_ = p.start()
        self.addCleanup(p.stop)

    def started(self):
        return [c.args[0][-1] for c in self.run_.call_args_list]

    def test_nothing_is_checked_unless_asked(self):
        d = self.daemon(TEMPLATE)
        self.ticks(d, 5)
        self.assertEqual(d.status()["config"]["update_mode"], "manual")
        self.assertEqual(self.started(), [])
        self.assertTrue(d.dispatch({"cmd": "check_update"})["ok"])
        self.assertEqual(self.started(), ["frostbyte-update@check.service"])
        self.assertEqual(d.status()["update"]["state"], "checking")
        self.assertFalse(d.dispatch({"cmd": "install_update"})["ok"])

    def test_modes(self):
        d = self.daemon()
        self.assertTrue(d.dispatch({"cmd": "set_update_mode",
                                    "mode": "off"})["ok"])
        self.assertFalse(d.dispatch({"cmd": "check_update"})["ok"])
        self.assertFalse(d.dispatch({"cmd": "set_update_mode",
                                     "mode": "x"})["ok"])
        self.assertEqual(self.started(), [])
        d.dispatch({"cmd": "set_update_mode", "mode": "auto"})
        self.assertEqual(fbd.Config.load().update_mode, "auto")
        self.assertEqual(self.started(), ["frostbyte-update@auto.service"])

    def test_old_news_is_dropped(self):
        d = self.daemon()
        for version, state in ((fbd.FROSTBYTE_VERSION, "idle"),
                               ("99.0.0", "available")):
            fbd.write_update_state("available", version=version)
            self.assertEqual(d.status()["update"]["state"], state)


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

    def test_only_local_users_and_admins_may_change_things(self):
        d = self.daemon()
        with mock.patch.object(fbd, "LOGIND_USERS", self.dir), \
                mock.patch.object(fbd, "ADMIN_GROUPS", ("no-such-group",)):
            for seats, allowed in (("seat0", True), ("", False)):
                with open(os.path.join(self.dir, "4242"), "w") as fh:
                    fh.write(f"NAME=x\nSEATS={seats}\nUID=4242\n")
                reply = d.dispatch({"cmd": "set_mode", "mode": "max"}, 4242)
                self.assertEqual(reply["ok"], allowed)
            self.assertFalse(d.dispatch({"cmd": "set_mode"}, 4243)["ok"])
            self.assertTrue(d.dispatch({"cmd": "get_status"}, 4243)["ok"])

    def test_socket_passes_on_who_is_asking(self):
        d = self.daemon()
        ours, theirs = fbd.socket.socketpair()
        with ours, mock.patch.object(fbd, "may_control",
                                     return_value=False) as check:
            ours.sendall(b'{"cmd": "set_mode", "mode": "max"}\n')
            d._client_thread(theirs)
            self.assertIn(b"not allowed", ours.recv(4096))
        check.assert_called_once_with(os.getuid())
        self.assertEqual(d.mode, "auto")


class Curves(Base):
    def test_wobble_is_ignored_but_heat_is_not(self):
        d = self.daemon("[fans]\nmode=curve\n")
        d.hw.cpu = 71
        d.tick()
        n, speed = d.hw.writes, d.hw.fans
        for i in range(10):
            d.hw.cpu = 70 + i % 2
            d.tick()
        self.assertEqual((d.hw.writes, d.hw.fans), (n, speed))
        d.hw.cpu = 72
        d.tick()
        self.assertGreater(d.hw.fans[0], speed[0])
        d.hw.cpu = 65
        d.tick()
        self.assertEqual(d.hw.fans[0], 45)

    def test_crawling_speeds_go_to_the_firmware(self):
        d = self.daemon("[fans]\nmode=curve\n[curves]\ncpu=40:0,80:100\n")
        for temp, speed in ((41, 0), (47, 0), (48, 20), (60, 50)):
            d.hw.cpu = temp
            d.tick()
            self.assertEqual(d.hw.fans[0], speed)
        d.dispatch({"cmd": "set_fans", "cpu": 1, "gpu": 60})
        self.assertEqual(d.hw.fans, (0, 60))


class Profiles(Base):
    CONF = "[profiles]\nac=performance\nbattery=quiet\n"

    def plugged_in(self, text=CONF):
        d = self.daemon(text)
        d.hw.ac = True
        d.tick()
        return d

    def test_profile_follows_the_charger(self):
        d = self.plugged_in()
        self.assertEqual(d.hw.profile, "performance")
        d.hw.ac = False
        d.tick()
        self.assertEqual(d.hw.profile, "quiet")

    def test_turning_following_on_applies_it_now(self):
        d = self.plugged_in(self.CONF + "follow_power_source=no\n")
        self.assertEqual(d.hw.profile, "balanced")
        d.dispatch({"cmd": "set_follow_power", "enabled": True})
        self.assertEqual(d.hw.profile, "performance")

    def test_choice_made_elsewhere_is_remembered(self):
        d = self.plugged_in()
        d._settle_until = 0
        d.hw.profile = "balanced"
        self.ticks(d, 2)
        self.assertEqual(fbd.Config.load().profile_ac, "balanced")
        self.assertEqual(fbd.Config.load().profile_battery, "quiet")

    def test_automatic_change_after_plugging_in_is_not_a_choice(self):
        d = self.plugged_in()
        d.hw.profile = "balanced"
        d.tick()
        d._settle_until = 0
        self.ticks(d, 2)
        self.assertEqual(fbd.Config.load().profile_ac, "performance")


class Device(Base):
    def daemon(self, text=None):
        d = super().daemon(text)
        d.hw.features |= set(fbd.DEVICE_SETTINGS)
        d.hw.settings = dict.fromkeys(fbd.DEVICE_SETTINGS, 0)
        return d

    def put(self, d, name, value):
        return d.dispatch({"cmd": "set_device", "name": name, "value": value})

    def test_settings_are_checked_and_show_up_at_once(self):
        d = self.daemon()
        self.assertEqual(d.status()["usb_charging"], 0)
        self.assertTrue(self.put(d, "usb_charging", 20)["ok"])
        self.assertTrue(self.put(d, "lcd_override", True)["ok"])
        s = d.status()
        self.assertEqual((s["usb_charging"], s["lcd_override"]), (20, True))
        for name, value in (("usb_charging", 15), ("fan_speed", 1),
                            ("lcd_override", "on"), ("lcd_override", [])):
            self.assertFalse(self.put(d, name, value)["ok"])
        d.hw.features.discard("lcd_override")
        self.assertFalse(self.put(d, "lcd_override", 1)["ok"])

    def test_calibration_only_runs_on_the_charger(self):
        d = self.daemon()
        d.hw.ac = False
        self.assertFalse(self.put(d, "battery_calibration", 1)["ok"])
        d.hw.ac = True
        d.tick()
        self.assertTrue(self.put(d, "battery_calibration", 1)["ok"])
        d.tick()
        self.assertEqual(d.hw.settings["battery_calibration"], 1)
        d.hw.ac = False
        d.tick()
        self.assertEqual(d.hw.settings["battery_calibration"], 0)

    def test_lighting_is_saved_and_restored(self):
        d = self.daemon()
        d.tick()
        self.assertEqual(d.hw.kb_writes, [])        # never set: hands off
        self.assertTrue(d.dispatch({
            "cmd": "set_keyboard", "effect": "static", "brightness": 70,
            "colors": ["#FF0000", "00ff00", "0000ff", "ffffff"]})["ok"])
        again = self.daemon()
        self.ticks(again, 3)
        self.assertEqual(again.hw.kb_writes, d.hw.kb_writes)
        with mock.patch.object(again, "_suspended_seconds",
                               return_value=again._sleep_offset + 60):
            self.ticks(again, 3)
        self.assertEqual(len(again.hw.kb_writes), 2)

    def test_bad_lighting_is_refused(self):
        d = self.daemon()
        for req in ({}, {"effect": "disco"}, {"effect": "wave", "speed": 10},
                    {"effect": "static", "colors": ["red"]},
                    {"effect": "static", "colors": ["ffffff"] * 3},
                    {"effect": "static", "brightness": None},
                    {"effect": []}):
            with self.subTest(req):
                self.assertFalse(d.dispatch({"cmd": "set_keyboard",
                                             **req})["ok"])
        self.assertEqual(d.hw.kb_writes, [])

    def test_lighting_is_written_the_way_the_driver_reads_it(self):
        hw = RealHardware.__new__(RealHardware)
        with mock.patch.object(fbd, "KEYBOARD_PATH", self.dir):
            for light, name, text in (
                    (("static", 70, 5, "left", ["ff0000", "00ff00", "0000ff",
                                                "ffffff"]),
                     "per_zone_mode", "ff0000,00ff00,0000ff,ffffff,70"),
                    (("shifting", 50, 3, "right", ["ff8000"]),
                     "four_zone_mode", "4,3,50,2,255,128,0"),
                    (("wave", 50, 3, "left"), "four_zone_mode",
                     "3,3,50,1,255,255,255")):
                self.assertTrue(hw.set_keyboard(fbd.check_lighting(*light)))
                with open(os.path.join(self.dir, name)) as fh:
                    self.assertEqual(fh.read(), text)


if __name__ == "__main__":
    unittest.main()
