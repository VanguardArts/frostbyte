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
"""frostctl - command line interface to the FrostByte daemon."""

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import frostbyte_common as fb  # noqa: E402


# command: (driver setting, description)
SWITCHES = {
    "limiter": ("battery_limiter", "Stop charging at 80%"),
    "light-timeout": ("backlight_timeout", "Keyboard light off when idle"),
    "lcd-overdrive": ("lcd_override", "Faster screen response (overdrive)"),
    "boot-sound": ("boot_animation_sound", "Boot animation and sound"),
}


def fmt_temp(t):
    return "--.-" if t is None else f"{t:5.1f}"


def fmt_rpm(r):
    return "----" if r is None else f"{r:4d}"


def cmd_status(_args):
    s = fb.get_status()
    print(f"FrostByte {s['daemon_version']}  |  driver: "
          f"{s['driver_name'] or 'MISSING'} "
          f"({s['driver_version'] or 'not loaded'})")
    if not s["driver_present"]:
        print("!! acer-wmi sense interface not found - run install.sh "
              "or check `dkms status`")
    print(f"Mode: {s['mode']}   Profile: {s['profile']}   "
          f"Power: {'AC' if s['ac_online'] else 'Battery' if s['ac_online'] is False else '?'}")
    if s["safety_override"]:
        print("!! SAFETY OVERRIDE ACTIVE (temperature critical, fans forced 100%)")
    if s.get("fan_error"):
        print("!! the driver is refusing fan changes - the daemon keeps retrying")
    for which in s.get("sensors_lost", ()):
        print(f"!! no {which.upper()} temperature - firmware controls that fan")
    if s.get("gpu_asleep"):
        print("GPU is powered down")
    cpu, gpu = s["fan_setting"]
    print(f"CPU fan: {fmt_temp(s['cpu_temp'])} C  {fmt_rpm(s['cpu_rpm'])} RPM"
          f"  set: {'AUTO' if cpu == 0 else cpu}")
    print(f"GPU fan: {fmt_temp(s['gpu_temp'])} C  {fmt_rpm(s['gpu_rpm'])} RPM"
          f"  set: {'AUTO' if gpu == 0 else gpu}")
    if s.get("battery_limiter") is not None:
        print(f"Battery limiter (80%): {'ON' if s['battery_limiter'] else 'OFF'}")
    if s.get("battery_calibration"):
        print("Battery calibration is RUNNING - keep the charger plugged in")


def wait_for_update():
    """Follow the updater until it is done; returns its final state."""
    shown = None
    while True:
        try:
            s = fb.get_status()["update"]
        except fb.DaemonError:          # restarting as part of the update
            time.sleep(1)
            continue
        if s["state"] not in fb.UPDATE_BUSY:
            return s
        if s["state"] != shown:
            shown = s["state"]
            print(shown.capitalize() + "...", flush=True)
        time.sleep(.5)


def cmd_update(args):
    if args.mode:
        fb.request({"cmd": "set_update_mode", "mode": args.mode})
        print({"auto": "Updates install by themselves",
               "manual": "Updates are only checked for when you ask",
               "off": "Updates are turned off"}[args.mode])
        return
    fb.request({"cmd": f"{args.action}_update"})
    s = wait_for_update()
    if s["state"] == "error":
        raise fb.DaemonError(s["error"])
    if s["state"] == "updated":
        print(f"Updated to FrostByte {s['version']}")
    elif s["state"] == "available":
        print(f"FrostByte {s['version']} is available\n\n{s['notes']}\n")
        print("Install it with: frostctl update install" if s["installable"]
              else f"Get it from {fb.RELEASES_URL}")
    else:
        print("FrostByte is up to date")


def cmd_settings(_args):
    s = fb.get_status()
    for command, (name, text) in SWITCHES.items():
        value = s.get(name)
        shown = "unsupported" if value is None else "on" if value else "off"
        print(f"{text + ':':37}{shown:13}frostctl {command} on|off")
    usb = s.get("usb_charging")
    shown = ("unsupported" if usb is None else
             f"until {usb}%" if usb else "off")
    print(f"{'Charge USB devices while off:':37}{shown:13}"
          "frostctl usb-charging off|10|20|30")
    light = s["config"].get("lighting")
    shown = ("unsupported" if not s.get("keyboard") else
             light["effect"] if light else "not set")
    print(f"{'Keyboard colors:':37}{shown:13}frostctl keyboard --help")


def cmd_switch(args):
    name, text = SWITCHES[args.command]
    fb.request({"cmd": "set_device", "name": name,
                "value": int(args.state == "on")})
    print(f"{text}: {args.state}")


