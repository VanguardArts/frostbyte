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
"""
frostbyte-daemon - root service that owns all hardware interaction.

Talks to the acer-wmi kernel driver (acer-wmi-linuwu / linuwu_sense layout)
through sysfs, polls sensors, runs the fan-curve engine and safety override,
and serves a small JSON API over a Unix socket for the CLI and GUI.

Protocol: one JSON object per line, request -> response.
    -> {"cmd": "get_status"}
    <- {"ok": true, "status": {...}}
"""

import configparser
import glob
import grp
import json
import logging
import logging.handlers
import os
import pwd
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from frostbyte_common import (  # noqa: E402
    FROSTBYTE_VERSION, SOCKET_PATH, CONFIG_PATH, LOG_PATH,
    MODE_AUTO, MODE_MANUAL, MODE_MAX, MODE_CURVE, ALL_MODES, MIN_FAN_PCT,
    DEVICE_SETTINGS, KEYBOARD_EFFECTS, KEYBOARD_DIRECTIONS, check_lighting,
    UPDATE_AUTO, UPDATE_MANUAL, UPDATE_OFF, UPDATE_MODES, UPDATE_BUSY,
    read_update_state, write_update_state,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SENSE_BASE_CANDIDATES = (
    "/sys/devices/platform/acer-wmi/nitro_sense",
    "/sys/devices/platform/acer-wmi/predator_sense",
)
HWMON_ROOT_CANDIDATES = (
    "/sys/devices/platform/acer-wmi/hwmon",
    "/sys/module/linuwu_sense/drivers/platform:acer-wmi/acer-wmi/hwmon",
)
KEYBOARD_PATH = "/sys/devices/platform/acer-wmi/four_zoned_kb"
PLATFORM_PROFILE = "/sys/firmware/acpi/platform_profile"
PLATFORM_PROFILE_CHOICES = "/sys/firmware/acpi/platform_profile_choices"

TICK_SECONDS = 2.0
CPU_TEMP_CRIT = 95       # degC: default crit threshold (configurable, [safety])
GPU_TEMP_CRIT = 88
CRIT_RELEASE_HYST = 8     # release override when below crit minus this
CRIT_SUSTAIN_TICKS = 3   # consecutive polls above crit before fans go 100%
CRIT_COOL_TICKS = 5      # consecutive cool polls before the override ends
SENSOR_LOST_TICKS = 3    # polls without a reading before a sensor counts as lost
REASSERT_TICKS = 15      # rewrite manual/curve/max settings this often (~30 s)
CURVE_FALL_HYST = 3      # cool this much before a curve slows the fan again
SETTLE_SECONDS = 20      # after start, resume or (un)plugging, profile changes
                         # by others are automatic, not the user's choice
DEVICE_CACHE_SECONDS = 10   # each read of a laptop setting is a firmware call
CPU_SENSORS = ("coretemp", "k10temp", "zenpower")   # Intel, AMD, AMD (3rd party)

DEFAULT_CPU_CURVE = [(40, 20), (55, 30), (65, 45), (75, 65), (85, 85), (93, 100)]
DEFAULT_GPU_CURVE = [(40, 20), (55, 35), (65, 55), (75, 75), (85, 100)]

# Who may change settings: root, whoever is logged in at the laptop itself,
# and administrators (for frostctl over SSH). Anyone may read the status.
ADMIN_GROUPS = ("sudo", "wheel", "admin")
READ_ONLY_COMMANDS = ("ping", "get_status")
LOGIND_USERS = "/run/systemd/users"
PROFILE_MANAGERS = ("power-profiles-daemon", "tuned-ppd")

log = logging.getLogger("frostbyte")


# ---------------------------------------------------------------------------
# Hardware interface
# ---------------------------------------------------------------------------

class Hardware:
    """Thin wrapper around the acer-wmi sysfs interface."""

    def __init__(self):
        self.sense_path = None
        self.hwmon_dir = None
        self.features = set()
        self.driver_version = None
        self.driver_name = None
        self.detect()

    def detect(self) -> bool:
        """(Re)locate the sysfs interface. Safe to call repeatedly."""
        for cand in SENSE_BASE_CANDIDATES:
            if os.path.isdir(cand):
                self.sense_path = cand
                break
        else:
            self.sense_path = None

        self.features = set()
        self.driver_version = None
        self.driver_name = None
        self.hwmon_dir = None

        if self.sense_path:
            for name in os.listdir(self.sense_path):
                if os.path.isfile(os.path.join(self.sense_path, name)):
                    self.features.add(name)
            self.driver_version = self._read_file(
                os.path.join(self.sense_path, "version"))
            self.driver_name = "acer-wmi-linuwu"
            log.info("sense interface found at %s (features: %s)",
                     self.sense_path, ", ".join(sorted(self.features)))

        for root in HWMON_ROOT_CANDIDATES:
            dirs = glob.glob(os.path.join(root, "hwmon*"))
            if dirs:
                self.hwmon_dir = dirs[0]
                break

        return self.sense_path is not None

    @property
    def available(self) -> bool:
        return self.sense_path is not None

    def refresh(self):
        """Re-detect if the driver was unloaded or reloaded underneath us.

        Returns True if it was.
        """
        if ((self.sense_path and not os.path.isdir(self.sense_path)) or
                (self.hwmon_dir and not os.path.isdir(self.hwmon_dir))):
            log.warning("driver interface changed, detecting it again")
            self.detect()
            return True
        return False

    # -- low level helpers -------------------------------------------------

    @staticmethod
    def _read_file(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read().strip()
        except OSError:
            return None

    @staticmethod
    def _write_file(path, value, quiet=False) -> bool:
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(str(value))
            return True
        except OSError as exc:
            if not quiet:
                log.error("write %s <- %r failed: %s", path, value, exc)
            return False

    def _sense_write(self, attr, value, quiet=False) -> bool:
        if not self.sense_path:
            return False
        return self._write_file(os.path.join(self.sense_path, attr), value,
                                quiet)

    def _sense_read(self, attr):
        if not self.sense_path:
            return None
        return self._read_file(os.path.join(self.sense_path, attr))

    # -- fan control ---------------------------------------------------------

    def set_fan_speed(self, cpu: int, gpu: int, quiet=False) -> bool:
        cpu = max(0, min(100, int(cpu)))
        gpu = max(0, min(100, int(gpu)))
        return self._sense_write("fan_speed", f"{cpu},{gpu}", quiet)

    def get_fan_speed(self):
        raw = self._sense_read("fan_speed")
        if raw and "," in raw:
            try:
                a, b = raw.split(",")[:2]
                return int(a), int(b)
            except ValueError:
                pass
        return None

    # -- sensors -------------------------------------------------------------

    def fan_rpms(self):
        """Return (cpu_rpm, gpu_rpm), each possibly None."""
        cpu = gpu = None
        if self.hwmon_dir and os.path.isdir(self.hwmon_dir):
            for path in sorted(glob.glob(os.path.join(self.hwmon_dir, "fan*_input"))):
                idx = os.path.basename(path)[3]
                label = self._read_file(
                    os.path.join(self.hwmon_dir, f"fan{idx}_label")) or ""
                val = self._read_file(path)
                try:
                    rpm = int(val) if val is not None else None
                except ValueError:
                    rpm = None
                if "cpu" in label.lower() or idx == "1":
                    cpu = rpm if cpu is None else cpu
                elif "gpu" in label.lower() or idx == "2":
                    gpu = rpm if gpu is None else gpu
        return cpu, gpu

    def _driver_temp(self, channel):
        """Temperature from the acer-wmi driver (degC, float or None)."""
        if not self.hwmon_dir:
            return None
        val = self._read_file(
            os.path.join(self.hwmon_dir, f"temp{channel}_input"))
        try:
            temp = int(val) / 1000.0
        except (TypeError, ValueError):
            return None
        return temp if temp > 0 else None      # firmware reports 0 for "none"

    def cpu_temp(self):
        """CPU package temperature (degC, float or None)."""
        for d in glob.glob("/sys/class/hwmon/hwmon*"):
            if self._read_file(os.path.join(d, "name")) in CPU_SENSORS:
                try:
                    return int(self._read_file(
                        os.path.join(d, "temp1_input"))) / 1000.0
                except (TypeError, ValueError):
                    break
        return self._driver_temp(1)

    @staticmethod
    def gpu_asleep() -> bool:
        """True if there is an NVIDIA GPU and it is powered down.

        Reading runtime_status does not wake the card.
        """
        states = []
        for dev in glob.glob("/sys/bus/pci/devices/*"):
            if (Hardware._read_file(os.path.join(dev, "vendor")) == "0x10de" and
                    (Hardware._read_file(os.path.join(dev, "class")) or "")
                    .startswith("0x03")):
                states.append(Hardware._read_file(
                    os.path.join(dev, "power", "runtime_status")))
        return bool(states) and all(st == "suspended" for st in states)

    def gpu_temp(self):
        """GPU temperature (degC, float or None).

        The driver's sensor comes first: every nvidia-smi call wakes the card
        and stops it from powering down.
        """
        temp = self._driver_temp(2)
        if temp is not None:
            return temp
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=temperature.gpu",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=3)
            if out.returncode == 0:
                return float(out.stdout.strip().splitlines()[0])
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            pass
        return None

    # -- platform profile ----------------------------------------------------

    @staticmethod
    def profile_choices():
        raw = Hardware._read_file(PLATFORM_PROFILE_CHOICES)
        return raw.split() if raw else []

    @staticmethod
    def get_profile():
        return Hardware._read_file(PLATFORM_PROFILE)

    @staticmethod
    def set_profile(name) -> bool:
        if name not in Hardware.profile_choices():
            log.warning("refusing unknown platform profile %r", name)
            return False
        ok = Hardware._write_file(PLATFORM_PROFILE, name)
        if ok:
            log.info("platform profile set to %s", name)
        return ok

    # -- misc sense attributes -------------------------------------------------

    def get_setting(self, attr):
        """Value of one of DEVICE_SETTINGS, or None if it can't be read."""
        if attr not in self.features:
            return None
        try:
            return int(self._sense_read(attr))
        except (TypeError, ValueError):
            return None

    def set_setting(self, attr, value: int) -> bool:
        return self._sense_write(attr, value)

    @staticmethod
    def has_keyboard() -> bool:
        return os.path.isdir(KEYBOARD_PATH)

    def set_keyboard(self, lighting) -> bool:
        """Apply a dict from check_lighting()."""
        effect, uses = lighting["effect"], KEYBOARD_EFFECTS[lighting["effect"]]
        if "zones" in uses:
            name, parts = "per_zone_mode", [*lighting["colors"],
                                            lighting["brightness"]]
        else:
            rgb = bytes.fromhex(lighting["colors"][0])
            name, parts = "four_zone_mode", [
                list(KEYBOARD_EFFECTS).index(effect), lighting["speed"],
                lighting["brightness"],
                KEYBOARD_DIRECTIONS.index(lighting["direction"]) + 1
                if "direction" in uses else 0, *rgb]
        return self._write_file(os.path.join(KEYBOARD_PATH, name),
                                ",".join(map(str, parts)))

    @staticmethod
    def profile_manager():
        """Name of a running service that also sets the profile, or None."""
        for name in PROFILE_MANAGERS:
            if os.path.isdir(f"/sys/fs/cgroup/system.slice/{name}.service"):
                return name
        return None

    # -- power source ----------------------------------------------------------

    @staticmethod
    def ac_online():
        for path in glob.glob("/sys/class/power_supply/*/type"):
            if Hardware._read_file(path) == "Mains":
                val = Hardware._read_file(
                    os.path.join(os.path.dirname(path), "online"))
                return val == "1"
        return None


# ---------------------------------------------------------------------------
# Fan curve engine
# ---------------------------------------------------------------------------

def evaluate_curve(points, temp):
    """Linear interpolation over sorted [(temp, pct), ...]."""
    if temp is None or len(points) < 2:
        return None
    pts = sorted(points)
    if temp <= pts[0][0]:
        return pts[0][1]
    if temp >= pts[-1][0]:
        return pts[-1][1]
    for (t0, p0), (t1, p1) in zip(pts, pts[1:]):
        if t0 <= temp <= t1:
            if t1 == t0:
                return p1
            ratio = (temp - t0) / (t1 - t0)
            return round(p0 + ratio * (p1 - p0))
    return pts[-1][1]


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

class CurveError(ValueError):
    """A fan curve that must not be used."""


def check_curve(points):
    """Return [(temp, pct), ...] sorted by temperature, or raise CurveError."""
    pts = []
    for point in points:
        try:
            t, p = point
            t, p = int(float(t)), int(float(p))
        except (TypeError, ValueError, OverflowError):
            raise CurveError(f"not a temp:speed pair: {point!r}") from None
        if not 0 <= t <= 120:
            raise CurveError(f"temperature {t} is outside 0-120")
        if not 0 <= p <= 100:
            raise CurveError(f"fan speed {p} is outside 0-100")
        pts.append((t, p))
    pts.sort()
    if len(pts) < 2:
        raise CurveError("a curve needs at least two points")
    for (t0, p0), (t1, p1) in zip(pts, pts[1:]):
        if t0 == t1:
            raise CurveError(f"two points at {t0} degrees")
        if p1 < p0:
            raise CurveError(
                f"fan speed falls from {p0}% to {p1}% as it gets hotter")
    return pts


def _int_between(lo, hi):
    return lambda raw: max(lo, min(hi, int(raw.strip().rstrip("%"))))


def _mode(raw):
    if raw.strip().lower() not in ALL_MODES:
        raise ValueError(f"unknown mode {raw!r}")
    return raw.strip().lower()


def _update_mode(raw):
    if raw.strip().lower() not in UPDATE_MODES:
        raise ValueError(f"unknown update mode {raw!r}")
    return raw.strip().lower()


def _bool(raw):
    return configparser.ConfigParser.BOOLEAN_STATES[raw.strip().lower()]


def _curve(raw):
    return check_curve([c.split(":") for c in raw.split(",") if c.strip()])


def _curve_text(points):
    return ",".join(f"{t}:{p}" for t, p in points)


def _lighting(raw):
    if not raw.strip():
        return None
    effect, brightness, speed, direction, *colors = (
        x.strip() for x in raw.split(","))
    return check_lighting(effect, brightness, speed, direction, colors)


def _lighting_text(light):
    return "" if light is None else ", ".join(
        [light["effect"], str(light["brightness"]), str(light["speed"]),
         light["direction"], *light["colors"]])


class Config:
    """Settings in CONFIG_PATH, which the user may also edit by hand.

    Loading never fails: a bad value is logged and its default used, because
    a daemon that won't start can't protect the machine. Saving rewrites only
    the settings changed through the daemon, so comments, other sections and
    hand edits made since startup survive.
    """

    # section, key, attribute, parse, format
    FIELDS = (
        ("fans", "mode", "mode", _mode, str),
        ("fans", "manual_cpu", "manual_cpu", _int_between(0, 100), str),
        ("fans", "manual_gpu", "manual_gpu", _int_between(0, 100), str),
        ("curves", "cpu", "cpu_curve", _curve, _curve_text),
        ("curves", "gpu", "gpu_curve", _curve, _curve_text),
        ("profiles", "ac", "profile_ac", str.strip, str),
        ("profiles", "battery", "profile_battery", str.strip, str),
        ("profiles", "follow_power_source", "follow_power_source", _bool,
         lambda v: "true" if v else "false"),
        ("safety", "cpu_crit", "cpu_crit", _int_between(85, 105), str),
        ("safety", "gpu_crit", "gpu_crit", _int_between(75, 100), str),
        ("keyboard", "lighting", "lighting", _lighting, _lighting_text),
        ("updates", "mode", "update_mode", _update_mode, str),
    )

    def __init__(self):
        self.mode = MODE_AUTO
        self.manual_cpu = 50
        self.manual_gpu = 50
        self.cpu_curve = list(DEFAULT_CPU_CURVE)
        self.gpu_curve = list(DEFAULT_GPU_CURVE)
        self.profile_ac = "balanced"
        self.profile_battery = "balanced"
        self.follow_power_source = True
        self.cpu_crit = CPU_TEMP_CRIT
        self.gpu_crit = GPU_TEMP_CRIT
        self.lighting = None            # None: leave the keyboard alone
        self.update_mode = UPDATE_MANUAL
        self._stored = self._values()

    def _values(self):
        return {(sec, key): fmt(getattr(self, attr))
                for sec, key, attr, _parse, fmt in self.FIELDS}

    @staticmethod
    def _read():
        """Return (text, parser); parser is None if the text is unusable."""
        with open(CONFIG_PATH, encoding="utf-8") as fh:
            text = fh.read()
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read_string(text)
        except configparser.Error as exc:
            log.error("cannot parse %s: %s", CONFIG_PATH, exc)
            return text, None
        return text, parser

    @classmethod
    def load(cls):
        cfg = cls()
        try:
            _text, parser = cls._read()
        except FileNotFoundError:
            return cfg
        except (OSError, UnicodeDecodeError) as exc:
            log.error("cannot read %s: %s (using defaults)", CONFIG_PATH, exc)
            return cfg
        if parser is None:
            return cfg
        for sec, key, attr, parse, _fmt in cls.FIELDS:
            if not parser.has_option(sec, key):
                continue
            raw = parser.get(sec, key)
            try:
                setattr(cfg, attr, parse(raw))
            except (ValueError, KeyError) as exc:
                log.error("config [%s] %s = %s ignored, using %s: %s", sec,
                          key, raw, _fmt(getattr(cfg, attr)), exc)
        cfg._stored = cfg._values()
        return cfg

    @staticmethod
    def _edit(text, changes):
        """Set {(section, key): value} in INI text, touching nothing else."""
        lines, left, section, header = text.splitlines(), dict(changes), None, {}
        for i, line in enumerate(lines):
            head = re.match(r"\[([^]]+)\]", line)
            if head:
                section = head.group(1)
                header[section] = i
                continue
            option = re.match(r"([^\s#;=:][^=:]*?)(\s*[=:]\s*)", line)
            if option:
                where = (section, option.group(1).lower())
                if where in changes:
                    lines[i] = option.group(1) + option.group(2) + changes[where]
                    left.pop(where, None)
        missing = {}
        for (sec, key), value in left.items():
            missing.setdefault(sec, []).append(f"{key} = {value}")
        for sec in sorted((x for x in missing if x in header),
                          key=header.get, reverse=True):
            lines[header[sec] + 1:header[sec] + 1] = missing[sec]
        for sec, new in missing.items():
            if sec not in header:
                lines += ([""] if lines else []) + [f"[{sec}]"] + new
        return "\n".join(lines) + "\n"

    def save(self) -> bool:
        """Write settings changed since the last load or save."""
        values = self._values()
        changes = {k: v for k, v in values.items() if v != self._stored[k]}
        tmp = None
        try:
            try:
                text, parser = self._read()
            except FileNotFoundError:
                text, parser, changes = "", True, values
            if not changes:
                return True
            if parser is None:       # unusable file: keep a copy, start fresh
                os.replace(CONFIG_PATH, CONFIG_PATH + ".broken")
                log.error("kept the unreadable config as %s.broken", CONFIG_PATH)
                text, changes = "", values
            folder = os.path.dirname(CONFIG_PATH)
            os.makedirs(folder, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=folder, prefix=".frostbyte.conf.")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(self._edit(text, changes))
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o644)
            os.replace(tmp, CONFIG_PATH)
        except (OSError, UnicodeDecodeError) as exc:
            log.error("cannot save %s: %s", CONFIG_PATH, exc)
            if tmp and os.path.exists(tmp):
                os.unlink(tmp)
            return False
        self._stored = values
        return True


# ---------------------------------------------------------------------------
# Daemon
# ---------------------------------------------------------------------------

def may_control(uid):
    """True if this user may change settings (see ADMIN_GROUPS)."""
    if uid == 0:
        return True
    try:        # logind keeps the seats a user is logged in at here
        with open(os.path.join(LOGIND_USERS, str(uid)), encoding="utf-8") as fh:
            if re.search(r"^SEATS=\S", fh.read(), re.M):
                return True
    except OSError:
        pass
    try:
        user = pwd.getpwuid(uid)
        groups = os.getgrouplist(user.pw_name, user.pw_gid)
    except (KeyError, OSError):
        return False
    for name in ADMIN_GROUPS:
        try:
            if grp.getgrnam(name).gr_gid in groups:
                return True
        except KeyError:
            pass
    return False


class FrostByteDaemon:
    def __init__(self):
        self.hw = Hardware()
        self.config = Config.load()
        self.mode = self.config.mode
        # Guards mode, config and fan state. Reentrant because the signal
        # handler runs on the main thread, possibly in the middle of tick().
        self.lock = threading.RLock()
        self.running = True
        self.safety_override = False
        self._crit_streak = 0           # consecutive polls above crit temps
        self._cool_streak = 0           # consecutive cool polls in override
        self.temps = {"cpu": None, "gpu": None}     # readings of the last poll
        self.gpu_asleep = False
        self._seen = set()              # sensors that have worked at least once
        self._missing = {"cpu": 0, "gpu": 0}    # polls since the last reading
        self.last_applied = None        # last (cpu,gpu) written successfully
        self.fan_error = False          # the last fan write failed
        self._since_write = 0           # polls since the last fan write
        self._sleep_offset = self._suspended_seconds()
        self._curve_temps = {}          # temperature each fan's curve acts on
        self.last_ac = None             # last observed AC state
        self._profile = None            # last profile seen or set
        self._settle_until = 0.0        # see SETTLE_SECONDS
        self._lighting_due = True       # firmware forgets it; write it again
        self._device = dict.fromkeys(DEVICE_SETTINGS)   # cached values
        self._device_read = None        # when, or None if out of date
        self.server_sock = None
        self._retry_counter = 0

    # -- fan control ----------------------------------------------------------

    @staticmethod
    def _suspended_seconds():
        """Total time this boot spent suspended."""
        return (time.clock_gettime(time.CLOCK_BOOTTIME) -
                time.clock_gettime(time.CLOCK_MONOTONIC))

    def _apply_fans(self, cpu, gpu, force=False):
        """Write a fan setting; a failure is retried by the next tick()."""
        want = (cpu, gpu)
        if want == self.last_applied and not force:
            return True
        self._since_write = 0
        if self.hw.set_fan_speed(cpu, gpu, quiet=self.fan_error):
            if want != self.last_applied:
                # Curves follow the temperature; don't fill the log with it.
                routine = self.mode == MODE_CURVE and not self.safety_override
                log.log(logging.DEBUG if routine else logging.INFO,
                        "fan_speed set to %d,%d", cpu, gpu)
            self.last_applied, self.fan_error = want, False
            return True
        self.last_applied, self.fan_error = None, True
        return False

    def _sensor_lost(self, which):
        return (which in self._seen and
                self._missing[which] >= SENSOR_LOST_TICKS)

    def _fan_target(self, which):
        """Speed for one fan in manual or curve mode (0 = firmware)."""
        # Without a temperature the override can't protect this fan's chip, so
        # let the firmware, which has its own sensors, run the fan.
        if self._sensor_lost(which):
            return 0
        if self.mode == MODE_MANUAL:
            return self._usable(getattr(self.config, f"manual_{which}"))
        curve = getattr(self.config, f"{which}_curve")
        temp = self.temps[which]
        if temp is not None:
            # Speed up at once, but slow down only after real cooling, so a
            # reading that wobbles by a degree doesn't move the fan.
            acting = self._curve_temps.get(which)
            if acting is None or not acting - CURVE_FALL_HYST < temp <= acting:
                self._curve_temps[which] = acting = temp
            return self._usable(evaluate_curve(curve, acting))
        if which == "gpu" and self.gpu_asleep:
            self._curve_temps.pop(which, None)
            return self._usable(min(curve)[1])
        if which in self._seen and self.last_applied:   # brief gap: hold
            return self.last_applied[0 if which == "cpu" else 1]
        return 0

    @staticmethod
    def _usable(pct):
        return pct if pct >= MIN_FAN_PCT else 0

    def apply_mode(self, force=False):
        """Push the setting for the current mode to the hardware."""
        if not self.hw.available or "fan_speed" not in self.hw.features:
            return False
        if self.safety_override or self.mode == MODE_MAX:
            want = (100, 100)
        elif self.mode == MODE_AUTO:
            want = (0, 0)
        else:
            want = (self._fan_target("cpu"), self._fan_target("gpu"))
        return self._apply_fans(*want, force=force)

    def _resumed(self):
        """True once after each suspend."""
        asleep = self._suspended_seconds()
        if asleep - self._sleep_offset <= 1:
            return False
        self._sleep_offset = asleep
        log.info("resumed from suspend, applying the fan setting again")
        self._settle()
        self._lighting_due = True
        return True

    def _setting_in_doubt(self):
        """True if the fans may no longer have the setting we last wrote.

        The driver can't read it back from the firmware on every model, so
        besides checking what can be seen, rewrite it now and then.
        """
        if self.safety_override:
            return True
        if self.last_applied and self.hw.get_fan_speed() != self.last_applied:
            log.warning("fan setting was changed elsewhere, applying it again")
            return True
        return self.mode != MODE_AUTO and self._since_write >= REASSERT_TICKS

    # -- main loop --------------------------------------------------------------

    def _read_sensors(self):
        asleep = self.hw.gpu_asleep()
        temps = {"cpu": self.hw.cpu_temp(),
                 "gpu": None if asleep else self.hw.gpu_temp()}
        return temps, asleep

    def _note_sensors(self, temps, asleep):
        self.temps, self.gpu_asleep = temps, asleep
        for which, temp in temps.items():
            if temp is not None or (which == "gpu" and asleep):
                if self._sensor_lost(which):
                    log.info("%s temperature is back", which)
                self._missing[which] = 0
                if temp is not None:
                    self._seen.add(which)
                continue
            self._missing[which] += 1
            if which in self._seen and \
                    self._missing[which] == SENSOR_LOST_TICKS:
                log.error("%s temperature lost, returning its fan to the "
                          "firmware", which)

    def _check_safety(self):
        # Never let the machine cook because of a userspace bug. Requires
        # SUSTAINED heat (CRIT_SUSTAIN_TICKS polls) so brief turbo transients
        # don't slam the fans - the CPU's own thermal throttling safely
        # absorbs those 1-2s spikes.
        limits = {"cpu": self.config.cpu_crit, "gpu": self.config.gpu_crit}
        # A sensor that worked before and gives nothing now is unknown: it
        # neither ends a hot streak nor counts as cool.
        unknown = [w for w in limits
                   if w in self._seen and self._missing[w] > 0]
        if any(self.temps[w] is not None and self.temps[w] >= limits[w]
               for w in limits):
            self._crit_streak += 1
        elif not unknown:
            self._crit_streak = 0
        if not self.safety_override:
            if self._crit_streak >= CRIT_SUSTAIN_TICKS:
                self.safety_override = True
                self._cool_streak = 0
                log.warning("SAFETY OVERRIDE: cpu=%s gpu=%s sustained %d polls "
                            "- forcing fans to 100%%", self.temps["cpu"],
                            self.temps["gpu"], self._crit_streak)
            return
        # Temperatures jump around: one cool reading doesn't mean it's over.
        cool = not unknown and all(
            self.temps[w] is None or
            self.temps[w] < limits[w] - CRIT_RELEASE_HYST for w in limits)
        self._cool_streak = self._cool_streak + 1 if cool else 0
        if self._cool_streak >= CRIT_COOL_TICKS:
            self.safety_override = False
            self._crit_streak = 0
            log.info("temperatures back to safe levels, releasing override")

    def tick(self):
        reloaded = self.hw.refresh()
        temps, asleep = self._read_sensors()    # may be slow: not under lock
        with self.lock:
            self._note_sensors(temps, asleep)
            self._check_safety()
            if not self.hw.available:
                self._retry_counter += 1
                if self._retry_counter % 5 == 1:
                    log.warning(
                        "acer-wmi sense interface missing, retrying detection")
                self.last_applied = None
                if not self.hw.detect():
                    return
                reloaded = True
            if reloaded:
                self._lighting_due = True
                self._device_read = None
                self._settle()
            self._since_write += 1
            resumed = self._resumed()
            self.apply_mode(force=resumed or self._setting_in_doubt())
            self._follow_power()
            self._restore_lighting()

    def _restore_lighting(self):
        if self._lighting_due:
            self._lighting_due = False
            if self.config.lighting and self.hw.has_keyboard():
                self.hw.set_keyboard(self.config.lighting)

    # -- thermal profile ----------------------------------------------------------

    def _settle(self, seconds=SETTLE_SECONDS):
        self._settle_until = max(self._settle_until,
                                 time.monotonic() + seconds)

    def _follow_power(self):
        """Apply the profile remembered for the power source, and remember
        one chosen elsewhere: the mode key, the desktop's power menu."""
        ac = self.hw.ac_online()
        if ac is not None and ac != self.last_ac:
            self.last_ac = ac
            self._settle()
            if not ac:
                self._stop_calibration()
            self._apply_profile()
            return
        now = self.hw.get_profile()
        if now is None or now == self._profile:
            return
        chosen = self._profile is not None and \
            time.monotonic() >= self._settle_until
        self._profile = now
        if chosen and now in self.hw.profile_choices():
            log.info("profile changed to %s outside FrostByte", now)
            self._remember_profile(now)

    def _apply_profile(self):
        if self.config.follow_power_source and self.last_ac is not None:
            want = (self.config.profile_ac if self.last_ac
                    else self.config.profile_battery)
            if want and want in self.hw.profile_choices():
                self.hw.set_profile(want)
        self._profile = self.hw.get_profile()

    def _remember_profile(self, profile):
        ac = self.hw.ac_online()
        if ac is True:
            self.config.profile_ac = profile
        elif ac is False:
            self.config.profile_battery = profile
        self.config.save()

    # -- laptop settings ------------------------------------------------------------

    def _stop_calibration(self):
        """Calibration drains the battery, so it must not run without AC."""
        if self.hw.get_setting("battery_calibration"):
            log.warning("charger unplugged, stopping battery calibration")
            self.hw.set_setting("battery_calibration", 0)
            self._device_read = None

    def _device_settings(self):
        now = time.monotonic()
        if self._device_read is None or \
                now - self._device_read > DEVICE_CACHE_SECONDS:
            # Marked first: a change made while reading must not be hidden.
            self._device_read = now
            self._device = {name: self.hw.get_setting(name)
                            for name in DEVICE_SETTINGS}
        return self._device

    def _set_device(self, name, value):
        if name not in DEVICE_SETTINGS:
            return {"ok": False, "error": f"unknown setting {name!r}"}
        if name not in self.hw.features:
            return {"ok": False, "error": f"{name} unsupported"}
        if value not in DEVICE_SETTINGS[name]:
            return {"ok": False, "error": f"bad value for {name}: {value!r}"}
        if name == "battery_calibration" and value and \
                self.hw.ac_online() is not True:
            return {"ok": False,
                    "error": "plug in the charger before calibrating"}
        ok = self.hw.set_setting(name, int(value))
        self._device_read = None
        return {"ok": True} if ok else \
            {"ok": False, "error": f"the driver refused to change {name}"}

    # -- status ------------------------------------------------------------------

    def status(self):
        cpu_rpm, gpu_rpm = self.hw.fan_rpms()
        setting = self.hw.get_fan_speed() or [None, None]
        device = self._device_settings()

        def flag(name):
            return None if device[name] is None else bool(device[name])

        return {
            "daemon_version": FROSTBYTE_VERSION,
            "driver_present": self.hw.available,
            "driver_name": self.hw.driver_name,
            "driver_version": self.hw.driver_version,
            "sense_path": self.hw.sense_path,
            "features": sorted(self.hw.features),
            "cpu_temp": self.temps["cpu"],      # at most one poll old
            "gpu_temp": self.temps["gpu"],
            "gpu_asleep": self.gpu_asleep,
            "sensors_lost": [w for w in self.temps if self._sensor_lost(w)],
            "fan_error": self.fan_error,
            "cpu_rpm": cpu_rpm,
            "gpu_rpm": gpu_rpm,
            "fan_setting": setting,
            "mode": self.mode,
            "safety_override": self.safety_override,
            "profile": self.hw.get_profile(),
            "profile_choices": self.hw.profile_choices(),
            "ac_online": self.hw.ac_online(),
            "profile_manager": self.hw.profile_manager(),
            "usb_charging": device["usb_charging"],
            **{name: flag(name) for name in DEVICE_SETTINGS
               if name != "usb_charging"},
            "keyboard": self.hw.has_keyboard(),
            "update": self._update_state(),
            "config": {
                "manual_cpu": self.config.manual_cpu,
                "manual_gpu": self.config.manual_gpu,
                "cpu_curve": [list(p) for p in self.config.cpu_curve],
                "gpu_curve": [list(p) for p in self.config.gpu_curve],
                "profile_ac": self.config.profile_ac,
                "profile_battery": self.config.profile_battery,
                "follow_power_source": self.config.follow_power_source,
                "cpu_crit": self.config.cpu_crit,
                "gpu_crit": self.config.gpu_crit,
                "lighting": self.config.lighting,
                "update_mode": self.config.update_mode,
            },
        }

    @staticmethod
    def _update_state():
        found = read_update_state()
        if found["state"] in ("available", "error") and \
                found.get("version") == FROSTBYTE_VERSION:
            return {"state": "idle"}        # installed some other way since
        return found

    @staticmethod
    def _start_update(action):
        """Run the updater in its own service; see update/frostbyte-update.py."""
        if read_update_state()["state"] in UPDATE_BUSY:
            return {"ok": False, "error": "an update is already in progress"}
        write_update_state("checking")
        try:
            subprocess.run(["systemctl", "start", "--no-block",
                            f"frostbyte-update@{action}.service"],
                           check=True, capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            log.error("cannot start the updater: %s", exc)
            write_update_state("error", error="couldn't start the updater")
            return {"ok": False, "error": "couldn't start the updater"}
        return {"ok": True}

    # -- command dispatch ----------------------------------------------------------

    def _apply_and_save(self):
        """Carry out a user's fan choice. An active override stays in charge."""
        applied = self.apply_mode(force=True)
        return {"ok": True, "mode": self.mode, "applied": applied,
                "safety_override": self.safety_override,
                "saved": self.config.save()}

    def dispatch(self, req, uid=0):
        if not isinstance(req, dict):
            return {"ok": False, "error": "request must be a JSON object"}
        cmd = req.get("cmd")
        if cmd not in READ_ONLY_COMMANDS and not may_control(uid):
            log.warning("refused %r from user id %s", cmd, uid)
            return {"ok": False, "error": "not allowed: log in at the laptop "
                    "itself, or use an administrator account"}
        if cmd == "ping":
            return {"ok": True, "version": FROSTBYTE_VERSION}
        if cmd == "get_status":
            return {"ok": True, "status": self.status()}

        with self.lock:
            if cmd == "set_mode":
                mode = str(req.get("mode", "")).lower()
                if mode not in ALL_MODES:
                    return {"ok": False, "error": f"bad mode {mode!r}"}
                self.mode = mode
                self.config.mode = mode
                self._curve_temps.clear()
                return self._apply_and_save()

            if cmd == "set_fans":
                try:
                    cpu = int(req["cpu"])
                    gpu = int(req["gpu"])
                except (KeyError, TypeError, ValueError):
                    return {"ok": False, "error": "need integer cpu and gpu (0-100)"}
                if not (0 <= cpu <= 100 and 0 <= gpu <= 100):
                    return {"ok": False, "error": "fan speeds must be 0-100"}
                self.mode = MODE_MANUAL
                self.config.mode = MODE_MANUAL
                self.config.manual_cpu = cpu
                self.config.manual_gpu = gpu
                return self._apply_and_save()

            if cmd == "set_profile":
                profile = str(req.get("profile", "")).strip()
                if not self.hw.set_profile(profile):
                    return {"ok": False, "error": f"profile {profile!r} rejected"}
                self._profile = self.hw.get_profile()
                self._settle(5)     # the desktop may react to this change
                self._remember_profile(profile)
                return {"ok": True}

            if cmd == "set_device":
                return self._set_device(str(req.get("name")), req.get("value"))

            if cmd == "set_limiter":            # kept for older clients
                return self._set_device("battery_limiter",
                                        bool(req.get("enabled")))

            if cmd == "set_backlight_timeout":  # kept for older clients
                return self._set_device("backlight_timeout",
                                        bool(req.get("enabled")))

            if cmd == "set_keyboard":
                if not self.hw.has_keyboard():
                    return {"ok": False, "error": "this keyboard has no "
                            "color zones the driver knows"}
                given = {k: req[k] for k in ("effect", "brightness", "speed",
                                             "direction", "colors") if k in req}
                try:
                    light = check_lighting(**{"effect": None, **given})
                except ValueError as exc:
                    return {"ok": False, "error": str(exc)}
                if not self.hw.set_keyboard(light):
                    return {"ok": False,
                            "error": "the driver refused the lighting"}
                self.config.lighting = light
                return {"ok": True, "saved": self.config.save()}

            if cmd == "set_update_mode":
                mode = str(req.get("mode", "")).lower()
                if mode not in UPDATE_MODES:
                    return {"ok": False, "error": f"bad update mode {mode!r}"}
                self.config.update_mode = mode
                if not self.config.save():      # the updater reads the file
                    return {"ok": False, "error": "couldn't save the setting"}
                if mode == UPDATE_AUTO and \
                        read_update_state()["state"] not in UPDATE_BUSY:
                    return self._start_update("auto")
                return {"ok": True}

            if cmd in ("check_update", "install_update"):
                if self.config.update_mode == UPDATE_OFF:
                    return {"ok": False, "error": "updates are turned off"}
                return self._start_update(cmd.split("_")[0])

            if cmd == "set_follow_power":
                self.config.follow_power_source = bool(req.get("enabled"))
                self.last_ac = self.hw.ac_online()
                self._settle(5)
                self._apply_profile()
                self.config.save()
                return {"ok": True}

            if cmd == "set_crit":
                try:
                    cpu = int(req.get("cpu"))
                    gpu = int(req.get("gpu"))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "need integer cpu/gpu"}
                if not (85 <= cpu <= 105) or not (75 <= gpu <= 100):
                    return {"ok": False,
                            "error": "range: cpu 85-105, gpu 75-100"}
                self.config.cpu_crit = cpu
                self.config.gpu_crit = gpu
                self.config.save()
                return {"ok": True}

            if cmd == "set_curve":
                which = str(req.get("which", "")).lower()
                points = req.get("points")
                if which not in ("cpu", "gpu") or not isinstance(points, list):
                    return {"ok": False, "error": "need which=cpu|gpu and points"}
                try:
                    parsed = check_curve(points)
                except CurveError as exc:
                    return {"ok": False, "error": f"curve rejected: {exc}"}
                if which == "cpu":
                    self.config.cpu_curve = parsed
                else:
                    self.config.gpu_curve = parsed
                self.config.save()
                return {"ok": True}

            if cmd == "save_config":
                self.config.save()
                return {"ok": True}

        return {"ok": False, "error": f"unknown command {cmd!r}"}

    # -- socket server ---------------------------------------------------------

    def _client_thread(self, conn):
        try:
            conn.settimeout(5)
            data = b""
            while b"\n" not in data and len(data) < 65536:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                data += chunk
            req = json.loads(data.decode().strip() or "{}")
            _pid, uid, _gid = struct.unpack("3i", conn.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
            reply = self.dispatch(req, uid)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            reply = {"ok": False, "error": f"bad request: {exc}"}
        except Exception as exc:  # never let a client crash the daemon
            log.exception("dispatch error")
            reply = {"ok": False, "error": f"internal error: {exc}"}
        try:
            conn.sendall((json.dumps(reply) + "\n").encode())
        except OSError:
            pass
        finally:
            conn.close()

    def serve(self):
        if os.path.exists(SOCKET_PATH):
            os.unlink(SOCKET_PATH)
        self.server_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server_sock.bind(SOCKET_PATH)
        os.chmod(SOCKET_PATH, 0o666)     # anyone may ask; see may_control()
        self.server_sock.listen(8)
        log.info("listening on %s", SOCKET_PATH)
        while self.running:
            try:
                conn, _ = self.server_sock.accept()
            except OSError:
                break
            threading.Thread(target=self._client_thread, args=(conn,),
                             daemon=True).start()

    # -- lifecycle ------------------------------------------------------------

    def shutdown(self, *_):
        log.info("shutting down - returning fans to automatic control")
        self.running = False
        # Held until exit so no client can set the fans again after this.
        # Settings are saved when they change, so there is nothing to save
        # here - doing so would overwrite edits made to the file by hand.
        self.lock.acquire(timeout=3)
        try:
            if self.hw.available:
                self.hw.set_fan_speed(0, 0)
        except Exception:
            log.exception("error during shutdown")
        if self.server_sock:
            try:
                self.server_sock.close()
            except OSError:
                pass
        if os.path.exists(SOCKET_PATH):
            try:
                os.unlink(SOCKET_PATH)
            except OSError:
                pass
        os._exit(0)

    def run(self):
        signal.signal(signal.SIGTERM, self.shutdown)
        signal.signal(signal.SIGINT, self.shutdown)
        server = threading.Thread(target=self.serve, daemon=True)
        server.start()
        log.info("FrostByte daemon %s started (mode=%s)",
                 FROSTBYTE_VERSION, self.mode)
        while self.running:
            try:
                self.tick()
            except Exception:
                log.exception("tick error")
            time.sleep(TICK_SECONDS)


def main():
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    handlers = [logging.StreamHandler()]
    try:
        handlers.append(logging.handlers.RotatingFileHandler(
            LOG_PATH, maxBytes=1_000_000, backupCount=2))
    except OSError:
        pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
    )
    if os.geteuid() != 0:
        log.error("frostbyte-daemon must run as root")
        sys.exit(1)
    FrostByteDaemon().run()


if __name__ == "__main__":
    main()
