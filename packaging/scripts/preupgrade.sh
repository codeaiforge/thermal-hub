#!/bin/sh
systemctl stop thermalhub.service >/dev/null 2>&1 || true
exit 0
