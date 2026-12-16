# ❄ FrostByte

[![License: GPL v3+](https://img.shields.io/badge/License-GPL--3.0--or--later-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/VanguardArts/frostbyte)](https://github.com/VanguardArts/frostbyte/releases)
[![Platform](https://img.shields.io/badge/platform-Linux-lightgrey)](https://github.com/VanguardArts/frostbyte)
[![Driver: DKMS](https://img.shields.io/badge/driver-DKMS-orange)](#how-it-works)

**Open-source NitroSense/PredatorSense replacement for Linux** — fan control,
thermal profiles, fan curves and battery care for Acer Nitro & Predator
laptops. Built for KDE Plasma (Kubuntu), works anywhere with Python + Qt6.

FrostByte was born on an **Acer Nitro AN517-54** running Kubuntu, after the
existing tools proved buggy and silently lost their kernel driver on a kernel
update. FrostByte is designed so that can't happen: the driver is a clean
DKMS package that rebuilds itself on every kernel update.

## Screenshots

![Overview: temperatures, fan speeds and modes](docs/screenshots/overview.png)

| | |
|---|---|
| ![Fan curves](docs/screenshots/curves.png) | ![Graphics card](docs/screenshots/graphics.png) |
| ![Keyboard colors](docs/screenshots/keyboard.png) | ![Settings](docs/screenshots/settings.png) |

*The current app, running on simulated data (`frostbyte --demo`).*

## Features

- 🌡 **Live monitoring** — CPU & GPU temperatures and real fan RPMs
- 🎛 **Dashboard** — temperatures, fan dials and a five-minute temperature
  history with your safety limits marked
- 🌀 **Four fan modes** — Auto (firmware), Manual (per-fan sliders),
  **MAX** (one click / `frostctl max`), and **Curve** (your own temp→speed maps)
- 📉 **Editable fan curves** — independent CPU/GPU curves, applied by the daemon
- ⚡ **Thermal profiles** — from low power to performance (Acer's Turbo),
  remembered separately for charger and battery, including changes made with
  the mode key or in your desktop's power menu
- 🔋 **Battery care** — stop charging at 80%, and battery calibration
- ⌨ **Keyboard colors** — eight effects on four-zone RGB keyboards, restored
  at every start. Some models, including some Nitro 5s, only have a red
  backlight: they accept the setting but stay red
- 🔌 **Laptop settings** — USB charging while off, LCD overdrive, keyboard
  light timeout, boot animation and sound (where the model supports them)
- 🛟 **Safety override** — fans are forced to 100% only on *sustained*
  critical heat (~6s, thresholds configurable); brief turbo spikes are
  ignored, and fans return to firmware control if the daemon stops
- ⬆ **Updates your way** — automatic, only when you ask, or never, from signed
  GitHub releases
- 🖥 **GUI + CLI + tray** — PyQt6 dashboard, `frostctl` for scripts, system tray
- 🔘 **NitroSense key support** — the dedicated **N** key toggles the FrostByte
  window, exactly like on Windows (works under X11 and Wayland, no desktop
  shortcut binding needed)
- 🎨 **Seven dark themes — one per rainbow color** — Nitro Red, Ember,
  Solar Yellow, Volt Green, Glacier, Abyss Indigo, Ultraviolet —
  switchable live in Settings
- 🎮 **Dedicated GPU panel** — live RTX dGPU readout (temp, power, clock,
  utilization, VRAM), a list of which processes are actually using it,
  one-click **launch on the dGPU** (`frostbyte-gpu-run`)
- 🔄 **Survives kernel updates** — DKMS rebuilds the driver automatically

## How it works

```
┌──────────────┐   JSON / unix socket   ┌────────────────────┐
│ frostbyte    │ ─────────────────────▶ │ frostbyte-daemon   │ (root)
│ GUI/frostctl │ ◀───────────────────── │  • curve engine    │
└──────────────┘                        │  • safety override │
                                        └─────────┬──────────┘
                                                  │ sysfs
                                        ┌─────────▼──────────┐
                                        │ acer_wmi (DKMS)    │
                                        │ acer-wmi-linuwu    │
                                        └─────────┬──────────┘
                                                  │ WMI/ACPI
                                        ┌─────────▼──────────┐
                                        │ Laptop firmware/EC │
                                        └────────────────────┘
```

The kernel driver exposes `/sys/devices/platform/acer-wmi/nitro_sense/`
(`fan_speed`, `battery_limiter`, …) and fan RPM sensors under hwmon.
Only the root daemon touches sysfs; the GUI and CLI are unprivileged
clients of its socket API. Anyone on the laptop can read the status; changing
something takes a user logged in at the laptop itself, or an administrator
(`sudo`/`wheel` group, for example over SSH).

## Install

Prebuilt packages for the major distro families are attached to every
[Release](https://github.com/VanguardArts/frostbyte/releases):

| Distro family | Package | Install |
|---|---|---|
| Debian / Ubuntu / Kubuntu | `.deb` | `sudo apt install ./frostbyte_*_all.deb` |
| Fedora / Nobara | `.rpm` | `sudo dnf install ./frostbyte-*.rpm` |
| openSUSE | `.rpm` | `sudo zypper install ./frostbyte-*.rpm` |
| Arch / EndeavourOS / Manjaro | `.pkg.tar.zst` | `sudo pacman -U ./frostbyte-*.pkg.tar.zst` |
| NixOS / Nix | flake | `nix build github:VanguardArts/frostbyte` (user-space tooling; see note) |
| Anything systemd-based | source tarball | `sudo ./install.sh` |

> **Note:** FrostByte ships a DKMS kernel driver, so Flatpak and AppImage (which
> run sandboxed / without root) are not applicable. The Nix flake packages the
> user-space tooling (GUI, daemon, CLI, keyd); the kernel driver must be built
> for the running NixOS kernel separately.

A GitHub Actions workflow builds the `.deb`, `.rpm` and Arch package natively
on their own distros and attaches them on every tag, so each package is
produced by the correct toolchain.

> **Requires Linux 6.14 or newer.** On an older kernel the packages install,
> but warn that the fan driver can't be built and fan control won't work.
> That rules out RHEL and its rebuilds with their stock kernels.
>
> **Image-based systems** (Bazzite, Fedora Silverblue and Kinoite) are not
> supported: their read-only system image doesn't let DKMS install the driver.

The packages run on 64-bit Intel and AMD laptops (amd64 / x86_64). Windows and
macOS are not supported: FrostByte is built around a Linux kernel driver.

### From source (any distro)

`install.sh` auto-detects your package manager (`apt`/`dnf`/`pacman`/`zypper`)
and installs the correctly-named dependencies:

```bash
git clone https://github.com/VanguardArts/frostbyte && cd frostbyte
sudo ./install.sh
```

Either installer will:
1. verify dependencies (`dkms`, headers, `python3-pyqt6`, …),
2. remove stale `linuwu_sense`/DAMX driver config that conflicts,
3. build & install the vendored `acer-wmi-linuwu` driver via DKMS,
4. install the daemon (systemd, auto-start), CLI, GUI and desktop entry,
5. run a smoke test.

> **DAMX users:** the installer stops & disables the DAMX daemon (both fight
> over the same hardware) but leaves DAMX's app files untouched, so you can
> go back any time: `sudo systemctl enable --now damx-daemon` after
> uninstalling FrostByte.

## Usage

```bash
frostbyte            # GUI (or find "FrostByte" in the app menu)

frostctl status      # temps, RPMs, mode, profile
frostctl max         # full-speed fans  (the NitroSense "Max" button)
frostctl auto        # firmware control
frostctl fans 60 70  # manual: CPU 60%, GPU 70%
frostctl curve       # enable your custom curves
frostctl curves                     # show them
frostctl set-curve cpu "40:20,60:45,80:80,93:100"
frostctl profile balanced
frostctl crit        # show the safety limits
frostctl crit 93 85  # full speed above 93 C (CPU) or 85 C (GPU)
frostctl watch       # live status line

frostctl settings    # laptop settings and whether this model has them
frostctl limiter on  # stop charging at 80%
frostctl usb-charging 20            # until the battery is down to 20%
frostctl lcd-overdrive on
frostctl light-timeout on           # keyboard light off after 30 s
frostctl boot-sound off
frostctl calibrate start            # battery calibration, takes hours
frostctl keyboard static ff0000 00ff00 0000ff ffffff
frostctl keyboard wave --speed 3 --direction left

frostctl update      # check for a new version
```

Fan speeds below 20% barely turn the fans, so FrostByte hands the fan to the
firmware instead.

### The NitroSense key

Press the dedicated **N** key to show/hide FrostByte. A tiny root service
(`frostbyte-keyd.service`) listens for the key's scancode (0xf5, seen as
keycode 425 — or 148 where systemd's hwdb remaps it) and toggles the GUI in
your session. If your model uses a different code, discover it with:

```bash
sudo frostbyte-keyd --learn   # then press the N key
```

and set it in `/etc/frostbyte/frostbyte.conf` under `[hotkey] keycodes=`.

Logs: `journalctl -u frostbyte-daemon -f` · Config: `/etc/frostbyte/frostbyte.conf`

## Update

Choose how in **Settings → Updates**, or with `frostctl update --mode`:

| Setting | What it does |
|---|---|
| Automatic (`auto`) | Checks GitHub every six hours and installs new versions by itself |
| Manual (`manual`, the default) | Connects only when you press **Check now** or run `frostctl update` |
| Off (`off`) | Never checks |

```bash
frostctl update              # is there a new version?
frostctl update install      # install it
```

This works for the `.deb`, `.rpm` and Arch packages. Each release is signed,
and FrostByte checks the signature and the package before installing anything.
During an update the fans go to firmware control for a few seconds. Your
settings are kept, and the window reopens by itself.

Copies installed from source can check for updates, but must be updated the way
they were installed. With Nix, update the flake instead. **Versions before
1.9.0 have no updater**: install the newer package from
[Releases](https://github.com/VanguardArts/frostbyte/releases) once. See the
[changelog](CHANGELOG.md) for what changed.

## Uninstall

| Installed from | Remove the app and driver |
|---|---|
| `.deb` | `sudo apt remove frostbyte` |
| `.rpm` (Fedora, Nobara) | `sudo dnf remove frostbyte` |
| `.rpm` (openSUSE) | `sudo zypper remove frostbyte` |
| Arch package | `sudo pacman -R frostbyte` |
| Source | `sudo ./uninstall.sh` (`KEEP_DRIVER=1` keeps the driver) |

The fans go back to firmware control. `/etc/frostbyte` is kept: it holds your
fan curves, safety limits and other settings, so copy
`/etc/frostbyte/frostbyte.conf` first if you may want them again. To delete it:

```bash
sudo rm -rf /etc/frostbyte      # or: sudo apt purge frostbyte
```

The color theme is in `~/.config/FrostByte`, and logs are in
`/var/log/frostbyte*.log`.

## Privacy

FrostByte has no telemetry. Its only network connection is to GitHub, for
updates: when you ask for one, or every six hours if you choose automatic
updates. GitHub then sees your IP address, as with any download; nothing about
you or your laptop is sent. Settings and logs stay on the laptop, in the places listed under [Uninstall](#uninstall).

## Supported hardware

Anything the driver supports — see its [supported model table](driver/acer-wmi-linuwu/README.md).
Developed and tested on **Acer Nitro AN517-54** (i7-11800H / RTX 3050 Ti).

## Dedicated GPU control (optional)

On dual-GPU Nitro models (Intel iGPU + RTX dGPU), FrostByte includes a
**Dedicated GPU** panel:

- **Live readout** — the dGPU's temperature, power draw, core clock,
  utilization and VRAM usage (via `nvidia-smi`).
- **Process list** — what's actually running on the dGPU, so you can see
  when a CUDA app (e.g. a local LLM) claims it.
- **Run an app on this card** — run any app/game on the dGPU via PRIME render
  offload. From a terminal or a
  game launcher: `frostbyte-gpu-run <command>`, which passes on the app's
  output and exit code.

### Keeping the machine cool

Two optional, distribution-level tweaks make a large difference to idle heat:

1. **Hardware video decode** — stops Firefox/YouTube from software-decoding
   video (which pins a CPU core and drives up temperature):

   ```bash
   sudo apt install intel-media-va-driver vainfo          # Debian/Ubuntu
   ```

   then in Firefox `about:config` set `media.hardware-video-decoding.enabled`
   and `media.ffmpeg.vaapi.enabled` to `true`.

2. **dGPU power-gating** — lets the RTX card drop to ~0 W when unused
   (needs a reboot):

   ```bash
   echo 'options nvidia NVreg_DynamicPowerManagement=0x02' | sudo tee /etc/modprobe.d/nvidia-power.conf
   sudo update-initramfs -u
   ```

## FAQ

**Why did my old tool stop responding to "max speed"?**
Its out-of-tree `linuwu_sense` module disappeared (typically a kernel update).
FrostByte's driver is DKMS-managed and rebuilds on every kernel update —
`dkms status` should always show it installed.

**Secure Boot?** The module is unsigned; with Secure Boot enabled you must
enroll a MOK or disable Secure Boot.

**Is it safe?** Fans are cooling hardware, so FrostByte errs toward *more*
cooling: critical temps force 100%, and stopping the daemon returns control
to the firmware. As with every project that talks to undocumented firmware
methods (see credits), **use at your own risk**.

## Contributing

Bug reports and changes are welcome; start with
[CONTRIBUTING.md](CONTRIBUTING.md). `make test` needs no root and touches no
hardware. `make deb`, `make rpm` and `make pkg` build the packages.

## Credits

- Kernel driver: vendored [acer-wmi-linuwu](https://github.com/adityaruplaha/acer-wmi-linuwu)
  (GPL), itself merging [Linuwu-Sense](https://github.com/0x7375646F/Linuwu-Sense)
  and PXDiv's [Div-Linuwu-Sense](https://github.com/PXDiv/Div-Linuwu-Sense)
  onto the upstream kernel `acer-wmi` driver.
- Inspiration: [DAMX / Div-Acer-Manager-Max](https://github.com/PXDiv/Div-Acer-Manager-Max)
  and Acer's own NitroSense.

## License

[GPL-3.0-or-later](LICENSE) © 2026 [Vanguard Arts SRL](https://vanguardarts.vip/)
and FrostByte contributors. The vendored driver keeps its own license,
GPL-2.0-or-later (see [driver/acer-wmi-linuwu](driver/acer-wmi-linuwu)).

## Vanguard Arts

FrostByte is made by **Vanguard Arts SRL**.

- **Website:** https://vanguardarts.vip/
- **Contact and support:** https://vanguardarts.vip/contact
