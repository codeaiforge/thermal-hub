#!/bin/sh
# deb: remove|purge|upgrade|... ; rpm: 0 = erase, 1 = upgrade ; Arch: post_remove.
# On removal, delete what setup created outside the package. Settings and the token stay
# (/etc/thermalhub, /var/lib/thermalhub) unless the Debian package is purged.
case "$1" in
  upgrade|failed-upgrade|abort-install|abort-upgrade|disappear|1) exit 0 ;;
esac
rm -rf /opt/thermalhub/venv
find /opt/thermalhub -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
find /opt/thermalhub -depth -type d -empty -delete 2>/dev/null || true
rm -f /etc/modules-load.d/thermalhub.conf
# An out-of-tree fan driver built by thermalhub-setup --fan-driver: kernel code we added, so it goes too.
if [ -f /etc/thermalhub/fan-driver ] && read -r name ver < /etc/thermalhub/fan-driver; then
  dkms remove -m "$name" -v "$ver" --all >/dev/null 2>&1 || true
  rm -rf "/usr/src/$name-$ver" "/etc/modprobe.d/thermalhub-$name.conf" /etc/thermalhub/fan-driver
  echo "Removed the $name fan driver; the kernel's own driver is back after a reboot."
fi
rm -rf /etc/systemd/system/thermalhub.service.d
systemctl daemon-reload >/dev/null 2>&1 || true
udevadm control --reload >/dev/null 2>&1 || true
if [ "$1" = "purge" ]; then
  rm -rf /etc/thermalhub /var/lib/thermalhub
  userdel thermalhub >/dev/null 2>&1 || true
  groupdel thermalhub >/dev/null 2>&1 || true
fi
exit 0
