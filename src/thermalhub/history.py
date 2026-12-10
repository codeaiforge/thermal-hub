# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""Server-side history and Prometheus metrics.

One sample every STEP seconds (temperatures, and rpm and duty per channel), kept for KEEP seconds.
ponytail: in memory only, so a restart starts a new history; persist it if users ask.
"""

import csv
import io
from collections import deque

STEP = 10
KEEP = 24 * 3600


class History:
    def __init__(self):
        self.rows = deque(maxlen=KEEP // STEP)
        self.last = None

    def add(self, now, values):
        """values: {column: number or None}. Ignored until STEP s after the previous sample."""
        if self.last is not None and now - self.last < STEP:
            return False
        self.last = now
        self.rows.append((round(now), {k: round(float(v), 1) for k, v in values.items() if v is not None}))
        return True

    def query(self, minutes=60, cols=None):
        """{"columns": ["t", ...], "rows": [[t, ...], ...]} for the last `minutes`. `cols` keeps only
        columns that equal or start with one of the given names."""
        cutoff = (self.rows[-1][0] if self.rows else 0) - minutes * 60
        rows = [r for r in self.rows if r[0] > cutoff]
        names = sorted({k for _, d in rows for k in d})
        if cols:
            names = [n for n in names if any(n == c or n.startswith(c) for c in cols)]
        return {"columns": ["t", *names], "rows": [[t, *(d.get(n) for n in names)] for t, d in rows]}

    def csv(self, minutes=60):
        q = self.query(minutes)
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(q["columns"])
        w.writerows(q["rows"])
        return out.getvalue()


def _label(v):
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def prometheus(sources, readings, labels, alerts):
    """Prometheus text format: temperatures, rpm and duty per channel, active alerts."""
    out = [
        "# HELP thermalhub_temperature_celsius Temperature source reading.",
        "# TYPE thermalhub_temperature_celsius gauge",
    ]
    for s in sources:
        if s.get("value") is not None:
            out.append(f'thermalhub_temperature_celsius{{source="{_label(s["id"])}",label="{_label(s["label"])}"}} {s["value"]}')
    for metric, key, help_ in (("fan_rpm", "rpm", "Fan or pump speed."), ("fan_duty_percent", "duty", "Fan or pump duty.")):
        out += [f"# HELP thermalhub_{metric} {help_}", f"# TYPE thermalhub_{metric} gauge"]
        for cid, r in readings.items():
            if r.get(key) is not None:
                out.append(f'thermalhub_{metric}{{channel="{_label(cid)}",label="{_label(labels.get(cid, cid))}"}} {r[key]}')
    out += [
        "# HELP thermalhub_alerts_active Active alerts of any kind.",
        "# TYPE thermalhub_alerts_active gauge",
        f"thermalhub_alerts_active {len(alerts)}",
    ]
    return "\n".join(out) + "\n"