def cmd_usb(args):
    value = 0 if args.level == "off" else int(args.level)
    fb.request({"cmd": "set_device", "name": "usb_charging", "value": value})
    print(f"Charging USB devices while off: until the battery is at {value}%"
          if value else "Charging USB devices while off: off")


def cmd_calibrate(args):
    start = args.action == "start"
    if start and not args.yes:
        print("Calibration charges the battery to 100%, drains it to 0% and\n"
              "charges it again. It takes hours, and the charger must stay\n"
              "plugged in throughout.")
        try:
            if input("Start now? [y/N] ").strip().lower() not in ("y", "yes"):
                print("Not started")
                return
        except EOFError:
            raise fb.DaemonError("add --yes to start without asking") from None
    fb.request({"cmd": "set_device", "name": "battery_calibration",
                "value": int(start)})
    print("Battery calibration started - keep the charger plugged in" if start
          else "Battery calibration stopped")


def cmd_keyboard(args):
    try:
        light = fb.check_lighting(args.effect, args.brightness, args.speed,
                                  args.direction, args.colors or ["ffffff"])
    except ValueError as exc:
        raise fb.DaemonError(str(exc)) from None
    warn_if_held(fb.request({"cmd": "set_keyboard", **light}))
    print(f"Keyboard lighting: {args.effect}")


def warn_if_held(reply):
    if reply.get("safety_override"):
        print("!! safety override is active: fans stay at 100% until it cools")
    elif not reply.get("applied", True):
        print("!! the driver didn't accept this yet - the daemon keeps retrying")
    if not reply.get("saved", True):
        print("!! couldn't save the config: this won't survive a restart")


def cmd_fans(args):
    reply = fb.request({"cmd": "set_fans", "cpu": args.cpu, "gpu": args.gpu})
    print(f"Manual mode: CPU fan {args.cpu}%, GPU fan {args.gpu}%")
    if min(args.cpu, args.gpu) < fb.MIN_FAN_PCT:
        print(f"Below {fb.MIN_FAN_PCT}% the firmware controls the fan")
    warn_if_held(reply)


def cmd_mode(mode):
    reply = fb.request({"cmd": "set_mode", "mode": mode})
    print(f"Mode set to {mode}")
    warn_if_held(reply)


def cmd_profile(args):
    fb.request({"cmd": "set_profile", "profile": args.profile})
    print(f"Platform profile set to {args.profile}")


def cmd_crit(args):
    if args.cpu is None and args.gpu is None:
        cfg = fb.get_status()["config"]
        print(f"Safety override: fans to 100% above "
              f"{cfg['cpu_crit']}C CPU / {cfg['gpu_crit']}C GPU (sustained)")
        return
    cfg = fb.get_status()["config"]
    cpu = args.cpu if args.cpu is not None else cfg["cpu_crit"]
    gpu = args.gpu if args.gpu is not None else cfg["gpu_crit"]
    fb.request({"cmd": "set_crit", "cpu": cpu, "gpu": gpu})
    print(f"Safety override thresholds: CPU {cpu}C, GPU {gpu}C")


def cmd_curves(_args):
    s = fb.get_status()
    for which in ("cpu", "gpu"):
        pts = s["config"][f"{which}_curve"]
        print(f"{which.upper()}: " + ", ".join(f"{t}C->{p}%" for t, p in pts))


def cmd_set_curve(args):
    points = []
    for pair in args.points.split(","):
        try:
            t, p = pair.strip().split(":")
            points.append([int(t), int(p)])
        except ValueError:
            raise fb.DaemonError(
                f"{pair.strip()!r} is not TEMP:PCT, for example 60:45") from None
    fb.request({"cmd": "set_curve", "which": args.which, "points": points})
    print(f"{args.which.upper()} curve updated: "
          + ", ".join(f"{t}C->{p}%" for t, p in points))


def cmd_watch(_args):
    s = fb.get_status()         # not running at all: say so and stop
    try:
        while True:
            try:
                s = fb.get_status()
            except fb.DaemonError:      # restarting, for example an upgrade
                print(f"\r{'waiting for frostbyte-daemon...':<90}", end="",
                      flush=True)
                time.sleep(1)
                continue
            cpu, gpu = s["fan_setting"]
            line = (f"\r{time.strftime('%H:%M:%S')}  "
                    f"CPU {fmt_temp(s['cpu_temp'])}C {fmt_rpm(s['cpu_rpm'])}RPM "
                    f"({('AUTO' if cpu == 0 else str(cpu) + '%'):>4})   "
                    f"GPU {fmt_temp(s['gpu_temp'])}C {fmt_rpm(s['gpu_rpm'])}RPM "
                    f"({('AUTO' if gpu == 0 else str(gpu) + '%'):>4})   "
                    f"[{s['mode']}]")
            print(f"{line:<91}", end="", flush=True)
            time.sleep(1)
    except KeyboardInterrupt:
        print()


