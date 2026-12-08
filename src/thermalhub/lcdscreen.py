# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""Draws sensor screens for a round pump LCD: one to three temperatures, a gauge, load bars, or a
short history line. Everything stays inside the round screen and readable at 240 px."""

from PIL import Image, ImageDraw, ImageFont

GREY = (150, 156, 170)


def colour(t):
    """Cool to hot: the number's colour says at a glance whether to worry."""
    if t is None:
        return GREY
    if t < 50:
        return (90, 200, 250)
    if t < 70:
        return (255, 190, 70)
    return (255, 80, 80)


def short_label(src):
    """'CPU · Intel Core i7' -> 'CPU'; other sensors keep their own name, shortened."""
    label = src.get("label") or src.get("id", "")
    if src.get("kind") in ("cpu", "liquid", "gpu"):
        label = label.split(" · ")[0]
    return label[:14]


def render(values, size):
    """values: [(label, temperature or None)], 1 to 3 of them. Returns an RGB image of `size`."""
    w, h = size
    im = Image.new("RGB", size, (0, 0, 0))
    d = ImageDraw.Draw(im)
    n = len(values)
    top, row = h * 0.1, h * 0.8 / n  # rows fill the round screen, narrower rows near its edge
    for i, (label, t) in enumerate(values):
        cy = top + row * (i + 0.5)
        big = ImageFont.load_default(size=max(10, int(row * (0.62 if n == 1 else 0.68))))
        small = ImageFont.load_default(size=max(8, int(row * (0.13 if n == 1 else 0.25))))
        text = "--" if t is None else f"{t:.0f}°"
        d.text((w / 2, cy + row * 0.14), text, font=big, fill=colour(t), anchor="mm")
        d.text((w / 2, cy - row * (0.36 if n == 1 else 0.36)), label, font=small, fill=GREY, anchor="mm")
    return im


def _font(px):
    return ImageFont.load_default(size=max(8, int(px)))


def _temp(t):
    return "--" if t is None else f"{t:.0f}°"


def gauge(label, t, lo, hi, size):
    """One temperature as a 270° arc from lo to hi, the number in the middle."""
    w, h = size
    im = Image.new("RGB", size, (0, 0, 0))
    d = ImageDraw.Draw(im)
    m, width = w * 0.04, max(8, int(w * 0.1))
    box = (m, m, w - m, h - m)
    d.arc(box, 135, 405, fill=(45, 50, 60), width=width)
    if t is not None:
        f = min(1.0, max(0.0, (t - lo) / (hi - lo)))
        if f > 0:
            d.arc(box, 135, 135 + 270 * f, fill=colour(t), width=width)
    d.text((w / 2, h * 0.5), _temp(t), font=_font(h * 0.32), fill=colour(t), anchor="mm")
    d.text((w / 2, h * 0.75), label, font=_font(h * 0.1), fill=GREY, anchor="mm")
    return im


def load(rows, size):
    """rows: [(label, usage % or None, temperature or None)], 1 or 2: a usage bar with both numbers."""
    w, h = size
    im = Image.new("RGB", size, (0, 0, 0))
    d = ImageDraw.Draw(im)
    top, row = h * 0.12, h * 0.76 / len(rows)
    x0, x1 = w * 0.1, w * 0.9
    for i, (label, pct, t) in enumerate(rows):
        cy = top + row * (i + 0.5)
        d.text((x0, cy - row * 0.2), label, font=_font(row * 0.24), fill=GREY, anchor="lm")
        d.text((x1, cy - row * 0.2), _temp(t), font=_font(row * 0.3), fill=colour(t), anchor="rm")
        bh = row * 0.14
        d.rounded_rectangle((x0, cy, x1, cy + bh), radius=bh / 2, fill=(45, 50, 60))
        if pct:
            d.rounded_rectangle((x0, cy, x0 + (x1 - x0) * min(pct, 100) / 100, cy + bh), radius=bh / 2, fill=(139, 123, 255))
        d.text(
            (w / 2, cy + bh + row * 0.2),
            "--" if pct is None else f"{pct:.0f} %",
            font=_font(row * 0.26),
            fill=(230, 232, 238),
            anchor="mm",
        )
    return im


def history(label, t, points, minutes, size):
    """The current temperature over a line of the last `minutes` (points: oldest first, None = gap)."""
    w, h = size
    im = Image.new("RGB", size, (0, 0, 0))
    d = ImageDraw.Draw(im)
    d.text((w / 2, h * 0.12), label, font=_font(h * 0.08), fill=GREY, anchor="mm")
    d.text((w / 2, h * 0.26), _temp(t), font=_font(h * 0.2), fill=colour(t), anchor="mm")
    vals = [p for p in points if p is not None]
    x0, x1, y0, y1 = w * 0.1, w * 0.9, h * 0.44, h * 0.76
    lw = max(3, w // 60)
    d.line((x0, y1, x1, y1), fill=(45, 50, 60), width=1)
    if len(vals) >= 2:
        lo, hi = min(vals), max(vals)
        if hi - lo < 4:  # a flat line stays flat, not stretched into noise
            lo, hi = (lo + hi) / 2 - 2, (lo + hi) / 2 + 2
        line, n = [], len(points)
        for i, p in enumerate(points):
            if p is None:
                if len(line) > 1:
                    d.line(line, fill=colour(t), width=lw, joint="curve")
                line = []
                continue
            line.append((x0 + (x1 - x0) * i / max(1, n - 1), y1 - (y1 - y0) * (p - lo) / (hi - lo)))
        if len(line) > 1:
            d.line(line, fill=colour(t), width=lw, joint="curve")
        small = _font(h * 0.07)
        d.text((x0, y0 - h * 0.06), f"{hi:.0f}°", font=small, fill=GREY, anchor="lm")
        d.text((w * 0.16, y1 + h * 0.06), f"{lo:.0f}°", font=small, fill=GREY, anchor="lm")
    else:
        d.text((w / 2, (y0 + y1) / 2), "collecting…", font=_font(h * 0.07), fill=GREY, anchor="mm")
    d.text((w * 0.84, y1 + h * 0.06), f"{minutes} min", font=_font(h * 0.07), fill=GREY, anchor="rm")
    return im
