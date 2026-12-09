# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""Small shared helpers."""

import os
import re
import socket


class ApiError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.code = code


def sd_notify(msg):
    """Tell systemd (Type=notify) READY=1 or WATCHDOG=1; does nothing when not run by systemd."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr[0] == "@":
        addr = "\0" + addr[1:]  # abstract socket
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(msg.encode(), addr)
    except OSError:
        pass  # a missed ping is what the watchdog is for


def read_text(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def write_text(path, value):
    with open(path, "w") as f:
        f.write(str(value))


def interpolate(points, x):
    pts = sorted(points)
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:], strict=False):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return pts[-1][1]


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def natural_key(s):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def jsonable(v):
    if isinstance(v, float):
        return round(v, 1)
    if isinstance(v, (int, str, bool)) or v is None:
        return v
    return str(v)


def hwmon_chips():
    """Yield (path, name, stable_key) for every hwmon chip.

    hwmonN numbers can change between boots; the key uses the chip name and the
    underlying device (e.g. nct6775.656, 0000:03:00.0) so saved settings survive.
    """
    import glob

    root = os.environ.get("THERMALHUB_HWMON", "/sys/class/hwmon")  # override only for tests
    for d in sorted(glob.glob(os.path.join(root, "hwmon*")), key=natural_key):
        name = read_text(os.path.join(d, "name")) or "hwmon"
        dev = os.path.realpath(os.path.join(d, "device"))
        base = os.path.basename(dev) if os.path.exists(os.path.join(d, "device")) else os.path.basename(d)
        yield d, name, f"{name}.{base}"


class Ema:
    """Smoothed temperature: reacts quickly to rises, slowly to drops."""

    def __init__(self):
        self.value = None

    def update(self, x):
        if x is None:
            self.value = None
        elif self.value is None:
            self.value = x
        elif x > self.value:
            self.value = 0.6 * x + 0.4 * self.value
        else:
            self.value = 0.2 * x + 0.8 * self.value
        return self.value
