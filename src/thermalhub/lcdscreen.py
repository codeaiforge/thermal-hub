# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""Draws sensor screens for a round pump LCD: one to three temperatures, stacked."""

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
    top, row = h * 0.17, h * 0.66 / n  # rows stay inside the round screen
    for i, (label, t) in enumerate(values):
        cy = top + row * (i + 0.5)
        big = ImageFont.load_default(size=max(10, int(row * (0.62 if n == 1 else 0.52))))
        small = ImageFont.load_default(size=max(8, int(row * (0.16 if n == 1 else 0.22))))
        text = "--" if t is None else f"{t:.0f}°"
        d.text((w / 2, cy + row * 0.12), text, font=big, fill=colour(t), anchor="mm")
        d.text((w / 2, cy - row * (0.36 if n == 1 else 0.33)), label, font=small, fill=GREY, anchor="mm")
    return im
