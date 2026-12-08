#!/bin/sh
# Let the 'thermalhub' service group write fan PWM controls of one hwmon chip.
# Usage: hwmon-perms.sh /sys/class/hwmon/hwmonN   (udev passes /sys%p)
d="$1"
name=$(cat "$d/name" 2>/dev/null)
case "$name" in nzxt*) exit 0 ;; esac   # NZXT kernel drivers: liquidctl owns those devices
# fan_control_watchdog: the out-of-tree nct6687d driver's lease, renewed by ThermalHub
for f in "$d"/pwm[0-9] "$d"/pwm[0-9][0-9] "$d"/pwm[0-9]_enable "$d"/pwm[0-9][0-9]_enable "$d"/fan_control_watchdog; do
  [ -e "$f" ] || continue
  chgrp thermalhub "$f" && chmod g+w "$f"
done
exit 0
