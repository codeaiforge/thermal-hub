#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
#
# Removes a ThermalHub install made with install.sh. Fans are handed back to the BIOS/driver
# when the service stops (ExecStopPost).
# Keeps /etc/thermalhub (token), /var/lib/thermalhub (settings, presets) and installed packages.
# Installed from a .deb/.rpm/Arch package? Remove it with your package manager instead.
set -euo pipefail
[ "$EUID" -eq 0 ] || exec sudo -- "$0" "$@"

if { command -v dpkg >/dev/null && dpkg -S /opt/thermalhub/bin/thermalhub >/dev/null 2>&1; } ||
   { command -v rpm >/dev/null && rpm -qf /opt/thermalhub/bin/thermalhub >/dev/null 2>&1; } ||
   { command -v pacman >/dev/null && pacman -Qo /opt/thermalhub/bin/thermalhub >/dev/null 2>&1; }; then
  echo "ThermalHub was installed as a package. Remove it with your package manager, e.g.:"
  echo "  sudo apt remove thermalhub    |    sudo dnf remove thermalhub    |    sudo pacman -R thermalhub"
  exit 1
fi

systemctl disable --now thermalhub.service 2>/dev/null || true
rm -rf /etc/systemd/system/thermalhub.service /etc/systemd/system/thermalhub.service.d
rm -f /usr/lib/systemd/system-sleep/thermalhub /usr/local/bin/thermalhub /usr/local/sbin/thermalhub-setup
rm -f /etc/udev/rules.d/70-thermalhub.rules /etc/udev/rules.d/71-thermalhub-hwmon.rules /etc/udev/rules.d/99-thermalhub-acl.rules
rm -f /etc/modules-load.d/thermalhub.conf   # modules stay loaded until reboot
# An out-of-tree fan driver built by thermalhub-setup --fan-driver: kernel code we added, so it goes too.
if [ -f /etc/thermalhub/fan-driver ] && read -r name ver < /etc/thermalhub/fan-driver; then
  dkms remove -m "$name" -v "$ver" --all >/dev/null 2>&1 || true
  rm -rf "/usr/src/$name-$ver" "/etc/modprobe.d/thermalhub-$name.conf" /etc/thermalhub/fan-driver
  echo "Removed the $name fan driver; the kernel's own driver is back after a reboot."
fi
systemctl daemon-reload
udevadm control --reload

U="${SUDO_USER:-}"
if [ -n "$U" ] && [ "$U" != root ]; then
  H="$(getent passwd "$U" | cut -d: -f6)"; ID="$(id -u "$U")"
  sudo -u "$U" XDG_RUNTIME_DIR="/run/user/$ID" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$ID/bus" \
    systemctl --user disable --now openrgb-server.service 2>/dev/null || true
  rm -f "$H/.config/systemd/user/openrgb-server.service" "$H/.config/systemd/user/default.target.wants/openrgb-server.service"
fi

rm -rf /opt/thermalhub
echo "ThermalHub removed. Kept /etc/thermalhub (token) and /var/lib/thermalhub (settings, presets)."
echo "Remove them too with: sudo rm -rf /etc/thermalhub /var/lib/thermalhub && sudo userdel thermalhub"
echo "OpenRGB and lm-sensors stay installed."
