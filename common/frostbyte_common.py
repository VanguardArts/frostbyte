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
"""Shared constants and the Unix-socket client used by frostctl and the GUI."""

import configparser
import json
import os
import socket
import sys
import tempfile
import time

FROSTBYTE_VERSION = "1.9.0"

SOCKET_PATH = "/run/frostbyte.sock"
CONFIG_PATH = "/etc/frostbyte/frostbyte.conf"
LOG_PATH = "/var/log/frostbyte.log"
UPDATE_STATE_PATH = "/run/frostbyte-update.json"

RELEASES_URL = "https://github.com/VanguardArts/frostbyte/releases"

# Fan control modes
MODE_AUTO = "auto"        # firmware (EC) controls the fans
MODE_MANUAL = "manual"    # fixed percentages chosen by the user
MODE_MAX = "max"          # firmware turbo / maximum speed
MODE_CURVE = "curve"      # daemon applies the user-defined curves

ALL_MODES = (MODE_AUTO, MODE_MANUAL, MODE_MAX, MODE_CURVE)

# Updates: install them automatically, only when asked, or never look.
UPDATE_AUTO, UPDATE_MANUAL, UPDATE_OFF = "auto", "manual", "off"
UPDATE_MODES = (UPDATE_AUTO, UPDATE_MANUAL, UPDATE_OFF)
UPDATE_BUSY = ("checking", "downloading", "installing")     # states in progress

# Slower than this the fans barely turn, so FrostByte never asks for it:
# anything below hands the fan to the firmware, like 0 does.
MIN_FAN_PCT = 20

# Laptop settings the driver may offer, and the values each one takes.
DEVICE_SETTINGS = {
    "battery_limiter": (0, 1),
    "battery_calibration": (0, 1),
    "usb_charging": (0, 10, 20, 30),    # stop below this battery %, 0 = off
    "backlight_timeout": (0, 1),
    "lcd_override": (0, 1),
    "boot_animation_sound": (0, 1),
}

# Keyboard lighting effects, in the driver's numbering, and what each uses.
KEYBOARD_EFFECTS = {
    "static": ("zones",),
    "breathing": ("color",),
    "neon": ("speed",),
    "wave": ("speed", "direction"),
    "shifting": ("speed", "direction", "color"),
    "zoom": ("speed", "color"),
    "meteor": ("speed", "color"),
    "twinkling": ("speed", "color"),
}
KEYBOARD_DIRECTIONS = ("left", "right")     # towards; driver values 1 and 2


def read_update_mode() -> str:
    """The user's choice in CONFIG_PATH. Anything unclear means "manual"."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(CONFIG_PATH, encoding="utf-8")
        mode = parser.get("updates", "mode", fallback=UPDATE_MANUAL)
    except (configparser.Error, OSError, UnicodeDecodeError):
        return UPDATE_MANUAL
    mode = mode.strip().lower()
    return mode if mode in UPDATE_MODES else UPDATE_MANUAL


def write_update_state(state, **details):
    """Publish the updater's progress. Root only."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(UPDATE_STATE_PATH),
                               prefix=".frostbyte-update.")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"state": state, "time": time.time(), **details}, fh)
    os.chmod(tmp, 0o644)
    os.replace(tmp, UPDATE_STATE_PATH)


def read_update_state() -> dict:
    try:
        with open(UPDATE_STATE_PATH, encoding="utf-8") as fh:
            found = json.load(fh)
        if found["state"] in UPDATE_BUSY and time.time() - found["time"] > 1800:
            return {"state": "error", "error": "the update stopped halfway"}
        return found
    except (OSError, ValueError, KeyError, TypeError):
        return {"state": "idle"}


def check_lighting(effect, brightness=100, speed=5, direction="right",
                   colors=("ffffff",)):
    """Return validated keyboard lighting as a dict, or raise ValueError."""
    if not isinstance(effect, str) or effect not in KEYBOARD_EFFECTS:
        raise ValueError(f"unknown effect {effect!r}")
    try:
        brightness, speed = int(brightness), int(speed)
    except (TypeError, ValueError):
        raise ValueError("brightness and speed must be numbers") from None
    if not 0 <= brightness <= 100:
        raise ValueError("brightness must be 0-100")
    if not 0 <= speed <= 9:
        raise ValueError("speed must be 0-9")
    if direction not in KEYBOARD_DIRECTIONS:
        raise ValueError("direction must be left or right")
    if not isinstance(colors, (list, tuple)) or len(colors) not in (1, 4):
        raise ValueError("give one color, or four from left to right")
    colors = [str(c).strip().lstrip("#").lower() for c in colors]
    for c in colors:
        if len(c) != 6 or set(c) - set("0123456789abcdef"):
            raise ValueError(f"{c!r} is not a color like ff8800")
    return {"effect": effect, "brightness": brightness, "speed": speed,
            "direction": direction,
            "colors": colors * 4 if len(colors) == 1 else colors}


class DaemonError(Exception):
    """Raised when the daemon is unreachable or returns an error."""


def request(payload: dict, timeout: float = 5.0) -> dict:
    """Send one JSON request to the daemon and return its reply dict.

    Raises DaemonError on any failure.
    """
    if not os.path.exists(SOCKET_PATH):
        raise DaemonError(
            f"daemon socket {SOCKET_PATH} not found - is frostbyte-daemon running?"
        )
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(SOCKET_PATH)
            sock.sendall((json.dumps(payload) + "\n").encode())
            chunks = []
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                chunks.append(data)
                if b"\n" in data:
                    break
    except (OSError, socket.timeout) as exc:
        raise DaemonError(f"cannot reach daemon: {exc}") from exc

    raw = b"".join(chunks).strip()
    if not raw:
        raise DaemonError("empty reply from daemon")
    try:
        reply = json.loads(raw.decode())
    except json.JSONDecodeError as exc:
        raise DaemonError(f"garbled reply from daemon: {raw[:120]!r}") from exc

    if not reply.get("ok", False):
        raise DaemonError(reply.get("error", "unknown daemon error"))
    return reply


def get_status(timeout: float = 5.0) -> dict:
    return request({"cmd": "get_status"}, timeout)["status"]


def daemon_available() -> bool:
    try:
        request({"cmd": "ping"}, timeout=1.5)
        return True
    except DaemonError:
        return False


def install_dir() -> str:
    """Directory holding the FrostByte code (works both installed and in-tree)."""
    return os.path.dirname(os.path.abspath(sys.argv[0]))
