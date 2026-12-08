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
    RETRY = 10  # OpenRGB 1.1 crashes now and then and restarts in ~5 s; come back soon after
    # A connection lost this soon after an automatic restore counts as a crash it caused. We only
    # notice a dead server at our next requests, ~20 s later.
    CRASH_WINDOW = 30

    def __init__(self, cfg):
        self.enabled = bool(cfg.get("enabled", True))
        self.host = cfg.get("host", "127.0.0.1")
        self.port = int(cfg.get("port", 6742))
        self.exclude = [e.lower() for e in cfg.get("exclude", ["NZXT"])]
        self.client = None
        self.count = 0  # devices at the last ensure(): refresh() must not hide a change from it
        self.error = None
        # Not 0.0: monotonic() counts from boot, so 0.0 skips the first try for RETRY s after boot.
        self.last_try = float("-inf")
        self.lib = None
        # OpenRGB 1.1 crashes on a write to some devices (seen: Genesis Xenon 200). Restoring their
        # setting after each restart would crash it forever, so two crashes in a row right after
        # an automatic restore pause automatic writes until the OpenRGB settings change.
        self.restored_at = None
        self.crashes = 0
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

    @property
    def paused(self):
        return self.crashes >= 2

    def restored(self):
        self.restored_at = time.monotonic()

    def ensure(self):
        """Connect if not connected, else refresh the device list (at most every RETRY s).
        Returns True when there is something to apply saved settings to: a new connection, or a
        device list that changed."""
        if not self.enabled or self.lib is None:
            return False
        if time.monotonic() - self.last_try < self.RETRY:
            return False
        self.last_try = time.monotonic()
        if self.restored_at is not None and self.last_try - self.restored_at >= self.CRASH_WINDOW:
            self.restored_at, self.crashes = None, 0  # it survived the restore
        if self.client is not None:
            # OpenRGB announces device-list changes (its detection finishing ~20 s after start,
            # hotplug), but the client only reads that when it next asks; so ask now and then.
            try:
                self.client.update()
            except Exception as e:
                self.drop(e)
                return False
            n, self.count = self.count, len(self.client.devices)
            if self.count != n:
                log.info("OpenRGB now lists %d devices (was %d)", self.count, n)
                return True
            return False
        try:
            self.client = self.lib.OpenRGBClient(self.host, self.port, "thermalhub")
            self.error = None
            self.count = len(self.client.devices)
            log.info("connected to OpenRGB at %s:%s (%d devices)", self.host, self.port, len(self.client.devices))
            return True
        except Exception as e:
            self.client = None
            self.error = f"not reachable at {self.host}:{self.port} ({type(e).__name__})"
            return False

    def drop(self, e):
        log.warning("OpenRGB connection lost: %s", e)
        if self.restored_at is not None and time.monotonic() - self.restored_at < self.CRASH_WINDOW:
            self.crashes += 1
            if self.paused:
                log.error("OpenRGB crashed twice right after lighting was restored; automatic restore paused")
        self.restored_at = None
        self.error = str(e)
        try:
            self.client.disconnect()
        except Exception:
            pass
        self.client = None

    def refresh(self):
        """Re-read every device's mode and colours, so the dashboard shows what the lights show.
        A read only: OpenRGB answers from its own copy, without touching the devices."""
        if self.client is None:
            return
        try:
            self.client.update()
        except Exception as e:
            self.drop(e)

    def _live(self, d, hidden):
        """What a device shows now: colours per zone, or why they can't be read back."""
        F = self.lib.utils.ModeFlags
        m = d.modes[d.active_mode] if 0 <= d.active_mode < len(d.modes) else None
        out = {"name": d.name, "hidden": hidden, "mode": m.name if m else None, "zones": [], "note": None}

        def hexes(cs, most=12):  # a long strip is sampled: enough to draw its gradient
            cs = list(cs or [])
            cs = [cs[i * len(cs) // most] for i in range(most)] if len(cs) > most else cs
            return [f"#{c.red:02x}{c.green:02x}{c.blue:02x}" for c in cs]

        if m is None:
            out["note"] = "no active mode"
        elif m.name.lower() == "off":
            out["note"] = "off"
        elif F.HAS_PER_LED_COLOR in m.flags:
            out["zones"] = [{"name": z.name, "colors": c} for z in d.zones or [] if (c := hexes(getattr(z, "colors", None)))]
        elif F.HAS_MODE_SPECIFIC_COLOR in m.flags and m.colors:
            out["zones"] = [{"name": m.name, "colors": hexes(m.colors)}]
        else:
            out["note"] = f"{m.name} runs on the device itself; its colours can't be read back"
        return out

    def _visible(self):
        for idx, d in enumerate(self.client.devices):
            vendor = (getattr(getattr(d, "metadata", None), "vendor", "") or "").lower()
            if any(x in d.name.lower() or x in vendor for x in self.exclude):
                continue
            yield idx, d

    def _ids(self):
        """[(stable id, list position, device)] for the visible devices. The id is the name plus the
        serial, or plus the location unless that is a /dev/hidrawN path (it changes between boots);
        same-named devices without either get #2, #3. Up to 0.1.2 ids were list positions, which
        move on hotplug and rescans.
        ponytail: SDK protocol 6 has numeric controller ids, but openrgb-python 0.3.8 speaks 4."""
        out, seen = [], {}
        for idx, d in self._visible():
            meta = getattr(d, "metadata", None)
            loc = getattr(meta, "location", "") or ""
            key = getattr(meta, "serial", "") or ("" if loc.startswith("HID:") else loc)
            base = f"{d.name}@{key}" if key else d.name
            seen[base] = seen.get(base, 0) + 1
            out.append((base if seen[base] == 1 else f"{base}#{seen[base]}", idx, d))
        return out

    def current_id(self, dev_id):
        """The stable id a saved id refers to now (0.1.x saved "position:name"), or None if absent."""
        return next((sid for sid, idx, d in self._ids() if dev_id in (sid, f"{idx}:{d.name}")), None)

    def describe(self):
        if not self.enabled:
            return {"enabled": False}
        out = {"enabled": True, "connected": self.connected, "error": self.error, "devices": []}
        if not self.connected:
            return out
        F = self.lib.utils.ModeFlags
        try:
            for sid, _idx, d in self._ids():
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
                        "id": sid,
                        "name": d.name,
                        "type": getattr(d.type, "name", str(d.type)).replace("_", " ").title(),
                        "active": active,
                        "modes": modes,
                        "zones": [z.name for z in getattr(d, "zones", None) or []],
                    }
                )
            shown = {id(d) for _sid, _idx, d in self._ids()}
            out["live"] = [self._live(d, id(d) not in shown) for d in self.client.devices]
        except Exception as e:
            self.drop(e)
            out["connected"], out["error"] = False, str(e)
        return out

    def find(self, dev_id):
        for sid, idx, d in self._ids():
            if dev_id in (sid, f"{idx}:{d.name}"):
                return d
        raise KeyError(f"OpenRGB device '{dev_id}' not found")

    def solid_mode(self, dev_id):
        """The mode that shows one steady colour: Direct (made for frequent updates) or Static."""
        names = [m.name for m in self.find(dev_id).modes]
        return next((n for n in ("Direct", "Static") if n in names), None)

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
        zones = cfg.get("zones") or {}
        if F.HAS_PER_LED_COLOR in m.flags and zones:
            for z in getattr(d, "zones", None) or []:
                if z.name in zones:
                    z.set_color(RGB(*(int(zones[z.name][i : i + 2], 16) for i in (1, 3, 5))))
