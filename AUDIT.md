# FrostByte 1.7.0 audit

Commit 7c2e7e3, 16 December 2026. Covers the daemon, GUI, CLI, key service, installers, packaging, CI, and
the parts of the vendored driver FrostByte uses (fans, profiles, battery, hotkeys, suspend, hwmon). The rest of
the 4,861-line driver was only skimmed. Nothing was changed on the laptop.

How each item was established:
- **Live**: seen on the Nitro AN517-54, read-only (installed 1.6.1; same daemon, GUI, CLI and key code as 1.7.0).
- **Reproduced**: triggered in a sandbox with fake hardware, or a throwaway DKMS tree.
- **Code**: from reading; not triggered.

## Status

Fixed after this audit, with tests in `tests/test_daemon.py`: items 1-7 below, bad curves, the two races,
the Predator crash cleanup, and the `set-curve` traceback. Item 8: the daemon now reads the GPU temperature from the
driver and leaves a sleeping card alone; `nvidia-smi` is only a fallback. Confirmed live: the card now sleeps. AMD support (5) is untested on real hardware. The old GUI problems are fixed by the redesign.

Fixed in 1.7.1, with tests in `tests/test_packaging.py`: items 9 and 10, deb upgrades re-enabling services,
the `uninstall.sh` leftovers, the Performance default (now Balanced for new installs), and the missing kernel minimum.

Fixed in 1.8.0, with tests in `tests/`:
- Speeds from 1 to 19% hand the fan to the firmware. Curves slow a fan down only after 3 degrees of cooling.
- A profile chosen with the mode key or the desktop's power menu is remembered. "Profile follows power source"
  applies at once. Changes within 20 s of starting, waking or (un)plugging count as automatic and aren't remembered.
  A desktop that switches profile by itself later, for example on low battery, still looks like a choice.
- Only root, users logged in at the laptop, and administrators can change settings. A program running as one of
  those users still can, because that is who the GUI runs as.
- `frostctl watch` survives a daemon restart; `frostbyte-gpu-run` passes on output and exit codes.
- CI tests and builds every push, and only version tags reach the release step. There are GUI and CLI tests.
- README: RHEL and image-based systems are listed as unsupported, `frostctl crit` is documented, new screenshots.
- openSUSE package name, `build-rpm.sh` editing the spec, the Nix package, and the licence fields.
- Everything in the last table below, in the daemon, `frostctl` and the GUI.

Not yet confirmed on a real laptop: AMD temperatures (5), and changing battery calibration,
USB charging, LCD overdrive and boot sound. Their current values read correctly on the AN517-54, but the driver's
author reports that LCD overdrive didn't work on an AN515-57 and that calibration was never tried.

Keyboard colours: the AN517-54 here accepts and reports them, but its keys are red only, so they are not confirmed
on a colour keyboard. The firmware gives no way to tell the two types apart. Open: let the user hide the page.

Nothing else from this audit is open. Line numbers refer to commit 7c2e7e3.

## Fix first

| # | Problem | Where | Basis |
|---|---|---|---|
| 1 | **Safety override gives up after one failed write.** Full speed is sent once, when the override trips. If that write fails, status says "override active" but the fans never change. | `daemon/frostbyte-daemon.py:456-461` | Reproduced: 0 retries in 20 polls |
| 2 | **Fan state is cached and never checked.** If the firmware drops the setting (resume, Predator Turbo key, driver reload), the daemon thinks it is still applied. Re-clicking Max does nothing. If the cached value is 100,100, the safety override does nothing either. The driver does not restore fans on resume. | `daemon:412-416`, `acer-wmi.c:4409` | Reproduced in simulation. Whether this model resets fans on resume is untested |
| 3 | **Moving a manual slider cancels the safety override.** It only re-trips at the limit, so at 94 C with a 95 C limit the fans stay at the slider value. CONTRIBUTING.md forbids this. | `daemon:564` | Reproduced: 1% fans held at 94 C |
| 4 | **Lost sensors fail unsafe.** With no temperature, curve mode holds the last speed (even 10%), and an active override is released. | `daemon:463-464, 475-477` | Reproduced |
| 5 | **No CPU temperature on AMD models.** Only Intel's `coretemp` is read, so there is no CPU curve or CPU override. The README claims every driver-supported model works. | `daemon:200-210` | Code |
| 6 | **One bad config value stops the daemon starting**, so there is no fan control or override. `manual_cpu = 50%` is enough. | `daemon:338-362` | Reproduced |
| 7 | **The daemon overwrites your config.** Every save drops `[hotkey]` and all comments. Stopping the service also saves, so "edit the file, then restart" loses the edit, including the hotkey steps in the README. | `daemon:365-389, 685` | Reproduced. Live: `[hotkey]` is missing from /etc/frostbyte/frostbyte.conf |
| 8 | **The NVIDIA card probably never sleeps because of FrostByte.** The daemon runs `nvidia-smi` every 2 s, and on every status request. | `daemon:213-224, 446, 495` | Live: 0 ms asleep in 25 h, about 8 W, no GPU processes, fine-grained sleep enabled. Strong evidence, but not proven without stopping the daemon |
| 9 | **Uninstalling a package leaves the driver behind.** deb, rpm and Arch call `dkms remove` after the source files are gone, DKMS refuses, and the error is hidden. Plain `apt remove` never tries. Kernel updates then report a broken module. | `debian/postrm:16`, `frostbyte.install:34`, `frostbyte.spec:118` | Reproduced on DKMS 3.2.2: exit 4, module left |
| 10 | **Packages hide driver build failures** and print "FrostByte installed". | `debian/postinst:21-23`, spec `%post`, Arch `post_install` | Code |

