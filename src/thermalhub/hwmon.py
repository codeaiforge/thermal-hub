# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""Linux hwmon PWM backend: motherboard fan headers (nct67xx, it87, …) and AMD GPU fans (amdgpu).

Safety rules
  * A header is only touched once the user picks fixed/curve for it. Until then it stays "auto".
  * Before the first write the original pwmN_enable value is saved (in memory and in the state
    file), so it can be restored on stop — even after a crash, via `bridge.py --release`.
  * If the saved value was already manual (1), a known automatic mode for the chip is used; if none
    is known the header is left at 100 %.
  * Chips with a fan-control watchdog (the out-of-tree nct6687d driver) get a lease, renewed from
    the main loop while we control a header: if the loop hangs, the driver hands the fans back to
    the BIOS by itself. The systemd stop hook only covers a process that exits.
"""

import glob
import logging
import os
import re

from .channels import Channel
from .util import hwmon_chips, natural_key, read_text, write_text

log = logging.getLogger("thermalhub.hwmon")

# Automatic pwmN_enable value per chip family, used when the saved original was manual.
# nct6687 (out-of-tree nct6687d driver) refuses 5; prefixes are tried in order, so it comes first.
AUTO_ENABLE = {"amdgpu": 2, "nct6687": 2, "nct": 5, "it87": 2, "it8": 2, "f71": 2, "w83": 2, "dell_smm": 2}
MOTHERBOARD_PREFIXES = ("nct", "it87", "it8", "f71", "w83", "asus", "gigabyte", "dell", "thinkpad")
# Header names for drivers that know them but export no fanN_label (nct6687d: MSI boards)
HEADER_NAMES = {"nct6687": ["CPU Fan", "Pump Fan"] + [f"System Fan {i}" for i in range(1, 7)]}


def _auto_value(chip):
    for prefix, v in AUTO_ENABLE.items():
        if chip.startswith(prefix):
            return v
    return None


class HwmonChannel(Channel):
    backend = "hwmon"

    def __init__(self, path, chip, key, n, group, label, kind):
        super().__init__(f"hw:{key}:pwm{n}", key, group, label, kind, 0, 100)
        self.chip = chip
        self.pwm = os.path.join(path, f"pwm{n}")
        self.enable = os.path.join(path, f"pwm{n}_enable")
        self.fan = os.path.join(path, f"fan{n}_input")
        self.original = None  # pwm_enable value before we took over
        if not os.path.exists(self.enable):
            self.writable, self.note = False, "no manual-mode control on this header"
        elif not (os.access(self.pwm, os.W_OK) and os.access(self.enable, os.W_OK)):
            self.writable, self.note = False, "no write permission (run: sudo thermalhub-setup)"
        self.modes = ["auto", "fixed", "curve", "target"] if self.writable else ["auto"]

    def read(self):
        rpm = read_text(self.fan)
        pwm = read_text(self.pwm)
        return {
            "rpm": int(rpm) if rpm and rpm.isdigit() else None,
            "duty": round(int(pwm) / 2.55) if pwm and pwm.isdigit() else None,
        }

    def mode_now(self):
        v = read_text(self.enable)
        return int(v) if v and v.lstrip("-").isdigit() else None

    def take(self, remember):
        if self.original is None:
            cur = self.mode_now()
            self.original = cur if cur is not None else 2
            remember(self.id, self.original)
        if self.mode_now() != 1:
            write_text(self.enable, 1)

    def set_fixed(self, duty, remember=lambda *_: None):
        self.take(remember)
        write_text(self.pwm, max(0, min(255, round(duty * 2.55))))

    def set_auto(self, original=None):
        orig = original if original is not None else self.original
        if orig is None:
            return  # never touched
        if orig == 1:  # was manual before us (e.g. after a crash): pick the chip's automatic mode
            orig = _auto_value(self.chip)
        if orig is None:
            write_text(self.pwm, 255)
            log.warning("%s: no known automatic mode, left at 100%%", self.id)
        else:
            write_text(self.enable, orig)
        self.original = None


class HwmonBackend:
    WATCHDOG = "fan_control_watchdog"

    def __init__(self):
        self.channels_ = []
        self.watchdog_error = None
        self.scan()

    def _chips(self):
        """{hwmon dir: [its channels]} for chips with a fan-control watchdog."""
        out = {}
        for c in self.channels_:
            d = os.path.dirname(c.pwm)
            if os.path.exists(os.path.join(d, self.WATCHDOG)):
                out.setdefault(d, []).append(c)
        return out

    def feed(self, seconds):
        """Renew the lease on chips where we control a header and end it where we control none.
        Called once per main-loop pass, so a stuck loop lets it run out. Returns the headers, on any
        chip, found out of manual mode while we should control them: the lease ran out during a
        pause, or the BIOS/EC took them back (after resume, or on its own)."""
        for d, chans in self._chips().items():
            taken = [c for c in chans if c.original is not None]
            try:
                write_text(os.path.join(d, self.WATCHDOG), seconds if taken else 0)
                self.watchdog_error = None
            except OSError as e:
                if self.watchdog_error is None:
                    log.warning("%s: cannot renew the fan-control watchdog: %s", d, e)
                self.watchdog_error = str(e)
        return [c for c in self.channels_ if c.original is not None and c.mode_now() not in (1, None)]

    def disarm(self):
        """End every lease; call after the headers were handed back."""
        for d in self._chips():
            try:
                write_text(os.path.join(d, self.WATCHDOG), 0)
            except OSError as e:
                log.warning("%s: could not end the fan-control watchdog: %s", d, e)

    def watchdog_chips(self):
        return sorted({c.chip for cs in self._chips().values() for c in cs})

    def scan(self):
        out = []
        for path, chip, key in hwmon_chips():
            if chip.startswith("nzxt"):
                continue  # kernel driver for NZXT devices; liquidctl owns those
            pwms = [p for p in glob.glob(os.path.join(path, "pwm*")) if re.fullmatch(r"pwm\d+", os.path.basename(p))]
            if not pwms:
                continue
            if chip == "amdgpu":
                group, kind = "AMD GPU", "gpu"
            elif chip.startswith(MOTHERBOARD_PREFIXES):
                group, kind = f"Motherboard ({chip})", "case"
            else:
                group, kind = chip, "case"
            for p in sorted(pwms, key=natural_key):
                n = int(os.path.basename(p)[3:])
                label = read_text(os.path.join(path, f"fan{n}_label"))
                names = HEADER_NAMES.get(chip, [])
                if not label:
                    label = "GPU fan" if kind == "gpu" else names[n - 1] if n <= len(names) else f"Header {n}"
                out.append(HwmonChannel(path, chip, key, n, group, label, kind))
        self.channels_ = out
        if out:
            log.info(
                "hwmon: %d PWM channel(s): %s", len(out), ", ".join(f"{c.id}{'' if c.writable else ' (read-only)'}" for c in out)
            )

    def channels(self):
        return self.channels_
