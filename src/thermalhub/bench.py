# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""#43: a repeatable cooling test. Fans and pump at fixed duties, the PC left to settle at idle, then
a fixed CPU load for a fixed time; the idle and loaded temperatures, their differences and how fast
the coolant rose are kept, and compared with earlier runs made the same way.

Bench is the state machine (no hardware, no clock of its own: the controller calls tick() each pass).
The controller holds the fans, starts and stops the load, and aborts on anything unsafe.
"""

import glob
import os
import shutil
import signal
import statistics
import subprocess
import sys

SAMPLE = 10  # seconds between samples
SETTLE_MIN = 120  # idle at the fixed duties at least this long
SETTLE_MAX = 600  # and at most: then the load starts anyway (or the PC is too busy)
STEADY = 60  # the last this many seconds of a phase are its result
BUSY = 20  # % CPU: above this on average the PC isn't idle
RUNS_KEPT = 20
HOT = 15  # seconds at or over the CPU limit before stopping: package temperatures spike for a second
# under a full load (one 96 °C reading stopped a real run on an i9-10900K), and the CPU throttles itself
HOT_HARD = 5  # °C over the limit (the sensor's critical temperature): stop at once

# The built-in load when stress-ng isn't installed: a busy loop per CPU thread, each ending by itself
# after `end` even if orphaned. Not lighter, just different: on an i9-10900K it ran 4 °C warmer than
# matrixprod (fft was 10 °C warmer, within 2 °C of the abort limit, so matrixprod: steady, not
# hottest). stress-ng's load doesn't change with the Python version, and runs are only compared
# with runs on the same load.
BUILTIN = """
import os, sys, time
end = time.time() + float(sys.argv[1])
for _ in range(int(sys.argv[2]) - 1):
    if os.fork() == 0:
        break
x = 1.0
while time.time() < end:
    for _ in range(200000):
        x = x * 1.0000001 % 3.7
