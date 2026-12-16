#!/usr/bin/env bash
#
# FrostByte uninstaller. Run with:  sudo ./uninstall.sh
# Env:  KEEP_DRIVER=1  keep the acer-wmi-linuwu DKMS driver
#       PURGE=1        also delete /etc/frostbyte config
#
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

say() { printf '\033[1;36m==>\033[0m %s\n' "$*"; }

[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }

say "Stopping daemon + key handler"
systemctl disable --now frostbyte-daemon.service 2>/dev/null || true
systemctl disable --now frostbyte-keyd.service 2>/dev/null || true
rm -f /etc/systemd/system/frostbyte-daemon.service \
      /etc/systemd/system/frostbyte-keyd.service \
      /etc/systemd/system/frostbyte-update@.service \
      /etc/systemd/system/frostbyte-update.timer
systemctl daemon-reload

say "Removing app files"
rm -rf /opt/frostbyte
rm -f /usr/local/bin/frostctl /usr/local/bin/frostbyte \
      /usr/local/bin/frostbyte-keyd /usr/local/bin/frostbyte-gpu-run
rm -f /usr/share/applications/frostbyte.desktop
rm -f /usr/share/pixmaps/frostbyte.svg
rm -f /usr/share/icons/hicolor/*/apps/frostbyte.png \
      /usr/share/icons/hicolor/scalable/apps/frostbyte.svg
rm -f /run/frostbyte.sock

if [[ "${KEEP_DRIVER:-0}" != "1" ]]; then
    say "Removing kernel driver"
    "$here/packaging/driver-setup" remove || true
    rm -rf /usr/src/acer-wmi-linuwu-*
fi

if [[ "${PURGE:-0}" == "1" ]]; then
    rm -rf /etc/frostbyte
    say "Config purged"
fi

say "FrostByte removed."
