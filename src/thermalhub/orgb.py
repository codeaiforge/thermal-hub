# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""OpenRGB backend: lighting for motherboard, RAM, GPU and peripherals through OpenRGB's SDK server.

Needs OpenRGB running with its server enabled (`openrgb --server`, port 6742).
Devices whose name or vendor matches `exclude` (default: NZXT) are hidden, because liquidctl
already drives them and two programs writing to one controller collide.
"""

import copy
import logging
import time

log = logging.getLogger("thermalhub.openrgb")


class OrgbBackend:
    RETRY = 30

    def __init__(self, cfg):
        self.enabled = bool(cfg.get("enabled", True))
        self.host = cfg.get("host", "127.0.0.1")
        self.port = int(cfg.get("port", 6742))
        self.exclude = [e.lower() for e in cfg.get("exclude", ["NZXT"])]
        self.client = None
        self.error = None
        # Not 0.0: monotonic() counts from boot, so 0.0 skips the first try for RETRY s after boot.
        self.last_try = float("-inf")
        self.lib = None
        if self.enabled:
            try:
                import openrgb
                import openrgb.utils

                self.lib = openrgb
            except ImportError:
                self.error = "openrgb-python not installed"

    @property
    def connected(self):
        return self.client is not None

    def ensure(self):
        """Connect if not connected (at most every RETRY s). Returns True when newly connected."""
        if not self.enabled or self.lib is None or self.client is not None:
            return False
        if time.monotonic() - self.last_try < self.RETRY:
            return False
        self.last_try = time.monotonic()
        try:
            self.client = self.lib.OpenRGBClient(self.host, self.port, "thermalhub")
            self.error = None
            log.info("connected to OpenRGB at %s:%s (%d devices)", self.host, self.port, len(self.client.devices))
            return True
        except Exception as e:
            self.client = None
            self.error = f"not reachable at {self.host}:{self.port} ({type(e).__name__})"
            return False

    def drop(self, e):
        log.warning("OpenRGB connection lost: %s", e)
        self.error = str(e)
        try:
            self.client.disconnect()
        except Exception:
            pass
        self.client = None

    def _visible(self):
        for idx, d in enumerate(self.client.devices):
            vendor = (getattr(getattr(d, "metadata", None), "vendor", "") or "").lower()
            if any(x in d.name.lower() or x in vendor for x in self.exclude):
                continue
            yield idx, d

    @staticmethod
    def dev_id(idx, d):
        return f"{idx}:{d.name}"

    def describe(self):
        if not self.enabled:
            return {"enabled": False}
        out = {"enabled": True, "connected": self.connected, "error": self.error, "devices": []}
        if not self.connected:
            return out
        F = self.lib.utils.ModeFlags
        try:
            for idx, d in self._visible():
                modes = []
                for m in d.modes:
                    flags = m.flags
                    modes.append(
                        {
                            "name": m.name,
                            "per_led": F.HAS_PER_LED_COLOR in flags,
                            "mode_colors": F.HAS_MODE_SPECIFIC_COLOR in flags,
                            "colors_min": m.colors_min or 0,
                            "colors_max": m.colors_max or 0,
                            "has_speed": F.HAS_SPEED in flags,
                        }
                    )
                active = d.modes[d.active_mode].name if 0 <= d.active_mode < len(d.modes) else None
                out["devices"].append(
                    {
                        "id": self.dev_id(idx, d),
                        "name": d.name,
                        "type": getattr(d.type, "name", str(d.type)).replace("_", " ").title(),
                        "active": active,
                        "modes": modes,
                    }
                )
        except Exception as e:
            self.drop(e)
            out["connected"], out["error"] = False, str(e)
        return out

    def find(self, dev_id):
        for idx, d in self._visible():
            if self.dev_id(idx, d) == dev_id:
                return d
        raise KeyError(f"OpenRGB device '{dev_id}' not found")

    def apply(self, dev_id, cfg):
        RGB = self.lib.utils.RGBColor
        F = self.lib.utils.ModeFlags
        d = self.find(dev_id)
        m = next((m for m in d.modes if m.name == cfg["mode"]), None)
        if m is None:
            raise ValueError(f"mode '{cfg['mode']}' not available on {d.name}")
        m = copy.copy(m)
        colors = [RGB(*(int(c.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4))) for c in cfg.get("colors", [])]
        if F.HAS_MODE_SPECIFIC_COLOR in m.flags and colors:
            lo, hi = m.colors_min or 1, m.colors_max or len(colors)
            colors_m = colors[:hi]
            while len(colors_m) < lo:
                colors_m.append(colors_m[-1])
            m.colors = colors_m
        if F.HAS_SPEED in m.flags and cfg.get("speed") is not None:
            m.speed = round(m.speed_min + (m.speed_max - m.speed_min) * float(cfg["speed"]) / 100)
        d.set_mode(m)
        if F.HAS_PER_LED_COLOR in m.flags and colors:
            d.set_color(colors[0])
