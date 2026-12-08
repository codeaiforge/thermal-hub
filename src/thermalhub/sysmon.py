# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""Read-only host metrics from /proc and /sys (no extra dependencies)."""

import glob
import os
import re
import time

from .util import hwmon_chips, natural_key, read_text


def find_cpu_sensor(pref="auto"):
    """Return (path, label) of a CPU temperature *_input file."""
    wanted = ["k10temp", "zenpower", "coretemp", "cpu_thermal"] if pref == "auto" else [pref]
    found = {}
    for d, name, _key in hwmon_chips():
        if name in wanted and name not in found:
            found[name] = d
    for name in wanted:
        d = found.get(name)
        if not d:
            continue
        inputs = sorted(glob.glob(os.path.join(d, "temp*_input")), key=natural_key)
        for inp in inputs:
            label = read_text(inp.replace("_input", "_label")) or ""
            if label in ("Tctl", "Tdie", "Package id 0"):
                return inp, f"{name}/{label}"
        if inputs:
            return inputs[0], name
    return None, None


class SystemMonitor:
    """Read-only host metrics from /proc and /sys (no extra dependencies)."""

    def __init__(self):
        self.prev_cpu = None
        self.prev_net = None
        self.prev_t = None
        u = os.uname()
        self.static = {
            "hostname": u.nodename,
            "kernel": u.release,
            "model": self._cpu_model(),
            "threads": os.cpu_count() or 0,
            "os": self._os_name(),
        }
        self.data = {}

    @staticmethod
    def _cpu_model():
        try:
            with open("/proc/cpuinfo") as f:
                for line in f:
                    if line.startswith("model name"):
                        return re.sub(r"\s+", " ", line.split(":", 1)[1]).strip()
        except OSError:
            pass
        return "CPU"

    @staticmethod
    def _os_name():
        try:
            with open("/etc/os-release") as f:
                for line in f:
                    if line.startswith("PRETTY_NAME="):
                        return line.split("=", 1)[1].strip().strip('"')
        except OSError:
            pass
        return "Linux"

    @staticmethod
    def _cpu_times():
        out = []
        with open("/proc/stat") as f:
            for line in f:
                if not line.startswith("cpu"):
                    break
                v = [int(x) for x in line.split()[1:]]
                idle = v[3] + (v[4] if len(v) > 4 else 0)
                out.append((sum(v[:8]), idle))
        return out

    @staticmethod
    def _net_bytes():
        rx = tx = 0
        with open("/proc/net/dev") as f:
            for line in f.readlines()[2:]:
                name, rest = line.split(":", 1)
                name = name.strip()
                if name == "lo" or name.startswith(("veth", "docker", "br-", "virbr")):
                    continue
                v = rest.split()
                rx += int(v[0])
                tx += int(v[8])
        return rx, tx

    @staticmethod
    def _meminfo():
        m = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                m[k] = int(v.split()[0]) * 1024
        return m

    @staticmethod
    def _freqs():
        fs = []
        for p in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"):
            v = read_text(p)
            if v and v.isdigit():
                fs.append(int(v) / 1000)
        return fs

    def _sensors(self):
        temps, fans = [], []
        for d, chip, key in hwmon_chips():
            if chip.startswith("nzxt"):
                continue  # already shown by the device cards
            for inp in sorted(glob.glob(os.path.join(d, "temp*_input")), key=natural_key):
                v = read_text(inp)
                if not v or not v.lstrip("-").isdigit():
                    continue
                t = int(v) / 1000
                if not -20 < t < 125:
                    continue
                n = os.path.basename(inp).split("_")[0]
                label = read_text(inp.replace("_input", "_label")) or n
                temps.append({"id": f"hwt:{key}:{n}", "chip": chip, "label": label, "value": round(t, 1)})
            for inp in sorted(glob.glob(os.path.join(d, "fan*_input")), key=natural_key):
                v = read_text(inp)
                if not v or not v.isdigit():
                    continue
                n = os.path.basename(inp).split("_")[0]
                label = read_text(inp.replace("_input", "_label")) or n
                fans.append({"chip": chip, "label": label, "rpm": int(v)})
        return temps, fans

    def sample(self):
        now = time.monotonic()
        d = dict(self.static)
        try:
            cur = self._cpu_times()
            if self.prev_cpu and len(self.prev_cpu) == len(cur):
                pct = []
                for (t0, i0), (t1, i1) in zip(self.prev_cpu, cur, strict=True):
                    dt = t1 - t0
                    pct.append(round(100 * (1 - (i1 - i0) / dt), 1) if dt > 0 else 0.0)
                d["cpu_total"], d["cpu_cores"] = pct[0], pct[1:]
            self.prev_cpu = cur
        except OSError:
            pass
        try:
            m = self._meminfo()
            d["mem"] = {
                "total": m["MemTotal"],
                "available": m.get("MemAvailable", m.get("MemFree", 0)),
                "cached": m.get("Cached", 0) + m.get("Buffers", 0),
                "swap_total": m.get("SwapTotal", 0),
                "swap_free": m.get("SwapFree", 0),
            }
        except (OSError, KeyError):
            pass
        try:
            rx, tx = self._net_bytes()
            if self.prev_net and self.prev_t:
                dt = now - self.prev_t
                d["net"] = {"rx": max(0, (rx - self.prev_net[0]) / dt), "tx": max(0, (tx - self.prev_net[1]) / dt)}
            self.prev_net = (rx, tx)
        except OSError:
            pass
        try:
            st = os.statvfs("/")
            d["disk"] = {"total": st.f_blocks * st.f_frsize, "free": st.f_bavail * st.f_frsize}
        except OSError:
            pass
        try:
            d["load"] = [round(x, 2) for x in os.getloadavg()]
        except OSError:
            pass
        up = read_text("/proc/uptime")
        if up:
            d["uptime"] = int(float(up.split()[0]))
        busy = read_text(next(iter(sorted(glob.glob("/sys/class/drm/card*/device/gpu_busy_percent"))), ""))
        if busy and busy.isdigit():
            d["gpu_busy"] = int(busy)  # AMD (and newer Intel) GPU load
        fs = self._freqs()
        if fs:
            d["freq"] = {"avg": round(sum(fs) / len(fs)), "max": round(max(fs))}
        d["temps"], d["fans"] = self._sensors()
        self.prev_t = now
        self.data = d