Fix for 8: the driver already exposes CPU and GPU temperatures (`acer` hwmon `temp1`/`temp2`). Live, they
matched `nvidia-smi` (71 C). Using them would also help 5. Check that `temp2` behaves while the card is asleep.

## Other daemon and CLI problems

- **Bad curves are accepted.** Out-of-range points return `ok` and silently restore the default curve. Curves
  where hotter means slower are allowed. (Reproduced, `daemon:614-628`)
- **0% means "firmware auto", but 1% means nearly stopped.** A curve from 0% to 100% goes auto, 2%, 4% and so on. (Reproduced)
- **No smoothing.** A 1-degree wobble rewrites the fans and logs a line on every poll: 60 writes in 2 minutes. (Reproduced)
- **"Performance" is the firmware's Turbo profile** (`acer-wmi.c:2647`), and it is the default on AC, re-applied
  at every start. Acer's own Performance level is `balanced-performance`, which the old GUI never offered.
- **Two programs control the profile.** power-profiles-daemon is active here and uses the same setting. FrostByte
  neither detects this nor remembers changes made with the mode key or KDE. (Live, conflict itself not observed)
- **"Profile follows power source" does nothing until the next plug or unplug.** (Reproduced, `daemon:483`)
- **Any local program can control fans and limits**: the socket is mode 0666 with no peer check. (`daemon:666`)
- **Races**: the poll loop does not take the command lock, and two saves can share one temp file. (Code)
- **Crash cleanup only covers Nitro**: `ExecStopPost` hard-codes `nitro_sense`, so a killed daemon on a Predator
  leaves the fans at their last speed. (`systemd/frostbyte-daemon.service:13`)
- `frostctl set-curve cpu nonsense` prints a Python traceback. `frostctl watch` exits if the daemon restarts.
- `frostbyte-gpu-run` returns at once and discards output and exit codes, so it doesn't suit scripts or launchers that wait.

## Old GUI problems (all addressed in the redesign)

- Opening it could send 4 write commands, briefly including a wrong GPU safety limit. (Reproduced)
- Moving CPU then GPU within a second put the CPU back. (Reproduced)
- Keyboard changes to sliders were ignored and snapped back. (Reproduced)
- Daemon and `nvidia-smi` calls ran on the UI thread, so a slow reply froze the window. The GUI gave up after 2 s
  while the daemon may wait 3 s for `nvidia-smi`. (Code)
- It kept polling while hidden in the tray. (Reproduced)
- When the daemon died, the old readings stayed on screen as if live. (Reproduced)
- Only 3 of 5 thermal profiles were shown; with another active, none was highlighted. (Reproduced)
- Invalid curve rows were dropped silently, and curves changed with frostctl never appeared. (Code)
- "RTX 3050" was hard-coded on every laptop. (Code)
- Opening it from the app menu while visible hid it. Without a system tray, closing it left it running unseen. (Code)

## Packaging, docs and tests

- **There are no automated tests**, and CI runs only on release tags.
- A manually started CI run also reaches the release step, which has no tag to release.
- **The kernel 6.14 minimum is missing from the main README.** The README lists RHEL, whose stock kernels are older.
- Bazzite is listed with `dnf install`, but it is image-based and normally needs `rpm-ostree`. (Not tested)
- openSUSE may not resolve `python3-pyqt6`; its package names use different capitals. (Not tested)
- `uninstall.sh` leaves `frostbyte-gpu-run`, the hicolor icons and `/usr/src/acer-wmi-linuwu-*`.
- deb upgrades re-enable the services even if you had disabled them.
- `build-rpm.sh` edits the tracked spec file in your checkout.
- Nix: there is no daemon command, the GUI can't find its icon, and there is no `flake.lock`.
- Licence mismatch: the README and headers say GPL 3 or later; PKGBUILD and the spec say 3 only.
- The README screenshot shows 1.4.0, and `frostctl crit` is undocumented.

## Incomplete: the driver supports it, FrostByte doesn't

| Feature (as of 1.7.0) | Daemon | CLI | Old GUI | Redesign |
|---|---|---|---|---|
| Keyboard light timeout | yes | no | no | yes |
| Low power and Balanced performance profiles | yes | yes | no | yes |
| Four-zone keyboard colours | no | no | no | no |
| Battery calibration | no | no | no | no |
| USB charging while off | no | no | no | no |
| LCD overdrive | no | no | no | no |
| Boot animation and sound | no | no | no | no |
