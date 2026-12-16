# FrostByte — RPM spec for Fedora / openSUSE (rpmbuild).
# Build with:  ./packaging/build-rpm.sh   (wraps rpmbuild in a Fedora container)
#
# Version is kept in sync with common/frostbyte_common.py by build-rpm.sh.
%global drv_name acer-wmi-linuwu
%global drv_ver  7.3.0.1

Name:           frostbyte
Version: 1.9.0
Release:        1%{?dist}
Summary:        NitroSense/PredatorSense-style fan & thermal control for Acer laptops

License:        GPL-3.0-or-later AND GPL-2.0-or-later
Vendor:         Vanguard Arts SRL
URL:            https://github.com/VanguardArts/frostbyte
Source0:        %{name}-%{version}.tar.gz

BuildArch:      noarch

Requires:       dkms
Requires:       kmod
Requires:       /usr/bin/openssl
Requires:       python3
# Fedora and openSUSE spell it differently.
Requires:       (python3-pyqt6 or python3-PyQt6)
# DKMS needs kernel headers to build the module on install/kernel updates.
Requires:       kernel-devel
Requires:       (kernel-default-devel if kernel-default)

%description
FrostByte is an open-source replacement for Acer's NitroSense utility on
Linux: per-fan manual control, MAX mode, custom fan curves, thermal profiles
with per-power-source memory, battery charge limiter, and a live monitoring
dashboard (PyQt6 GUI + frostctl CLI).

Fan speeds and sensors are driven by the vendored acer-wmi-linuwu kernel
driver, built automatically via DKMS and rebuilt on every kernel update. A
small daemon owns all hardware access and enforces a thermal safety override;
the GUI and CLI talk to it over a local socket. The dedicated NitroSense "N"
key toggles the GUI, as on Windows.

%prep
%setup -q

%install
rm -rf %{buildroot}
install -d %{buildroot}/usr/lib/frostbyte
install -d %{buildroot}/usr/bin
install -d %{buildroot}/usr/lib/systemd/system
install -d %{buildroot}/usr/share/applications
install -d %{buildroot}/usr/share/pixmaps
install -d %{buildroot}/usr/share/frostbyte

install -m644 common/frostbyte_common.py  %{buildroot}/usr/lib/frostbyte/
install -m644 common/frostbyte_gpu.py     %{buildroot}/usr/lib/frostbyte/
install -m755 daemon/frostbyte-daemon.py  %{buildroot}/usr/lib/frostbyte/
install -m755 cli/frostctl.py             %{buildroot}/usr/lib/frostbyte/
install -m755 cli/frostbyte-gpu-run      %{buildroot}/usr/lib/frostbyte/
install -m755 gui/frostbyte_gui.py        %{buildroot}/usr/lib/frostbyte/
install -m755 keyd/frostbyte-keyd.py      %{buildroot}/usr/lib/frostbyte/
install -m755 update/frostbyte-update.py  %{buildroot}/usr/lib/frostbyte/
install -m755 packaging/driver-setup      %{buildroot}/usr/lib/frostbyte/
install -m644 gui/frostbyte.svg           %{buildroot}/usr/lib/frostbyte/

install -m644 systemd/frostbyte-daemon.service %{buildroot}/usr/lib/systemd/system/
install -m644 systemd/frostbyte-keyd.service   %{buildroot}/usr/lib/systemd/system/
install -m644 systemd/frostbyte-update@.service systemd/frostbyte-update.timer %{buildroot}/usr/lib/systemd/system/
install -d %{buildroot}/usr/lib/systemd/system/timers.target.wants
ln -s ../frostbyte-update.timer %{buildroot}/usr/lib/systemd/system/timers.target.wants/
# The in-tree units reference /opt/frostbyte; repoint them at /usr/lib/frostbyte.
sed -i 's|/opt/frostbyte|/usr/lib/frostbyte|g' \
    %{buildroot}/usr/lib/systemd/system/frostbyte-*.service

install -m644 desktop/frostbyte.desktop %{buildroot}/usr/share/applications/
install -m644 gui/frostbyte.svg         %{buildroot}/usr/share/pixmaps/
install -Dm644 gui/frostbyte.svg %{buildroot}/usr/share/icons/hicolor/scalable/apps/frostbyte.svg
for sz in 16 24 32 48 64 96 128 256 512; do
    install -Dm644 packaging/icons/hicolor/${sz}x${sz}/apps/frostbyte.png \
        %{buildroot}/usr/share/icons/hicolor/${sz}x${sz}/apps/frostbyte.png
done
install -m644 etc/frostbyte.conf        %{buildroot}/usr/share/frostbyte/

