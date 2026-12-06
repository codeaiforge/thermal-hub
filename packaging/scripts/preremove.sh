#!/bin/sh
# deb: remove|upgrade|deconfigure|failed-upgrade ; rpm: 0 = erase, 1 = upgrade.
# Stopping runs ExecStopPost, which hands every fan back to the BIOS/driver.
case "$1" in
  remove|deconfigure|0) systemctl disable --now thermalhub.service >/dev/null 2>&1 || true ;;
  1) ;;   # rpm upgrade: the new package's postinstall already ran and restarted the service
  *) systemctl stop thermalhub.service >/dev/null 2>&1 || true ;;
esac
exit 0
