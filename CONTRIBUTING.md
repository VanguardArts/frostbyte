# Contributing to FrostByte

FrostByte is free software (GPL-3.0-or-later) and contributions are welcome.

## Reporting bugs

Include: laptop model (`cat /sys/class/dmi/id/product_name`), kernel
(`uname -r`), `dkms status`, `frostctl status` output, and
`journalctl -u frostbyte-daemon` logs.

## Hacking

No build step — it's Python + a DKMS kernel driver.

- Daemon: `daemon/frostbyte-daemon.py` (stdlib only, keep it that way)
- CLI: `cli/frostctl.py`
- GUI: `gui/frostbyte_gui.py` (PyQt6)
- Driver: `driver/acer-wmi-linuwu/` is **vendored** — prefer fixing driver
  bugs upstream, then re-vendor.

Run `make test` first (fake hardware, no root needed); CI runs it on every
push. After changing the GUI, `make shots` redraws the README screenshots.

Test changes against the real daemon:
`sudo systemctl restart frostbyte-daemon && frostctl status`.

## Ground rules

- Never bypass the safety override; cooling failures destroy hardware.
- The daemon must stay dependency-free (Python stdlib).
- GUI/CLI must never touch sysfs directly — always via the daemon socket.

## Releasing

1. Set the version in `common/frostbyte_common.py`, `default.nix`, the spec,
   `PKGBUILD` and `.SRCINFO`, and add a `CHANGELOG.md` entry. CI uses that
   entry as the release notes.
2. Merge to `main` and wait for CI.
3. `git tag -a vX.Y.Z` and push the tag. CI builds the packages, signs
   `latest.json` and publishes the release. Installed copies set to automatic
   updates install it within about seven hours, so a bad release reaches
   people quickly: fix it with a new version, never by moving a tag.

### Update signing key

`latest.json` lists each package's SHA-256 and is signed with an Ed25519 key.
The public half is `PUBLIC_KEY` in `update/frostbyte-update.py`. The private
half is the `FROSTBYTE_UPDATE_KEY` Actions secret, and the maintainer keeps an
offline copy. **If it is lost, installed copies can't be updated from the app
again.** Never commit it.
