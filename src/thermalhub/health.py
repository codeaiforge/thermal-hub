# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""Cooling health: does a fan or pump still turn as fast as it used to at the same duty, and does
the coolant still idle as cool as it used to?

Each minute a channel holds a steady duty gives one sample: its median rpm at that duty, grouped in
BUCKET % steps. The first BASE_N samples in a step are its baseline; later samples feed a slow
average. A fan that clogs with dust or wears out turns slower at the same duty. Coolant works the
same way with one "idle" step: its temperature while the CPU is idle.

The store is a plain dict kept in the state file, so baselines survive restarts and upgrades.
ponytail: one baseline per duty step, never re-learned on its own; Reset re-learns (new fan).
"""

STEADY = 60  # seconds of steady duty (or idle CPU) per sample
IDLE_AFTER = 300  # coolant: seconds of idle CPU before samples count
IDLE_CPU = 10  # % CPU usage that counts as idle
BUCKET = 5  # % duty steps
TOL = 2  # a sample counts only within this many % of a step
BASE_N = 20  # samples that make a baseline
RECENT_N = 20  # samples after the baseline before it is judged
ALPHA = 0.05  # weight of a new sample in the recent average (about the last 20 samples)
SLOWER = {"pump": 0.10}  # fraction slower than the baseline that alerts
SLOWER_DEFAULT = 0.15
WARMER = 6.0  # °C warmer coolant at idle that alerts
CLEAR = 0.6  # an alert clears below this share of its threshold


class Health:
    def __init__(self, store):
        self.store = store  # {id: {step: {"n", "sum", "base", "recent", "rn", "since"}}}
        self.steady = {}

    def _sample(self, key, step, v, now):
        e = self.store.setdefault(key, {}).setdefault(
            step, {"n": 0, "sum": 0.0, "base": None, "recent": None, "rn": 0, "since": round(now)}
        )
        if e["base"] is None:
            e["n"] += 1
            e["sum"] += v
            if e["n"] >= BASE_N:
                e["base"] = e["recent"] = round(e["sum"] / e["n"], 1)
        else:
            e["recent"] = round(e["recent"] + ALPHA * (v - e["recent"]), 2)
            e["rn"] += 1

    def add(self, key, duty, rpm, now):
        """One reading of a fan or pump. Returns True when it completed a sample."""
        if duty is None or not rpm:
            self.steady.pop(key, None)
            return False
        s = self.steady.get(key)
        if not s or abs(duty - s["duty"]) > 1:
            self.steady[key] = {"duty": duty, "since": now, "vals": [rpm]}
            return False
        s["vals"].append(rpm)
        if now - s["since"] < STEADY:
            return False
        self.steady[key] = {"duty": duty, "since": now, "vals": []}
        step = round(s["duty"] / BUCKET) * BUCKET
        if abs(s["duty"] - step) > TOL:
            return False
        self._sample(key, str(step), sorted(s["vals"])[len(s["vals"]) // 2], now)
        return True

    def add_idle(self, key, temp, cpu, now):
        """One coolant reading with the CPU usage. Returns True when it completed a sample."""
        if temp is None or cpu is None or cpu >= IDLE_CPU:
            self.steady.pop(key, None)
            return False
        s = self.steady.setdefault(key, {"since": now + IDLE_AFTER, "vals": []})
        if now < s["since"]:
            return False
        s["vals"].append(temp)
        if now - s["since"] < STEADY:
            return False
        self._sample(key, "idle", sorted(s["vals"])[len(s["vals"]) // 2], now)
        s["since"], s["vals"] = now, []
        return True

    def seed(self, key, table, now):
        """A calibration's duty -> rpm table becomes the baseline of steps that have none yet."""
        for duty, rpm in table:
            if rpm and duty % BUCKET == 0:
                e = self.store.setdefault(key, {}).setdefault(
                    str(duty), {"n": 0, "sum": 0.0, "base": None, "recent": None, "rn": 0, "since": round(now)}
                )
                if e["base"] is None:
                    e.update(n=BASE_N, sum=float(rpm) * BASE_N, base=float(rpm), recent=float(rpm))

    def reset(self, key):
        self.store.pop(key, None)
        self.steady.pop(key, None)

    def status(self, key):
        """None (nothing yet), {"learning": samples of BASE_N}, or the judged step closest to its
        median change: {"step", "base", "recent", "change"} (change: fraction for rpm, °C for coolant)."""
        steps = self.store.get(key)
        if not steps:
            return None
        judged = [(s, e) for s, e in steps.items() if e["base"] is not None and e["rn"] >= RECENT_N]
        if not judged:
            best = max(steps.values(), key=lambda e: (e["base"] is not None, e["n"] + e["rn"]))
            done = best["n"] if best["base"] is None else BASE_N + best["rn"]
            return {"learning": done, "of": BASE_N + RECENT_N}
        if key.startswith("coolant:"):
            change = lambda e: e["recent"] - e["base"]  # noqa: E731
        else:
            change = lambda e: e["recent"] / e["base"] - 1  # noqa: E731
        judged.sort(key=lambda se: change(se[1]))
        s, e = judged[len(judged) // 2]  # the median step: one odd step doesn't decide
        return {"step": s, "base": e["base"], "recent": round(e["recent"], 1), "change": round(change(e), 3)}
