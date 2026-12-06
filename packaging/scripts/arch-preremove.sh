#!/bin/sh
# Arch pre_remove: only called on removal (upgrades use preupgrade.sh).
systemctl disable --now thermalhub.service >/dev/null 2>&1 || true
exit 0