cat > %{buildroot}/usr/bin/frostbyte <<'WRAP_EOF'
#!/bin/sh
exec /usr/bin/python3 /usr/lib/frostbyte/frostbyte_gui.py "$@"
WRAP_EOF
chmod 755 %{buildroot}/usr/bin/frostbyte
ln -s ../lib/frostbyte/frostctl.py       %{buildroot}/usr/bin/frostctl
ln -s ../lib/frostbyte/frostbyte-keyd.py %{buildroot}/usr/bin/frostbyte-keyd
ln -s ../lib/frostbyte/frostbyte-gpu-run %{buildroot}/usr/bin/frostbyte-gpu-run

# Vendored kernel driver source for DKMS.
install -d %{buildroot}/usr/src/%{drv_name}-%{drv_ver}
cp -a driver/%{drv_name}/. %{buildroot}/usr/src/%{drv_name}-%{drv_ver}/

%post
# Warns by itself if the driver can't be built; that must not fail the install.
/usr/lib/frostbyte/driver-setup install || :

if [ ! -e /etc/frostbyte/frostbyte.conf ]; then
    mkdir -p /etc/frostbyte
    cp /usr/share/frostbyte/frostbyte.conf /etc/frostbyte/frostbyte.conf || :
fi

if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload || :
    systemctl start frostbyte-update.timer 2>/dev/null || :
    if [ "$1" = "1" ]; then
        systemctl enable --now frostbyte-daemon.service frostbyte-keyd.service 2>/dev/null || :
    else
        systemctl try-restart frostbyte-daemon.service frostbyte-keyd.service 2>/dev/null || :
    fi
fi

%preun
if [ "$1" = "0" ]; then
    if command -v systemctl >/dev/null 2>&1; then
        systemctl disable --now frostbyte-daemon.service frostbyte-keyd.service 2>/dev/null || :
        systemctl stop frostbyte-update.timer 2>/dev/null || :
    fi
    # Before the files go: DKMS needs the source to remove the driver.
    /usr/lib/frostbyte/driver-setup remove || :
fi

%postun
if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload 2>/dev/null || :
fi
if [ "$1" = "0" ]; then
    rm -f /run/frostbyte.sock
fi

%files
/usr/lib/frostbyte
/usr/bin/frostbyte
/usr/bin/frostctl
/usr/bin/frostbyte-keyd
/usr/bin/frostbyte-gpu-run
/usr/lib/systemd/system/frostbyte-daemon.service
/usr/lib/systemd/system/frostbyte-keyd.service
/usr/lib/systemd/system/frostbyte-update@.service
/usr/lib/systemd/system/frostbyte-update.timer
/usr/lib/systemd/system/timers.target.wants/frostbyte-update.timer
/usr/share/applications/frostbyte.desktop
/usr/share/pixmaps/frostbyte.svg
/usr/share/icons/hicolor/scalable/apps/frostbyte.svg
/usr/share/icons/hicolor/16x16/apps/frostbyte.png
/usr/share/icons/hicolor/24x24/apps/frostbyte.png
/usr/share/icons/hicolor/32x32/apps/frostbyte.png
/usr/share/icons/hicolor/48x48/apps/frostbyte.png
/usr/share/icons/hicolor/64x64/apps/frostbyte.png
/usr/share/icons/hicolor/96x96/apps/frostbyte.png
/usr/share/icons/hicolor/128x128/apps/frostbyte.png
/usr/share/icons/hicolor/256x256/apps/frostbyte.png
/usr/share/icons/hicolor/512x512/apps/frostbyte.png
/usr/share/frostbyte/frostbyte.conf
/usr/src/%{drv_name}-%{drv_ver}

%changelog
* Wed Dec 16 2026 Vanguard Arts SRL <https://vanguardarts.vip/> - 1.9.0-1
- Optional updates from signed GitHub releases.

* Wed Dec 16 2026 FrostByte Contributors <VanguardArts@users.noreply.github.com> - 1.8.0-1
- Keyboard colors, USB charging, LCD overdrive, boot sound, calibration.
- Only users at the laptop and administrators can change settings.

* Wed Dec 16 2026 FrostByte Contributors <VanguardArts@users.noreply.github.com> - 1.7.1-1
- Remove the DKMS driver on uninstall; report driver build failures.

* Sat Nov 21 2026 Vanguard Arts SRL <https://vanguardarts.vip/> - 1.7.0-1
* Wed Nov 18 2026 FrostByte Contributors <VanguardArts@users.noreply.github.com> - 1.5.2-1
- Initial RPM packaging; mirrors the Debian package file layout.