"""


def cores():
    """Physical cores (threads sharing a core list it once), or None if the kernel doesn't say."""
    try:
        return len({open(p).read() for p in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/topology/core_cpus_list")}) or None
    except OSError:
        return None


def load_command(seconds, half=False):
    """(command, name) for the CPU load: stress-ng if installed, else the built-in one. `half`: one
    worker on each of half the physical cores, for a CPU the cooling can't hold at full load. Less heat,
    not half: the cores left running boost higher. On an i9-10900K (10 cores, 20 threads) CPU over
    coolant was ~35 °C at 20 workers, ~34 at 10 (half the threads still keeps every core busy) and ~29
    at 5. The name differs, so runs on different loads are never compared."""
    n = os.cpu_count() or 1
    n, tail = (max(1, (cores() or n // 2) // 2), ", half the cores") if half else (n, "")
    if shutil.which("stress-ng"):
        cmd = ["stress-ng", "--cpu", str(n), "--cpu-method", "matrixprod", "--timeout", f"{int(seconds)}s", "--quiet"]
        return cmd, "stress-ng matrixprod" + tail
    return [sys.executable, "-c", BUILTIN, str(int(seconds)), str(n)], "built-in" + tail


def start_load(seconds, half=False):
    """The load in its own process group (one kill stops all of it) at nice 10, so the control loop
    always gets the CPU first. Its own time limit ends it even if ThermalHub dies. `nice` rather than
    preexec_fn, which isn't safe in a program with threads."""
    cmd, name = load_command(seconds, half)
    proc = subprocess.Popen(
        ["nice", "-n", "10", *cmd],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd="/tmp" if os.path.isdir("/tmp") else "/",
        start_new_session=True,
    )
    return proc, name


def stop_load(proc):
    if proc and proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 1) if xs else None


def _mid(xs):
    """Temperatures: the median, so an idle desktop's few-second spikes (a browser tab, a cron job)
    don't move the idle result the way they move an average."""
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 1) if xs else None


class Bench:
    def __init__(self, params, now):
        self.p = params  # duration (s), fan_duty, pump_duty, coolant, air (source ids or None), cpu_limit
        self.phase, self.t0, self.load_at = "settle", now, None
        self.samples = []  # [t (s from start), cpu, coolant, air, cpu load %]
        self.next_sample = now
        self.load_name = None
        self.idle = None
        self.note = None
        self.last = now  # the latest tick: results are from the loop's clock, never another
        self.hot_since = None

    def elapsed(self, now):
        return now - self.t0

    def tick(self, now, cpu, coolant, air, busy):
        """One pass. Returns None, "load" (start the load now), "done", or ("abort", why)."""
        self.last = now
        if cpu is None:
            return ("abort", "the CPU temperature has no reading")
        lim = self.p["cpu_limit"]
        if cpu >= lim:
            self.hot_since = now if self.hot_since is None else self.hot_since
            if cpu >= lim + HOT_HARD:
                return ("abort", f"the CPU reached {cpu:.0f} °C (the limit is {lim} °C)")
            if now - self.hot_since >= HOT:
                return ("abort", f"the CPU stayed at {lim} °C or more for {HOT} s (the limit; it read {cpu:.0f} °C)")
        else:
            self.hot_since = None
        if self.p["coolant"] and coolant is None:
            return ("abort", "the coolant temperature has no reading")
        if now >= self.next_sample:
            self.samples.append([round(now - self.t0), cpu, coolant, air, busy])
            self.next_sample = now + SAMPLE
        t = now - self.t0
        if self.phase == "settle":
            if t >= SETTLE_MIN:
                recent = [s for s in self.samples if s[0] >= t - SETTLE_MIN]
                # Steady: the last minute's median close to the minute before's. Not a range: an idle
                # desktop's CPU jumps 20 °C every few seconds without warming up or cooling down.
                key = 2 if self.p["coolant"] else 1
                last = _mid(s[key] for s in recent if s[0] >= t - STEADY)
                before = _mid(s[key] for s in recent if s[0] < t - STEADY)
                calm = last is not None and before is not None and abs(last - before) <= (0.3 if self.p["coolant"] else 1.5)
                idle = (_mean(s[4] for s in recent) or 0) < BUSY
                if (calm and idle) or t >= SETTLE_MAX:
                    if not idle:
                        return (
                            "abort",
                            f"the PC isn't idle (CPU {_mean(s[4] for s in recent):.0f} % busy): close what's running",
                        )
                    if not calm:
                        self.note = (
                            "the coolant was still changing when the load started"
                            if self.p["coolant"]
                            else "the CPU was still changing when the load started"
                        )
                    self.idle = self._steady(t)
                    self.phase, self.load_at = "load", now
                    return "load"
            return None
        if now - self.load_at >= self.p["duration"]:
            self.phase = "done"
            return "done"
        return None

    def _steady(self, t):
        rows = [s for s in self.samples if s[0] >= t - STEADY]
        return {"cpu": _mid(s[1] for s in rows), "coolant": _mid(s[2] for s in rows), "air": _mid(s[3] for s in rows)}

    def result(self, at):
        """The run, for the state file: what was set, idle and loaded temperatures, the differences."""
        t = self.last - self.t0
        load = self._steady(t)
        idle = self.idle or {}
        run = {
            "at": int(at),
            "load": self.load_name,
            "duration": self.p["duration"],
            "fan_duty": self.p["fan_duty"],
            "pump_duty": self.p["pump_duty"],
            "coolant_source": self.p["coolant"],
            "air_source": self.p["air"],
            "idle": idle,
            "loaded": load,
            "cpu_over_coolant": _diff(load["cpu"], load["coolant"]),
            "coolant_over_air": _diff(load["coolant"], load["air"]),
            "cpu_over_air": _diff(load["cpu"], load["air"]),
            "coolant_rise": _diff(load["coolant"], idle.get("coolant")),
            "cpu_rise": _diff(load["cpu"], idle.get("cpu")),
            "coolant_63_s": self._tau(idle.get("coolant"), load["coolant"]),
            "note": self.note,
            "samples": self.samples,
        }
        return run

    def _tau(self, idle, loaded):
        """Seconds after the load started until the coolant made 63 % of its rise (one time constant)."""
        if idle is None or loaded is None or loaded - idle < 1:
            return None
        goal = idle + 0.63 * (loaded - idle)
        start = self.load_at - self.t0
        for s in self.samples:
            if s[0] >= start and s[2] is not None and s[2] >= goal:
                return round(s[0] - start)
        return None

    def progress(self, now):
        t = now - self.t0
        if self.phase == "settle":
            left = None  # until it's calm, at most SETTLE_MAX
            text = f"Letting the PC settle at idle: {int(t)} s (at least {SETTLE_MIN} s, at most {SETTLE_MAX} s)"
        else:
            left = max(0, round(self.p["duration"] - (now - self.load_at)))
            text = f"Under load ({self.load_name}): {left} s left"
        return {"phase": self.phase, "elapsed": round(t), "left": left, "text": text, "samples": self.samples[-60:]}


def _diff(a, b):
    return None if a is None or b is None else round(a - b, 1)


MEASURES = (  # (name in a comparison, where in a run)
    ("cpu", "loaded.cpu"),
    ("coolant", "loaded.coolant"),
    ("cpu_over_coolant", "cpu_over_coolant"),
    ("coolant_over_air", "coolant_over_air"),
    ("cpu_over_air", "cpu_over_air"),
)


def compare(run, runs):
    """The run against the first and the latest earlier run made the same way (load, duration, duties,
    sources): how much warmer each measure is now. Differences over the air are the fair ones, because
    the room's temperature moves everything else."""
    same = [
        r
        for r in runs
        if r is not run
        and not r.get("aborted")
        and all(r.get(k) == run.get(k) for k in ("load", "duration", "fan_duty", "pump_duty", "coolant_source", "air_source"))
    ]
    if not same:
        return None
    out = {}
    for label, other in (("first", same[0]), ("previous", same[-1])):
        out[label] = {"at": other["at"], **{k: _diff(_get(run, path), _get(other, path)) for k, path in MEASURES}}
    return out


def _get(r, key):
    a, _, b = key.partition(".")
    return (r.get(a) or {}).get(b) if b else r.get(a)
