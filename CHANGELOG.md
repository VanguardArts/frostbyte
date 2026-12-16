# Changelog

Versions follow [semantic versioning](https://semver.org/). Downloads are on
the [Releases page](https://github.com/VanguardArts/frostbyte/releases).

## 1.9.0 - 2026-12-17

### Added
- Updates from signed GitHub releases. In Settings, choose Automatic, Manual
  (the default: only when you press Check now) or Off. `frostctl update` does
  the same in a terminal. Works for the `.deb`, `.rpm` and Arch packages.
- The app reopens by itself after an update, unless you have unsaved changes.

### Changed
- The packages now need `openssl`, which checks the signatures.

Versions before 1.9.0 have no updater, so install this one by hand.

## 1.8.0 - 2026-12-16

Includes 1.7.1, which was never published.

### Added
- Redesigned app with Overview, Fan curves, Graphics card, Keyboard and
  Settings pages, and a curve editor you can drag.
- Keyboard colors for four-zone RGB keyboards. Some models, including some
  Nitro 5s, only have a red backlight; colors have no effect on those.
- Settings for USB charging while off, LCD overdrive, keyboard light timeout,
  boot animation and sound, and battery calibration, where the model has them.
- Temperatures from AMD processors (not yet tested on a real laptop).
- `frostctl settings`, `keyboard`, `usb-charging`, `lcd-overdrive`,
  `light-timeout`, `boot-sound` and `calibrate`.

### Changed
- New installs use the Balanced profile on the charger. Performance is Acer's
  Turbo and runs hot. Existing installs keep their setting.
- Fan speeds from 1 to 19% hand the fan to the firmware, because the fans
  would barely turn.
- Curves slow a fan down only after 3 degrees of cooling, so it stays steady.
- A profile chosen with the mode key or in the desktop's power menu is
  remembered.
- Only root, users logged in at the laptop and administrators can change
  settings. Anyone on the laptop can still read the status.
- `frostbyte-gpu-run` passes on the app's output and exit code.

### Fixed
- The safety override retries failed writes, can't be cancelled by moving a
  slider, survives a lost sensor, and ends only after steady cooling.
- The fan setting is applied again after suspend or a driver reload.
- The NVIDIA card can power down: FrostByte no longer wakes it every 2 seconds.
- One bad value in the config no longer stops the service, and saving keeps
  your comments and the `[hotkey]` section.
- Uninstalling a package really removes the kernel driver, and a driver that
  can't be built is reported instead of hidden.
- Upgrading the `.deb` no longer turns on services you disabled. This applies
  to upgrades from 1.7.1 or newer.
- The Nix package builds, and the `.rpm` installs its dependencies on openSUSE.

### Not supported
- Linux older than 6.14, which includes RHEL's stock kernels, and image-based
  systems such as Bazzite and Fedora Silverblue.

## Older versions

See the [Releases page](https://github.com/VanguardArts/frostbyte/releases).
