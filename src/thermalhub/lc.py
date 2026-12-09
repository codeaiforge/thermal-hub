# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""liquidctl backend: AIO coolers, fan/RGB controllers (NZXT, Corsair, Aquacomputer, Lian Li…)."""

import logging
import re
import sys

from .channels import Channel
from .util import jsonable, slug

log = logging.getLogger("thermalhub.lc")

# Drivers whose set_speed_profile takes (liquid °C, duty %) pairs and stores the curve in the device.
# Others either don't support profiles or use different units (e.g. Commander Pro: rpm).
HW_CURVE_DRIVERS = {"KrakenX3", "KrakenZ3", "Kraken2", "HydroPlatinum"}


def _status_prefix(ch):
    if ch == "pump":
        return "Pump"
    if ch == "fan":
        return "Fan"
    m = re.fullmatch(r"fan(\d+)", ch)
    return f"Fan {m.group(1)}" if m else ch.capitalize()


class LcDevice:
    def __init__(self, drv, key):
        self.drv = drv
        self.key = key
        self.name = drv.description
        self.status = {}
        self.info = []
        self.error = None

        self.color_channels = list((getattr(drv, "_color_channels", {}) or {}).keys())
        self.color_modes = {}
        if self.color_channels:
            modes = getattr(drv, "_COLOR_MODES", None)
            if modes is None:
                modes = getattr(sys.modules.get(type(drv).__module__), "_COLOR_MODES", {}) or {}
            speed_values = getattr(drv, "_SPEED_VALUES", None)
            for m, spec in modes.items():
                if "backward" in m:
                    continue  # deprecated aliases; use direction instead
                try:
                    mn, mx = int(spec[-2]), int(spec[-1])
                except (TypeError, IndexError, ValueError):
                    mn, mx = 0, 8
                if speed_values is not None and m not in speed_values and mx != 40:
                    continue  # driver would KeyError on this mode
                self.color_modes[m] = [mn, mx]
        self.lcd = hasattr(drv, "lcd_resolution") and callable(getattr(drv, "set_screen", None))

        self.channels = []
        for ch, spec in (getattr(drv, "_speed_channels", {}) or {}).items():
            lo, hi = 0, 100
            try:
                a, b = int(spec[1]), int(spec[2])
                if 0 <= a <= b <= 100:
                    lo, hi = a, b
            except (TypeError, IndexError, ValueError):
                pass
            self.channels.append(LcChannel(self, ch, lo, hi))

    def describe(self):
        return {
            "key": self.key,
            "name": self.name,
            "error": self.error,
            "status": self.status,
            "info": self.info,
            "color": {"channels": self.color_channels, "modes": self.color_modes},
            "lcd": self.lcd,
        }

    def liquid_temp(self):
        v = self.status.get("Liquid temperature")
        return v[0] if v else None


class LcChannel(Channel):
    backend = "liquidctl"

    def __init__(self, dev, ch, lo, hi):
        kind = "pump" if ch == "pump" else "fan"
        label = {"pump": "Pump", "fan": "Radiator fans"}.get(ch, _status_prefix(ch))
        super().__init__(f"lc:{dev.key}:{ch}", dev.key, dev.name, label, kind, lo, hi)
        self.dev = dev
        self.ch = ch
        self.prefix = _status_prefix(ch)
        if type(dev.drv).__name__ in HW_CURVE_DRIVERS:
            self.modes = ["fixed", "curve", "target", "hardware"]

    def read(self):
        s = self.dev.status
        rpm = s.get(f"{self.prefix} speed")
        duty = s.get(f"{self.prefix} duty")
        return {"rpm": rpm[0] if rpm else None, "duty": duty[0] if duty else None}

    def set_fixed(self, duty):
        self.dev.drv.set_fixed_speed(self.ch, int(duty), direct_access=True)

    def set_hardware(self, points):
        self.dev.drv.set_speed_profile(self.ch, [tuple(p) for p in points], direct_access=True)


class LcBackend:
    def __init__(self):
        self.devices = {}
        self.failed = []

    def connect(self, find):
        self.disconnect()
        found, self.failed = {}, []
        try:
            drivers = list(find())
        except Exception as e:
            log.exception("device enumeration failed")
            self.failed.append({"name": "USB enumeration", "error": f"{type(e).__name__}: {e}"})
            drivers = []
        for drv in drivers:
            key = slug(drv.description)
            n = 2
            while key in found:
                key = f"{slug(drv.description)}-{n}"
                n += 1
            try:
                drv.connect()
                info = drv.initialize(direct_access=True) or []
            except Exception as e:
                log.exception("%s: connect/initialize failed", drv.description)
                self.failed.append({"name": drv.description, "error": f"{type(e).__name__}: {e}"})
                try:
                    drv.disconnect()
                except Exception:
                    pass
                continue
            dev = LcDevice(drv, key)
            dev.info = [[k, jsonable(v), u] for k, v, u in info]
            found[key] = dev
            log.info(
                "connected %s as %s (speed=%s color=%s lcd=%s)",
                dev.name,
                key,
                [c.ch for c in dev.channels],
                dev.color_channels,
                dev.lcd,
            )
        self.devices = found

    def disconnect(self):
        for dev in self.devices.values():
            try:
                dev.drv.disconnect()
            except Exception:
                pass
        self.devices = {}

    def poll(self):
        """Refresh status; raise on the first device error so the caller can reconnect."""
        for dev in self.devices.values():
            try:
                st = dev.drv.get_status(direct_access=True) or []
                dev.status = {k: [jsonable(v), u] for k, v, u in st if not k.startswith("ARGB Channels")}
                dev.error = None
            except Exception as e:
                dev.error = str(e)
                raise

    def channels(self):
        return [c for d in self.devices.values() for c in d.channels]

    def sources(self):
        out = []
        for d in self.devices.values():
            t = d.liquid_temp()
            if t is not None or "Liquid temperature" in d.status or d.channels:
                out.append({"id": f"liquid:{d.key}", "label": f"Liquid · {d.name}", "kind": "liquid", "value": t})
        return out

    # lighting / screen
    def set_color(self, dev, ch, cfg):
        colors = [[int(c.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4)] for c in cfg.get("colors", [])]
        dev.drv.set_color(ch, cfg["mode"], colors, speed=cfg.get("speed", "normal"), direction=cfg.get("direction", "forward"))

    def set_lcd(self, dev, action, value):
        if action == "brightness":
            dev.drv.set_screen("lcd", "brightness", str(int(value)))
        elif action == "orientation":
            dev.drv.set_screen("lcd", "orientation", str(int(value)))
        elif action == "screen" and value == "liquid":
            dev.drv.set_screen("lcd", "liquid", None)
        elif action == "image":  # value: path to a picture already fitted to the screen
            dev.drv.set_screen("lcd", "static", value)
