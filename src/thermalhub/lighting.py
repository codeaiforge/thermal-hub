# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""Temperature colours: a sensor reading picks a colour along 2-3 stops spread over a range."""


def temp_hex(cfg, t):
    """cfg: {"colors": ["#rrggbb", ...2-3], "range": [low, high]}. Below low the first colour,
    above high the last, blended in between. Returns "#rrggbb"."""
    cols = [[int(c[i : i + 2], 16) for i in (1, 3, 5)] for c in cfg["colors"]]
    lo, hi = cfg["range"]
    x = min(1.0, max(0.0, (t - lo) / (hi - lo))) * (len(cols) - 1)
    i = min(int(x), len(cols) - 2)
    f = x - i
    return "#" + "".join(f"{round(a + (b - a) * f):02x}" for a, b in zip(cols[i], cols[i + 1], strict=True))


if __name__ == "__main__":
    c = {"colors": ["#0000ff", "#00ff00", "#ff0000"], "range": [40, 80]}
    assert temp_hex(c, 20) == "#0000ff" and temp_hex(c, 60) == "#00ff00" and temp_hex(c, 99) == "#ff0000"
    assert temp_hex(c, 50) == "#008080"
    print("ok")