def build_parser():
    p = argparse.ArgumentParser(
        prog="frostctl",
        description="FrostByte fan & thermal control CLI "
                    "(talks to frostbyte-daemon)")
    p.add_argument("--version", action="version",
                   version=f"FrostByte {fb.FROSTBYTE_VERSION}")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("status", help="show full status")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("fans", help="manual mode: set CPU/GPU fan %% "
                        "(below 20 = firmware)")
    sp.add_argument("cpu", type=int)
    sp.add_argument("gpu", type=int)
    sp.set_defaults(func=cmd_fans)

    for mode in ("auto", "max", "curve"):
        sp = sub.add_parser(mode, help=f"switch to {mode} mode")
        sp.set_defaults(func=lambda a, m=mode: cmd_mode(m))

    sp = sub.add_parser("profile", help="set platform thermal profile")
    sp.add_argument("profile", help="low-power, quiet, balanced, "
                    "balanced-performance or performance (Acer's Turbo)")
    sp.set_defaults(func=cmd_profile)

    sp = sub.add_parser("settings", help="show the laptop settings below")
    sp.set_defaults(func=cmd_settings)

    for command, (_name, text) in SWITCHES.items():
        sp = sub.add_parser(command, help=text.replace("%", "%%"))
        sp.add_argument("state", choices=["on", "off"])
        sp.set_defaults(func=cmd_switch)

    sp = sub.add_parser("usb-charging", help="charge USB devices while the "
                        "laptop is off, until the battery drops to this %%")
    sp.add_argument("level", choices=["off", "10", "20", "30"])
    sp.set_defaults(func=cmd_usb)

    sp = sub.add_parser("calibrate", help="battery calibration (takes hours)")
    sp.add_argument("action", choices=["start", "stop"])
    sp.add_argument("--yes", action="store_true", help="don't ask first")
    sp.set_defaults(func=cmd_calibrate)

    sp = sub.add_parser("keyboard", help="keyboard colors, e.g. frostctl "
                        "keyboard static ff0000 00ff00 0000ff ffffff")
    sp.add_argument("effect", choices=list(fb.KEYBOARD_EFFECTS))
    sp.add_argument("colors", nargs="*", metavar="RRGGBB",
                    help="one color, or four from left to right (static)")
    sp.add_argument("--brightness", type=int, default=100, help="0-100")
    sp.add_argument("--speed", type=int, default=5, help="0-9")
    sp.add_argument("--direction", choices=fb.KEYBOARD_DIRECTIONS,
                    default="right")
    sp.set_defaults(func=cmd_keyboard)

    sp = sub.add_parser("curves", help="show fan curves")
    sp.set_defaults(func=cmd_curves)

    sp = sub.add_parser("crit", help="show/set safety override thresholds (C)")
    sp.add_argument("cpu", type=int, nargs="?", help="CPU crit temp (85-105)")
    sp.add_argument("gpu", type=int, nargs="?", help="GPU crit temp (75-100)")
    sp.set_defaults(func=cmd_crit)

    sp = sub.add_parser("set-curve", help='set a fan curve, e.g. '
                        'frostctl set-curve cpu "40:20,60:45,80:80,93:100"')
    sp.add_argument("which", choices=["cpu", "gpu"])
    sp.add_argument("points", help="comma separated TEMP:PCT pairs")
    sp.set_defaults(func=cmd_set_curve)

    sp = sub.add_parser("update", help="check for a new version, install it, "
                        "or choose how updates work")
    sp.add_argument("action", choices=["check", "install"], nargs="?",
                    default="check")
    sp.add_argument("--mode", choices=fb.UPDATE_MODES,
                    help="auto: install by itself, manual: only when you ask, "
                    "off: never check")
    sp.set_defaults(func=cmd_update)

    sp = sub.add_parser("watch", help="live one-line status (Ctrl-C to quit)")
    sp.set_defaults(func=cmd_watch)
    return p


def main():
    args = build_parser().parse_args()
    try:
        args.func(args)
    except fb.DaemonError as exc:
        print(f"frostctl: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
