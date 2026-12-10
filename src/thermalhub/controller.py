# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""Orchestrates all backends: state, validation, curves, presets, safe release."""

import copy
import ipaddress
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request

from . import bench, doctor, health
from .history import STEP as HISTORY_STEP
from .history import History, prometheus
from .hwmon import HwmonBackend
from .lc import LcBackend
from .lighting import temp_hex
from .nvidia import NvBackend
from .orgb import OrgbBackend
from .sysmon import SystemMonitor, find_cpu_sensor
from .util import ApiError, Ema, interpolate, jsonable, read_text, sd_notify


def load_overrides_keys(path):
    from .settings import load_overrides

    return list(load_overrides(path).keys())


def steam_games():
    """AppIds of running Steam games (#36): every one runs under Steam's wrapper, whose command line
    is `.../reaper SteamLaunch AppId=<n> -- ...`. Community-documented, not a Valve contract."""
    import glob as _g

    ids = set()
    for p in _g.glob("/proc/[0-9]*/cmdline"):
        try:
            with open(p, "rb") as f:
                args = f.read(4096).split(b"\0")
        except OSError:
            continue
        if args[0].endswith(b"reaper") and b"SteamLaunch" in args:
            ids.update(a[6:].decode(errors="replace") for a in args if a.startswith(b"AppId="))
    return ids


def glob_proc_comms():
    import glob as _g

    for p in _g.glob("/proc/[0-9]*/comm"):
        c = read_text(p)
        if c:
            yield c


log = logging.getLogger("thermalhub")

SPEEDS = ["slowest", "slower", "normal", "faster", "fastest"]
STATE_KEYS = ("channels", "color", "lcd", "openrgb")
# Alert lighting: lights that show a problem across the room. Off until turned on.
SIGNAL = {"enabled": False, "color": "#ff2d2d", "flash": True, "stall": True, "lost": True, "temp": None, "devices": []}
# The state file's layout (#47). 1 is nzxt-bridge's {"speed": …}, converted by migrate_v1. Bump it
# with a step in _load_state when a key changes meaning; the file from before is kept beside it.
STATE_VERSION = 2
SIGNAL_TEST = 10  # seconds the Test button shows the signal
COMBINED = ("max:", "avg:")  # combined curve sources: max:a|b, avg:a|b
STALL_SECONDS = 10  # 0 rpm for this long counts as a stall
STALL_MIN_DUTY = 30  # fans may stop on purpose below this (zero-rpm modes); pumps never may
WRITE_GIVEUP = 10  # s of failed writes before a fan is handed back (as fan2go does)
WRITE_RETRY = 60  # s between tries once handed back
RECLAIM_LIMIT = 3  # the BIOS taking a header back this often in RECLAIM_WINDOW s: stop fighting it
RECLAIM_WINDOW = 300
GRACE = 15  # s after start or resume while sensors and coolers come back
DUST_SECONDS = 60  # dust clear: every fan and pump at 100 % this long
SOFTWARE = ("curve", "target")  # modes ThermalHub drives every pass
# Target (#38): PI on a slow sensor (coolant). (kp: % per °C of error change, ki: % per °C per second,
# slew: most % per second). Velocity form, clamped, so it can't wind up.
FEELS = {"gentle": (4.0, 0.02, 1.0), "normal": (8.0, 0.05, 2.0), "firm": (14.0, 0.1, 4.0)}
TARGET_PANIC = 8  # °C over target: 100 % at once
BAND_SETTLE = 8  # #41: s after a write before a fan's rpm is trusted against its bands
BAND_MARGIN = 10  # #41: rpm a fan must stay clear of a band before a widened edge moves back in
BAND_TRIM_MAX = 10  # #41: most % a band's edge is widened when the calibration has drifted
LISTEN_SECONDS = 120  # #41: how long a fan stays at a by-ear duty after the last change
BAND_HYST = 2  # #41: % past a band's middle before a fan crosses to its other side
APART_MAX = 5  # #40: most % a fan is raised above its curve to keep it apart from its mates


def _hex_ok(c):
    import re

    return isinstance(c, str) and re.fullmatch(r"#?[0-9a-fA-F]{6}", c) is not None


def migrate_v1(st):
    """v1 kept {"speed": {dev: {pump|fan: {mode: liquid|cpu|fixed}}}}; v2 keys settings by channel id."""

    def conv(speed):
        out = {}
        for dev, chans in (speed or {}).items():
            for ch, cfg in chans.items():
                cfg = dict(cfg)
                if cfg.get("mode") == "liquid":
                    cfg["mode"] = "hardware"
                elif cfg.get("mode") == "cpu":
                    cfg["mode"], cfg["source"] = "curve", "cpu"
                out[f"lc:{dev}:{ch}"] = cfg
        return out

    if "speed" in st:
        st.setdefault("channels", {}).update(conv(st.pop("speed")))
    for p in st.get("presets", {}).values():
        if "speed" in p:
            p.setdefault("channels", {}).update(conv(p.pop("speed")))
    return st


STATE_STEPS = {1: migrate_v1}  # version N -> N + 1, each a function of the loaded dict


def _slept():
    """Seconds spent suspended since boot: CLOCK_BOOTTIME counts them, CLOCK_MONOTONIC does not."""
    return time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()


class Controller:
    def __init__(self, cfg, find_devices, with_lc=True):
        self.cfg = cfg
        self.find_devices = find_devices
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.rev = 0
        self.need_reconnect = with_lc
        self.last_connect = 0.0
        self.cpu_path, self.cpu_label = find_cpu_sensor(cfg["cpu_sensor"])
        self.state = self._load_state()
        self.lc = LcBackend()
        self.hw = HwmonBackend() if cfg.get("hwmon", True) else None
        self.nv = NvBackend() if cfg.get("nvidia", True) else None
        self.orgb = OrgbBackend(cfg.get("openrgb", {}))
        self.sysmon = SystemMonitor()
        self.emas = {}
        self.src_values = {}
        self.sw_last = {}
        self.band_trim = {}  # #41: {channel id: {(lo, hi, "below" | "above"): % learned from drift}}
        self.fixed_band = {}  # #41: {channel id: info} for a Fixed duty moved out of a band
        self.written_at = {}  # monotonic time of each channel's last duty write
        self.listening = {}  # #41: {channel id: monotonic end} while a fan is held for finding speeds by ear
        self.band_side = {}  # #41: {channel id: {(lo, hi): "below" | "above"}}
        self.sw_base = {}  # #40: the curve's / PI's own duty behind sw_last, before any keep-apart raise
        self.curve_t = {}  # per-channel smoothed temperature (curve "response")
        self.curve_ref = {}  # per-channel temperature of the last duty change (curve "hysteresis")
        self.step_at = {}  # per-channel (duty, monotonic time) of the last pass, for step_up/step_down
        self.pi = {}  # per-channel (duty, error, monotonic time) of the last Target pass
        self.curve_missing = set()
        self.control = {}  # {channel id: {"by", "since"}}: who last set the channel, for "why this speed"
        self.curve_why = {}  # {channel id: how the last curve pass got its duty}
        self.spun = set()  # channels seen spinning: empty headers (always 0 rpm) never alert
        self.stall_since = {}
        self.reclaims = {}  # {channel id: monotonic times the BIOS took it back}
        self.grace_until = time.monotonic() + GRACE
        self.slept = _slept()
        self.write_fail = {}  # {channel id: monotonic time of the first failed write, or of the last retry}
        self.alerts = {}
        self.readings = {}  # {channel id: {"rpm", "duty"}} from the last poll
        self.history = History()
        self.health = health.Health(self.state["health"])
        self.health_saved = time.monotonic()
        self.clock = None  # last "HH:MM" seen by the scheduler
        self.last_preset = None
        self.game_hook = False  # GameMode says a game runs (its [custom] start/end hook)
        self.game_now = None  # what game mode sees now: "Steam game 1245620", "a GameMode game" or None
        self.game_checked = float("-inf")
        self.calibrating = {}  # {channel id: progress text} while a calibration runs
        self.dust_until = 0.0  # monotonic end of a dust clear, 0 when none runs
        self.dust_chans = []  # the channels a dust clear set to 100 %
        self.bench = None  # #43: the cooling benchmark running now (bench.Bench), or None
        self.bench_proc = None  # its CPU load
        self.bench_chans = {}  # {channel: duty} it holds
        self.last_calibration_error = None
        self.lcd_frames = {}  # device key -> frames sent, so the dashboard knows to refresh its preview
        self.lcd_shown = {}  # device key -> (page, values) last drawn, to send only on a change
        self.lcd_sent_at = {}  # device key -> monotonic time of the last sensor frame
        self.light_sent = {}  # temperature-colour or alert target -> last colour sent
        self.signal = None  # why the lights show the alert now, or None
        self.sig_hot = False  # the temperature alert, with 3 °C to clear
        self.sig_test = 0.0  # monotonic time the Test signal ends
        self.blink = False
        self.lc_seen = set()  # liquidctl devices connected since start: one missing is "lost"
        self.sleep = time.sleep  # tests replace it
        self.mqtt = None
        self.power_profile = None
        self.power_checked = float("-inf")
        if not self.cpu_path:
            log.warning("no CPU temperature sensor found; CPU curves will run at 100%")

    # ------------------------------------------------------------------ persistence
    def _load_state(self):
        st = {
            "channels": {},
            "color": {},
            "lcd": {},
            "openrgb": {},
            "presets": {},
            "hw_original": {},
            "schedule": [],
            "calibration": {},
            "health": {},
        }
        path = self.cfg["state_file"]
        try:
            with open(path) as f:
                st.update(json.load(f))
            have = st.get("version", 1)
            if have != STATE_VERSION:
                # ponytail: a copy per version change; prune if versions ever pile up
                shutil.copy2(path, f"{path}.v{have}")
                log.info(
                    "state file is version %s; this ThermalHub writes %s. The old one is kept as %s.v%s",
                    have,
                    STATE_VERSION,
                    path,
                    have,
                )
                if have > STATE_VERSION:
                    log.warning("state file was written by a newer ThermalHub: settings it added may not work here")
            for n in range(have, STATE_VERSION):
                st = STATE_STEPS[n](st)
        except FileNotFoundError:
            pass
        except Exception as e:
            log.error("could not read state file: %s", e)
        st["version"] = STATE_VERSION
        for k in ("channels", "color", "lcd", "openrgb", "presets", "hw_original"):
            st.setdefault(k, {})
        st.setdefault("schedule", [])
        st.setdefault("virtual", [])
        st.setdefault("game", {"enabled": False, "preset": None, "before": None})
        st.setdefault("calibration", {})
        st.setdefault("bands", {})
        st.setdefault("benchmarks", [])
        st.setdefault("health", {})
        st["signal"] = {**SIGNAL, **st.get("signal", {})}
        return st

    def save(self):
        path = self.cfg["state_file"]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f, indent=2)
        os.replace(tmp, path)
        self.rev += 1

    def _remember(self, cid, original):
        if cid not in self.state["hw_original"]:
            self.state["hw_original"][cid] = original
            self.save()

    def _forget(self, cid):
        if self.state["hw_original"].pop(cid, None) is not None:
            self.save()

    # ------------------------------------------------------------------ inventory
    def channels(self):
        out = {}
        for b in (self.lc, self.hw, self.nv):
            if b:
                for c in b.channels():
                    out[c.id] = c
        return out

    def _refresh_sources(self):
        vals = {}
        if self.cpu_path:
            raw = read_text(self.cpu_path)
            vals["cpu"] = int(raw) / 1000 if raw and raw.lstrip("-").isdigit() else None
        for s in self.lc.sources() + (self.nv.sources() if self.nv else []):
            vals[s["id"]] = s["value"]
        for t in self.sysmon.data.get("temps", []):
            vals[t["id"]] = t["value"]
        for v in self.state.get("virtual", []):  # #37: made from real sensors, so order doesn't matter
            a, b = vals.get(v["a"]), vals.get(v.get("b"))
            if a is None or (v["kind"] == "diff" and b is None):
                vals[v["id"]] = None  # no reading: a curve on it runs at 100 %
            else:
                vals[v["id"]] = a - b if v["kind"] == "diff" else a + v["n"]
        self.src_values = vals
        for sid, v in vals.items():
            self.emas.setdefault(sid, Ema()).update(v)

    def sources(self):
        out = []
        if self.cpu_path:
            out.append(
                {"id": "cpu", "label": f"CPU · {self.cpu_label}", "kind": "cpu", "value": jsonable(self.src_values.get("cpu"))}
            )
        for s in self.lc.sources():
            out.append({**s, "value": jsonable(s["value"])})
        if self.nv:
            out += [{**s, "value": jsonable(s["value"])} for s in self.nv.sources()]
        for t in self.sysmon.data.get("temps", []):
            out.append(
                {
                    "id": t["id"],
                    "label": f"{t['chip']} · {t['label']}",
                    "kind": "gpu" if t["chip"] == "amdgpu" else "other",
                    "value": t["value"],
                }
            )
        for v in self.state.get("virtual", []):
            out.append(
                {**v, "label": v["name"], "kind": "virtual", "how": v["kind"], "value": jsonable(self.src_values.get(v["id"]))}
            )
        return out

    VIRTUAL_MAX = 8

    def _is_delta(self, src):
        """A difference sensor (#37): its numbers are differences, written with a sign."""
        return any(v["id"] == src and v["kind"] == "diff" for v in self.state.get("virtual", []))

    def set_virtual(self, body):
        """#37: replace the virtual sensors. Each is {"name", "kind": "diff", "a", "b"} (A − B, e.g.
        coolant − air) or {"name", "kind": "offset", "a", "n"} (A + n °C), made from real sensors.
        One keeps its "id" (virt:N) if given; one that is removed must not be in use."""
        sensors = body.get("sensors")
        if not isinstance(sensors, list) or len(sensors) > self.VIRTUAL_MAX:
            raise ApiError(f"sensors must be a list of at most {self.VIRTUAL_MAX}")
        with self.lock:
            real = {s["id"] for s in self.sources() if s["kind"] != "virtual"}
            old = {v["id"] for v in self.state["virtual"]}
            taken = {v.get("id") for v in sensors if v.get("id") in old}
            n, out = 1, []
            for v in sensors:
                name = str(v.get("name") or "").strip()
                if not 1 <= len(name) <= 40:
                    raise ApiError("each virtual sensor needs a name of 1-40 characters")
                kind, a = v.get("kind"), v.get("a")
                if a not in real:
                    raise ApiError(f"{name}: unknown sensor '{a}'")
                vid = v.get("id") if v.get("id") in old else None
                while not vid:  # a new one gets the first free virt:N, never a removed one's id
                    vid = None if f"virt:{n}" in old | taken else f"virt:{n}"
                    n += 1
                taken.add(vid)
                if kind == "diff":
                    if v.get("b") not in real or v["b"] == a:
                        raise ApiError(f"{name}: B must be another sensor")
                    out.append({"id": vid, "name": name, "kind": "diff", "a": a, "b": v["b"]})
                elif kind == "offset":
                    try:
                        off = round(float(v.get("n")), 1)
                    except (TypeError, ValueError):
                        raise ApiError(f"{name}: the offset must be a number") from None
                    if not -30 <= off <= 30:
                        raise ApiError(f"{name}: the offset must be -30 to 30 °C")
                    out.append({"id": vid, "name": name, "kind": "offset", "a": a, "n": off})
                else:
                    raise ApiError(f"{name}: kind must be diff or offset")
            used = json.dumps({k: self.state.get(k) for k in ("channels", "color", "openrgb", "signal", "lcd", "presets")})
            for gone in old - {v["id"] for v in out}:
                if re.search(rf"(?<!\w){re.escape(gone)}(?!\d)", used):  # alone, or in max:/avg:
                    name = next(v["name"] for v in self.state["virtual"] if v["id"] == gone)
                    raise ApiError(f"{name} is in use (a curve, lighting, the pump screen or a preset): change that first", 409)
            self.state["virtual"] = out
            self._refresh_sources()
            self.save()
            self.rev += 1
            return out

    def source_value(self, src):
        """Smoothed reading of a source id, or of a combined one: max:a|b or avg:a|b.
        A combined source has no reading if any member has none, so its curves run at 100 %."""
        if src.startswith(COMBINED):
            vals = [self.source_value(s) for s in src[4:].split("|")]
            if not vals or None in vals:
                return None
            return max(vals) if src.startswith("max:") else sum(vals) / len(vals)
        ema = self.emas.get(src)
        return ema.value if ema else None

    def floor(self, ch):
        key = {"pump": "pump_min_duty", "fan": "fan_min_duty", "case": "case_fan_min_duty", "gpu": "gpu_fan_min_duty"}[ch.kind]
        return max(int(ch.hw_min), int(self.cfg.get(key, 20)))

    # ------------------------------------------------------------------ validation
    def _points(self, ch, pts, lo_t=0, hi_t=110):
        if not isinstance(pts, list) or not 2 <= len(pts) <= 10:
            raise ApiError("curve needs 2-10 points")
        floor, top = self.floor(ch), int(ch.hw_max)
        clean = []
        for p in pts:
            t, d = float(p[0]), float(p[1])
            if not lo_t <= t <= hi_t:
                raise ApiError(f"temperatures must be {lo_t}-{hi_t} °C")
            clean.append([round(t), min(top, max(floor, round(d)))])
        clean.sort()
        if len({t for t, _ in clean}) != len(clean):
            raise ApiError("curve temperatures must be unique")
        for i in range(1, len(clean)):
            clean[i][1] = max(clean[i][1], clean[i - 1][1])  # never slower when hotter
        return clean

    def validate(self, ch, body, strict=True):
        mode = body.get("mode")
        if mode not in ch.modes:
            raise ApiError(f"{ch.label}: mode '{mode}' not supported" + (f" — {ch.note}" if ch.note else ""))
        if mode == "auto":
            return {"mode": "auto"}
        if mode == "fixed":
            duty = int(round(float(body.get("duty", 0))))
            return {"mode": "fixed", "duty": min(int(ch.hw_max), max(self.floor(ch), duty))}
        if mode == "hardware":
            return {"mode": "hardware", "points": self._points(ch, body.get("points"), 0, 100)}
        if mode == "target":
            if "curve" not in ch.modes:
                raise ApiError(f"{ch.label} cannot hold a temperature")
            src = body.get("source")
            if not self._slow(src) or (strict and src not in {s["id"] for s in self.sources()}):
                raise ApiError("a target temperature needs the coolant, or a virtual sensor made from it")
            lo, hi = (1, 30) if self._is_delta(src) else (20, 60)
            try:
                t = round(float(body.get("target")), 1)
            except (TypeError, ValueError):
                raise ApiError("target must be a temperature") from None
            if not lo <= t <= hi:
                raise ApiError(f"target must be {lo}-{hi} °C")
            feel = body.get("feel") or "normal"
            if feel not in FEELS:
                raise ApiError("feel must be gentle, normal or firm")
            return {"mode": "target", "source": src, "target": t, "feel": feel}
        if mode == "curve":
            src = body.get("source")
            parts = src[4:].split("|") if isinstance(src, str) and src.startswith(COMBINED) else [src]
            known = {s["id"] for s in self.sources()} if strict else None
            for part in parts:
                if not isinstance(part, str) or not part or (strict and part not in known):
                    raise ApiError(f"unknown temperature source '{part}'")
            cfg = {"mode": "curve", "source": src, "points": self._points(ch, body.get("points"))}
            for key, hi in (("hysteresis", 10), ("response", 60), ("step_up", 100), ("step_down", 100)):
                v = float(body.get(key) or 0)
                if not 0 <= v <= hi:
                    raise ApiError(f"{key} must be 0-{hi}")
                if v:
                    cfg[key] = round(v, 1)
            return cfg
        raise ApiError("bad mode")

    # ------------------------------------------------------------------ hardware writes (hold lock)
    def _fixed(self, ch, duty):
        self.written_at[ch.id] = time.monotonic()
        if ch.backend in ("hwmon", "nvidia"):
            ch.set_fixed(duty, remember=self._remember)
        else:
            ch.set_fixed(duty)

    def _apply(self, ch, cfg, by="restored from saved settings"):
        mode = cfg.get("mode")
        self.write_fail.pop(ch.id, None)  # a new setting starts the write-failure count again
        self.reclaims.pop(ch.id, None)
        if self.alerts.pop(f"write:{ch.id}", None) or self.alerts.pop(f"reclaim:{ch.id}", None):
            self.rev += 1
        self.control[ch.id] = {"by": by, "since": round(time.time())}
        for d in (
            self.sw_last,
            self.sw_base,
            self.band_side,
            self.fixed_band,
            self.curve_t,
            self.curve_ref,
            self.curve_why,
            self.step_at,
            self.pi,
        ):
            d.pop(ch.id, None)
        if mode == "fixed":
            duty, self.fixed_band[ch.id] = self._fixed_duty(ch, cfg["duty"])
            self._fixed(ch, duty)
        elif mode == "hardware":
            ch.set_hardware(cfg["points"])
        elif mode == "curve":
            self._run_curve(ch, cfg, force=True)
        elif mode == "target":
            self._run_target(ch, cfg, force=True)
        elif mode == "auto":
            orig = self.state["hw_original"].get(ch.id)
            if ch.backend in ("hwmon", "nvidia"):
                ch.set_auto(original=orig)
                self._forget(ch.id)

    def _curve_temp(self, ch, cfg, v):
        """Apply the curve's response time (extra smoothing) and hysteresis to reading v."""
        resp = cfg.get("response", 0)
        if resp:
            prev = self.curve_t.get(ch.id)
            a = min(1.0, float(self.cfg["poll_interval"]) / resp)
            v = v if prev is None else prev + a * (v - prev)
            self.curve_t[ch.id] = v
        hyst = cfg.get("hysteresis", 0)
        ref = self.curve_ref.get(ch.id)
        if hyst and ref is not None and abs(v - ref) < hyst:
            # inside the band: keep the last temperature, unless the curve's ends are reached
            d = interpolate(cfg["points"], v)
            if self.floor(ch) < d < min(100, int(ch.hw_max)):
                return ref
        self.curve_ref[ch.id] = v
        return v

    def _run_curve(self, ch, cfg, force=False):
        v = self.source_value(cfg["source"])
        why = {"source": cfg["source"], "temp": None if v is None else round(v, 1)}
        if v is None and ch.id in self.sw_last and time.monotonic() < self.grace_until:
            return  # just resumed: hold the last duty while the sensor comes back
        if v is None:
            duty = 100
            self.curve_t.pop(ch.id, None)
            self.curve_ref.pop(ch.id, None)
            if ch.id not in self.curve_missing:
                log.warning("%s: source %s has no reading — running at 100%%", ch.id, cfg["source"])
                self.curve_missing.add(ch.id)
        else:
            self.curve_missing.discard(ch.id)
            used = self._curve_temp(ch, cfg, v)
            eased = self.curve_t.get(ch.id, v) if cfg.get("response") else v
            duty = interpolate(cfg["points"], used)
            why.update(eased=round(eased, 1), used=round(used, 1), curve=round(duty))
        target = int(round(min(int(ch.hw_max), max(self.floor(ch), duty))))
        stepped = int(round(self._step(ch, cfg, target, force or v is None)))
        out = self._write_sw(ch, stepped, force, v is not None)
        self.curve_why[ch.id] = {**why, "target": target, "stepped": stepped, **out, "duty": self.sw_last[ch.id]}

    def _write_sw(self, ch, base, force, spread=True):
        """Write a curve's or PI's duty, moved out of #41's skipped bands and raised by #40's
        keep-apart when spread (not when a missing sensor or overheating asks for 100 %). Changes
        under 2 % are skipped, but a change in the raise is always written: it keeps the fans apart.
        Returns {"band", "apart", "want"} for "why this speed"."""
        band = None
        if spread:
            base, band = self._skip_band(ch, base)
        apart = self._apart(ch, base) if spread else None
        duty, top = apart["duty"] if apart else base, int(ch.hw_max)
        if apart and self._band_at(ch, duty):  # raised into a band: keep-apart gives way
            apart, duty = None, base
        last, raised = self.sw_last.get(ch.id), self.sw_last.get(ch.id, 0) - self.sw_base.get(ch.id, 0)
        if (
            force
            or last is None
            or abs(duty - last) >= 2
            or (duty == top and last != top)
            or (duty != last and duty - base != raised)
            or (duty != last and spread and self._band_at(ch, last))  # never left sitting in a band
        ):
            self._fixed(ch, duty)
            self.sw_last[ch.id], self.sw_base[ch.id] = duty, base
        return {"band": band, "apart": apart, "want": duty}

    def _band_duties(self, ch):
        """#41: each skipped rpm band as (lo, hi, first duty, last duty) from the calibration table;
        a band no duty reaches is left out."""
        cal = self.state["calibration"].get(ch.id)
        out = []
        for lo, hi in self.state["bands"].get(ch.id, []) if cal else []:
            inside = [d for d in range(int(ch.hw_max) + 1) if lo <= interpolate(cal["table"], d) <= hi]
            if inside:
                out.append((lo, hi, inside[0], inside[-1]))
        return out

    def _skip_ranges(self, ch):
        """The duty ranges to keep out of: each band widened by what the drift check learned, and
        bands that touch made one, since jumping below the upper would land in the lower."""
        trim, out = self.band_trim.get(ch.id, {}), []
        ranges = sorted(
            (a - trim.get((lo, hi, "below"), 0), b + trim.get((lo, hi, "above"), 0), lo, hi)
            for lo, hi, a, b in self._band_duties(ch)
        )
        for a, b, lo, hi in ranges:
            if out and a <= out[-1][3] + 1:
                out[-1] = (out[-1][0], max(hi, out[-1][1]), out[-1][2], max(b, out[-1][3]))
            else:
                out.append((lo, hi, a, b))
        return out

    def _band_at(self, ch, duty):
        return next((b for b in self._skip_ranges(ch) if b[2] <= duty <= b[3]), None)

    def _fixed_duty(self, ch, duty):
        """#41: a Fixed duty inside a band runs at the band's nearer edge (the other if that one is
        out of reach). Returns (duty, info or None)."""
        floor, top = self.floor(ch), int(ch.hw_max)
        for lo, hi, a, b in self._skip_ranges(ch):
            if a <= duty <= b:
                edges = ((a - 1, "below"), (b + 1, "above"))
                sides = sorted((abs(duty - to), to, side) for to, side in edges if floor <= to <= top)
                if sides:
                    _, to, side = sides[0]
                    return to, {"rpm": [lo, hi], "side": side, "from": duty, "duty": to}
        return duty, None

    def _check_band_drift(self, now=None):
        """#41: a calibration drifts (dust, wear, a clean). A fan settled BAND_SETTLE s near a band but
        reading inside it is moved 1 % further out on its side, up to BAND_TRIM_MAX %. A fan held at a
        widened edge whose speed shows that 1 % closer would still be BAND_MARGIN rpm clear moves 1 %
        back in, so the margin follows the fan both ways."""
        now = time.monotonic() if now is None else now
        chans = self.channels()
        for cid in list(self.state["bands"]):
            ch, cfg = chans.get(cid), self.state["channels"].get(cid) or {}
            rpm = (self.readings.get(cid) or {}).get("rpm")
            cal = self.state["calibration"].get(cid)
            if ch is None or not rpm or not cal or cfg.get("mode") not in ("fixed", *SOFTWARE) or cid in self.calibrating:
                continue
            if (
                self.dust_until
                or self.bench
                or now - self.written_at.get(cid, now) < BAND_SETTLE
                or f"write:{cid}" in self.alerts
            ):
                continue
            fixed = cfg["mode"] == "fixed"
            duty = (self.fixed_band.get(cid) or {}).get("duty", cfg["duty"]) if fixed else self.sw_last.get(cid)
            if duty is None:
                continue
            trim = self.band_trim.setdefault(cid, {})
            change = None
            for lo, hi, a, b in self._band_duties(ch):
                if lo <= rpm <= hi:
                    if a - BAND_TRIM_MAX - 1 <= duty <= b + BAND_TRIM_MAX + 1:
                        key = (lo, hi, "below" if duty < (a + b) / 2 else "above")
                        if trim.get(key, 0) < BAND_TRIM_MAX:
                            change = (key, 1, f"{rpm} rpm at {duty} % is inside its {lo}-{hi} rpm band")
                    break
                table_rpm = interpolate(cal["table"], duty)
                for side, edge, step, clear in (
                    ("below", a - 1, 1, lambda r, lo=lo: r < lo - BAND_MARGIN),
                    ("above", b + 1, -1, lambda r, hi=hi: r > hi + BAND_MARGIN),
                ):
                    t = trim.get((lo, hi, side), 0)
                    if (
                        t
                        and table_rpm > 0
                        and duty == edge - step * t
                        and clear(interpolate(cal["table"], duty + step) * rpm / table_rpm)
                    ):
                        change = ((lo, hi, side), -1, f"{rpm} rpm at {duty} % leaves room by its {lo}-{hi} rpm band")
                if change:
                    break
            if not change:
                continue
            key, by, why = change
            trim[key] = trim.get(key, 0) + by
            log.info("%s: %s: its %s edge is now %d %% past the calibrated one", cid, why, key[2], trim[key])
            if fixed:
                d, self.fixed_band[cid] = self._fixed_duty(ch, cfg["duty"])
                self._fixed(ch, d)
            else:
                self.sw_last.pop(cid, None)  # the next pass writes the new edge, under 2 % or not
            self.rev += 1

    def listen(self, body):
        """#41: {"id", "duty"} holds a fan at a duty for LISTEN_SECONDS (each call starts the time
        again), to find by ear the speeds that make something hum; {"id", "stop": true} ends it.
        Nothing is saved: the fan's own setting comes back."""
        with self.lock:
            ch = self.channels().get(body.get("id"))
            if ch is None or ch.kind == "pump" or not ch.writable or "fixed" not in ch.modes:
                raise ApiError("only a fan ThermalHub can set")
            if body.get("stop"):
                if ch.id in self.listening:
                    self._end_listen(ch)
                return {"listening": False}
            if self.dust_until:
                raise ApiError("a dust clear is running", 409)
            self._no_bench()
            if self.calibrating and ch.id not in self.listening:
                raise ApiError("a calibration is running", 409)
            try:
                duty = int(round(float(body.get("duty"))))
            except (TypeError, ValueError):
                raise ApiError("duty must be a number") from None
            duty = min(int(ch.hw_max), max(self.floor(ch), duty))
            self.listening[ch.id] = time.monotonic() + LISTEN_SECONDS
            self.calibrating[ch.id] = f"held at {duty} %"  # the loop, stall and health checks leave it alone
            self._fixed(ch, duty)
            self.rev += 1
            return {"listening": True, "duty": duty, "seconds": LISTEN_SECONDS}

    def _end_listen(self, ch):
        self.listening.pop(ch.id, None)
        self.calibrating.pop(ch.id, None)
        cfg = self.state["channels"].get(ch.id) or self._default_for(ch) or {"mode": "auto"}
        try:
            self._apply(ch, self.validate(ch, cfg, strict=False), "back after finding speeds by ear")
        except Exception as e:
            log.error("%s: restore after listening failed: %s", ch.id, e)
        self.rev += 1

    def _skip_band(self, ch, duty):
        """#41: a duty inside a skipped band runs just below it until the duty passes the band's
        middle by BAND_HYST %, then just above it until it falls BAND_HYST % under the middle.
        Floors and the fan's maximum win: a side out of reach is never used. Returns (duty, info)."""
        sides = self.band_side.setdefault(ch.id, {})
        floor, top, info = self.floor(ch), int(ch.hw_max), None
        for lo, hi, a, b in self._skip_ranges(ch):
            if duty < a or duty > b:
                sides[(lo, hi)] = "below" if duty < a else "above"
                continue
            mid, side = (a + b) / 2, sides.get((lo, hi))
            if side is None:
                side = "below" if duty < mid else "above"
            elif side == "below" and duty >= mid + BAND_HYST:
                side = "above"
            elif side == "above" and duty <= mid - BAND_HYST:
                side = "below"
            if (side == "below" and a - 1 < floor) or (side == "above" and b + 1 > top):
                side = "above" if side == "below" else "below"
            to = a - 1 if side == "below" else b + 1
            if not floor <= to <= top:
                continue  # the band covers every speed this fan may run at: leave it
            sides[(lo, hi)] = side
            info = {"rpm": [lo, hi], "side": side, "from": duty, "duty": to}
            duty = to
        return duty, info

    def set_bands(self, body):
        """#41: {"id", "bands": [[lo, hi], ...]} rpm ranges a fan on a curve or target never sits in
        (some speeds make a case or radiator resonate). Needs a calibration; [] removes them."""
        with self.lock:
            ch = self.channels().get(body.get("id"))
            if ch is None or ch.kind == "pump":
                raise ApiError("bands are for fans")
            bands = body.get("bands")
            if not isinstance(bands, list) or len(bands) > 4:
                raise ApiError("bands must be a list of up to 4 [from, to] rpm ranges")
            clean = []
            for b in bands:
                try:
                    lo, hi = sorted(int(round(float(x))) for x in b)
                except (TypeError, ValueError):
                    raise ApiError("a band is [from, to] in rpm") from None
                if not 0 < lo < hi <= 20000 or hi - lo < 20:
                    raise ApiError("a band is 20 rpm wide or more, from 1 to 20000 rpm")
                clean.append([lo, hi])
            clean.sort()
            if any(clean[i][0] <= clean[i - 1][1] for i in range(1, len(clean))):
                raise ApiError("bands must not overlap")
            if clean and ch.id not in self.state["calibration"]:
                raise ApiError(f"calibrate {ch.label} first: ThermalHub needs to know which duty gives which rpm")
            if clean:
                self.state["bands"][ch.id] = clean
            else:
                self.state["bands"].pop(ch.id, None)
            self.band_side.pop(ch.id, None)
            self.band_trim.pop(ch.id, None)
            if (self.state["channels"].get(ch.id) or {}).get("mode") == "fixed" and ch.id not in self.calibrating:
                self._apply(ch, self.state["channels"][ch.id], self.control.get(ch.id, {}).get("by", "set by hand"))
            self.save()
            self.rev += 1
            return clean

    def _driven(self, ch):
        """Other fans whose duty ThermalHub sets (Fixed, Curve or Target), so it knows their speed."""
        return [
            c
            for c in self.channels().values()
            if c is not ch and c.kind != "pump" and (self.state["channels"].get(c.id) or {}).get("mode") in ("fixed", *SOFTWARE)
        ]

    def _apart(self, ch, duty):
        """#40: fans a few rpm apart beat (a slow throb). With keep_apart_rpm set, a calibrated fan on a
        curve or target is raised just enough (at most APART_MAX %) to turn that many rpm away from
        every other calibrated fan ThermalHub drives, from each one's calibration table and its own
        duty as last written. Fixed fans keep the duty you chose and are steered around; fans that
        move are placed slowest first. Returns {"duty", "from", "gap"} when ch was raised, else None."""
        gap = int(self.cfg.get("keep_apart_rpm") or 0)
        cal = self.state["calibration"]
        if not gap or ch.id not in cal or ch.kind == "pump":
            return None

        def rpm(c, d):
            return interpolate(cal[c.id]["table"], d)

        taken, moving = [], {ch: duty}
        for c in self._driven(ch):
            if c.id not in cal or c.id in self.calibrating or f"write:{c.id}" in self.alerts or f"reclaim:{c.id}" in self.alerts:
                continue
            cfg = self.state["channels"][c.id]
            if cfg["mode"] == "fixed":
                taken.append((rpm(c, (self.fixed_band.get(c.id) or {}).get("duty", cfg["duty"])), c))
            elif c.id in self.sw_base:
                moving[c] = self.sw_base[c.id]
        for c in sorted(moving, key=lambda c: (rpm(c, moving[c]), c.id)):
            d = b = moving[c]
            top = min(int(c.hw_max), b + APART_MAX)

            def clash(d, c=c):
                return [o for r, o in taken if r > 0 and abs(rpm(c, d) - r) < gap] if rpm(c, d) > 0 else []

            near = clash(d)
            while d < top and clash(d):
                d += 1
            if c is ch:
                return {"duty": d, "from": near[0].label, "gap": gap} if d != b else None
            taken.append((rpm(c, d), c))
        return None

    def _step(self, ch, cfg, target, now_please, now=None):
        """#39: move towards target at most step_up / step_down % per second (0 = no limit). Kept
        as a float per channel, so slow rates add up across passes despite the 2 % write rule. A
        new setting or a missing sensor (100 %) is never slowed."""
        now = time.monotonic() if now is None else now
        prev = self.step_at.get(ch.id)
        d = target
        if prev and not now_please:
            last, t = prev
            up, down = cfg.get("step_up", 0), cfg.get("step_down", 0)
            if up and target > last:
                d = min(target, last + up * (now - t))
            elif down and target < last:
                d = max(target, last - down * (now - t))
        self.step_at[ch.id] = (d, now)
        return d

    def _slow(self, src):
        """Sensors slow enough for a 2 s PI loop: the coolant, or a virtual sensor made from it."""
        if not isinstance(src, str):
            return False
        v = next((v for v in self.state.get("virtual", []) if v["id"] == src), None)
        return (v["a"] if v else src).startswith("liquid:")

    def _run_target(self, ch, cfg, force=False, now=None):
        """#38: hold cfg["source"] at cfg["target"] with as little duty as it takes (PI, velocity form:
        each pass moves the duty by kp·Δerror + ki·error·dt, at most slew %/s, within floor and max).
        No reading, or TARGET_PANIC °C over the target: 100 % at once."""
        now = time.monotonic() if now is None else now
        v = self.source_value(cfg["source"])
        floor, top = self.floor(ch), int(ch.hw_max)
        prev = self.pi.get(ch.id)
        if v is None or v >= cfg["target"] + TARGET_PANIC:
            u, e = top, None
        else:
            e = v - cfg["target"]
            kp, ki, slew = FEELS[cfg.get("feel", "normal")]
            if prev is None:  # taking over: from where the fan is, plus the push for today's error
                u = self.sw_base.get(ch.id, self.sw_last.get(ch.id, 50)) + kp * e
            else:
                u0, e0, t0 = prev
                dt = now - t0
                du = kp * (e - (e if e0 is None else e0)) + ki * e * dt
                u = u0 + max(-slew * dt, min(slew * dt, du))
        u = min(top, max(floor, u))
        self.pi[ch.id] = (u, e, now)
        out = self._write_sw(ch, int(round(u)), force, e is not None)
        self.curve_why[ch.id] = {
            "source": cfg["source"],
            "temp": None if v is None else round(v, 1),
            "base": int(round(u)),
            **out,
            "duty": self.sw_last[ch.id],
        }

    def _who(self, ch):
        return "the GPU driver" if ch.kind == "gpu" else "the BIOS" if ch.backend == "hwmon" else "the device"

    def _drive(self, ch, cfg, now=None):
        """One curve pass, with #30's cutoff: after WRITE_GIVEUP s of failed writes the channel is
        handed back and an alert raised; it is tried again each WRITE_RETRY s until a write works."""
        now = time.monotonic() if now is None else now
        aid = f"write:{ch.id}"
        if aid in self.alerts and now - self.write_fail[ch.id] < WRITE_RETRY:
            return
        try:
            (self._run_target if cfg["mode"] == "target" else self._run_curve)(ch, cfg, force=aid in self.alerts)
        except Exception as e:
            if ch.id not in self.write_fail:
                log.error("%s: curve write failed: %s", ch.id, e)
            since = self.write_fail.setdefault(ch.id, now)
            if aid in self.alerts:
                self.write_fail[ch.id] = now  # failed again: wait another WRITE_RETRY
            elif now - since >= WRITE_GIVEUP:
                self._release_channel(ch)
                self.sw_last.pop(ch.id, None)
                self.sw_base.pop(ch.id, None)
                self.write_fail[ch.id] = now
                a = {
                    "id": aid,
                    "kind": "write",
                    "since": time.time(),
                    "message": f"Can't set {ch.label} ({ch.group}): {e}. Handed back to {self._who(ch)}; "
                    "ThermalHub tries again each minute.",
                }
                self.alerts[aid] = a
                log.warning("%s", a["message"])
                self._notify({**a, "state": "alert"})
                self.rev += 1
            return
        if self.write_fail.pop(ch.id, None) is not None and self.alerts.pop(aid, None):
            log.info("%s: writes work again; back on its curve", ch.id)
            self._notify(
                {"id": aid, "kind": "write", "state": "cleared", "message": f"Back on its curve: {ch.label} ({ch.group})"}
            )
            self.rev += 1

    def _src_label(self, src):
        if src.startswith(COMBINED):
            names = [self._src_label(s) for s in src[4:].split("|")]
            return ("hottest of " if src.startswith("max:") else "average of ") + ", ".join(names)
        return next((s["label"] for s in self.sources() if s["id"] == src), src)

    def why(self, ch, cfg):
        """Who controls the channel and, on a curve, how it got its duty: for the dashboard and /api/state."""
        mode = (cfg or {}).get("mode")
        out = {"mode": mode, **self.control.get(ch.id, {})}
        if ch.id in self.listening:
            left = max(0, round(self.listening[ch.id] - time.monotonic()))
            text = f"Finding speeds by ear: {self.calibrating[ch.id]}, back to its setting in {left} s"
        elif ch.id in self.calibrating:
            text = "Calibrating: ThermalHub is stepping the fan through its speeds"
        elif ch.id in self.bench_chans and self.bench:
            text = f"Cooling benchmark: held at {self.bench_chans[ch.id]} % until it ends, then back to its setting"
        elif self.dust_until and ch in self.dust_chans:
            text = f"Dust clear: 100 % for {self._dust_left()} s more, then back to its setting"
        elif f"reclaim:{ch.id}" in self.alerts:
            who = self._who(ch)
            text = f"{who[0].upper()}{who[1:]} keeps taking it back, so it controls it; save a setting to try again"
        elif f"write:{ch.id}" in self.alerts:
            who = self._who(ch)
            text = f"Writes to it fail, so {who} controls it; ThermalHub tries again each minute"
        elif mode == "auto" or mode is None:
            who = self._who(ch)
            text = f"{who[0].upper()}{who[1:]} controls it"
        elif mode == "hardware":
            text = "The cooler runs its own curve on liquid temperature, even without ThermalHub"
        elif mode == "fixed":
            text = f"ThermalHub holds it at {cfg['duty']} %" + self._apart_why(ch, {"band": self.fixed_band.get(ch.id)})
        elif mode == "target":
            w = self.curve_why.get(ch.id) or {}
            name, f = self._src_label(cfg["source"]), "+.1f" if self._is_delta(cfg["source"]) else ".1f"
            goal = f"target {cfg['target']:{f}} °C"
            if w.get("temp") is None:
                text = f"{name} has no reading, so it runs at 100 %" if w else f"ThermalHub holds {name} at its {goal}"
            elif w["temp"] >= cfg["target"] + TARGET_PANIC:
                text = f"{name} is {w['temp']:{f}} °C, {TARGET_PANIC} °C over its {goal}, so it runs at 100 %"
            else:
                text = f"{name} is {w['temp']:{f}} °C, {goal} ({cfg.get('feel', 'normal')}) → {w.get('base', w['duty'])} %"
                text += self._apart_why(ch, w)
        else:
            w = self.curve_why.get(ch.id)
            if not w:
                text = "ThermalHub runs a curve"
            else:
                out.update(w)
                name = self._src_label(w["source"])
                if w["temp"] is None:
                    text = f"{name} has no reading, so it runs at 100 %"
                else:
                    f = "+.1f" if self._is_delta(w["source"]) else ".1f"  # a signed number is a difference
                    parts = [f"{name} is {w['temp']:{f}} °C"]
                    if w["eased"] != w["temp"]:
                        parts.append(f"eased to {w['eased']:{f}} °C by the {cfg['response']:g} s response time")
                    if w["used"] != w["eased"]:
                        parts.append(f"hysteresis holds {w['used']:{f}} °C until it moves {cfg['hysteresis']:g} °C")
                    text = ", ".join(parts) + f" → {w['curve']} % on the curve"
                    if w["target"] > w["curve"]:
                        text += f", raised to the {w['target']} % minimum"
                    elif w["target"] < w["curve"]:
                        text += f", capped at {w['target']} %"
                    stepped = w.get("stepped", w["target"])
                    if stepped != w["target"]:
                        up = w["target"] > stepped
                        rate = cfg["step_up" if up else "step_down"]
                        text += f"; {'rising' if up else 'falling'} to it at {rate:g} % a second, now {stepped} %"
                    text += self._apart_why(ch, w)
                    if w["duty"] != w.get("want", stepped):
                        text += f"; kept at {w['duty']} % (changes under 2 % are skipped)"
        if out.get("by") and ch.id not in self.listening:
            text += f" · {out['by']}, {time.strftime('%H:%M', time.localtime(out['since']))}"
        out["text"] = text
        return out

    def _apart_why(self, ch, w):
        """#41's skipped band and #40's keep-apart raise, for "why this speed"."""
        out, k = "", w.get("band")
        if k:
            out = f"; {k['from']} % is in the {k['rpm'][0]}–{k['rpm'][1]} rpm band it skips, so it runs {k['side']} it at {k['duty']} %"
        a = w.get("apart")
        if a:
            return out + f"; raised to {a['duty']} % to turn {a['gap']} rpm away from {a['from']}, so they don't beat"
        if "source" in w and self.cfg.get("keep_apart_rpm") and ch.id not in self.state["calibration"] and self._driven(ch):
            return out + "; not kept apart from the other fans until it is calibrated"
        return out

    def _default_for(self, ch):
        if ch.backend == "liquidctl" and "hardware" in ch.modes:
            fb = self.cfg["fallback_curves"].get(ch.kind)
            if fb:
                return {"mode": "hardware", "points": fb}
        return None

    def _apply_saved(self, chans):
        for ch in chans:
            cfg = self.state["channels"].get(ch.id) or self._default_for(ch)
            if not cfg:
                continue
            try:
                self._apply(ch, self.validate(ch, cfg, strict=False))
            except Exception as e:
                log.error("%s: restore failed: %s", ch.id, e)

    # ------------------------------------------------------------------ startup / connect
    def start_static(self):
        """hwmon + NVIDIA: recover from a crash, then restore saved fixed/curve settings."""
        with self.lock:
            self.state["clean_stop"] = False
            try:
                self.save()  # a crash from here on must trigger a full --release
            except OSError as e:
                log.error("could not save state: %s", e)
            self.sysmon.sample()
            self._refresh_sources()
            static = (self.hw.channels() if self.hw else []) + (self.nv.channels() if self.nv else [])
            byid = {c.id: c for c in static}
            for cid, orig in list(self.state["hw_original"].items()):
                ch = byid.get(cid)
                if not ch:
                    continue
                mode = (self.state["channels"].get(cid) or {}).get("mode")
                if mode in ("fixed", *SOFTWARE):
                    if ch.backend == "hwmon":
                        ch.original = orig  # keep the real pre-bridge value
                    else:
                        ch.taken = True
                else:
                    try:
                        ch.set_auto(original=orig)
                        log.info("%s: restored to automatic control after unclean stop", cid)
                    except Exception as e:
                        log.error("%s: could not restore: %s", cid, e)
                    self._forget(cid)
            self._apply_saved(static)

    def connect_lc(self):
        with self.lock:
            self.lc.connect(self.find_devices)
            self.lc_seen |= set(self.lc.devices)
            for dev in self.lc.devices.values():
                self._apply_saved(dev.channels)
                self.light_sent.clear()  # the loop re-sends temperature colours
                for ch, cfg in self.state["color"].get(dev.key, {}).items():
                    if ch in dev.color_channels and cfg.get("mode") != "temperature":
                        try:
                            self.lc.set_color(dev, ch, cfg)
                        except Exception as e:
                            log.error("%s/%s: restore color failed: %s", dev.key, ch, e)
                if dev.lcd:
                    for err in self._restore_lcd(dev):
                        log.error("%s/lcd restore failed: %s", dev.key, err)
            self.need_reconnect = False
            self.last_connect = time.monotonic()
            self.rev += 1

    def _rekey_openrgb(self):
        """Settings saved by 0.1.x are keyed by list position ("0:name"); re-key them by stable id."""
        changed = False
        for saved in [self.state["openrgb"]] + [p.get("openrgb", {}) for p in self.state["presets"].values()]:
            for old in [k for k in saved if k.split(":", 1)[0].isdigit()]:
                new = self.orgb.current_id(old)
                if new and new != old:
                    saved[new] = saved.pop(old)
                    changed = True
        if changed:
            self.save()

    def _apply_openrgb(self):
        self._rekey_openrgb()
        self.light_sent = {k: v for k, v in self.light_sent.items() if not k.startswith("orgb:")}
        for dev_id, cfg in self.state["openrgb"].items():
            if cfg.get("mode") == "temperature":
                continue  # the loop sends it
            try:
                self.orgb.apply(dev_id, cfg)
            except KeyError:
                pass  # device not present right now
            except Exception as e:
                log.error("OpenRGB %s: restore failed: %s", dev_id, e)

    # ------------------------------------------------------------------ API operations
    def set_channel(self, body):
        with self.lock:
            ch = self.channels().get(body.get("id"))
            if not ch:
                raise ApiError(f"unknown channel '{body.get('id')}'", 404)
            self._no_bench()
            cfg = self.validate(ch, body)
            try:
                self._apply(ch, cfg, "set by hand")
            except Exception:
                # A half-done change (header taken, speed write failed) must not strand the fan:
                # go back to the previous setting; one still failing is then the loop's (#30).
                try:
                    self._apply(ch, self.state["channels"].get(ch.id) or {"mode": "auto"}, "kept after a failed change")
                except Exception as e:
                    log.error("%s: could not go back to the previous setting (%s); handing it back", ch.id, e)
                    self._release_channel(ch)
                raise
            self.state["channels"][ch.id] = cfg
            self.save()
            return cfg

    def set_speed_v1(self, body):
        """Compatibility with the v1 /api/speed body."""
        mode = {"liquid": "hardware", "cpu": "curve"}.get(body.get("mode"), body.get("mode"))
        b = {**body, "id": f"lc:{body.get('device')}:{body.get('channel')}", "mode": mode}
        if body.get("mode") == "cpu":
            b["source"] = "cpu"
        return self.set_channel(b)

    def _dev(self, key):
        dev = self.lc.devices.get(key)
        if not dev:
            raise ApiError(f"unknown device '{key}'", 404)
        return dev

    def set_color(self, body):
        with self.lock:
            dev = self._dev(body.get("device"))
            ch, mode = body.get("channel"), body.get("mode")
            if ch not in dev.color_channels:
                raise ApiError(f"{dev.key} has no lighting channel '{ch}'")
            if mode == "temperature" and "fixed" in dev.color_modes:
                cfg = self._check_temp(body)
            else:
                if mode not in dev.color_modes:
                    raise ApiError(f"unsupported mode '{mode}'")
                colors = body.get("colors") or []
                if not all(_hex_ok(c) for c in colors):
                    raise ApiError("colors must be #rrggbb strings")
                mn, mx = dev.color_modes[mode]
                if len(colors) < mn:
                    raise ApiError(f"mode '{mode}' needs at least {mn} color(s)")
                speed = body.get("speed", "normal")
                direction = body.get("direction", "forward")
                if speed not in SPEEDS or direction not in ("forward", "backward"):
                    raise ApiError("bad speed or direction")
                cfg = {"mode": mode, "colors": colors[:mx] if mx else [], "speed": speed, "direction": direction}
                self.lc.set_color(dev, ch, cfg)
            chans = self.state["color"].setdefault(dev.key, {})
            if ch == "sync":
                chans.clear()
            chans.pop(ch, None)
            chans[ch] = cfg
            self.save()
            self.light_sent.pop(f"lc:{dev.key}:{ch}", None)
            self._run_lighting()
            return cfg

    def _check_temp(self, body):
        """Temperature colour: {"source", "colors": 2-3 #rrggbb, "range": [low, high] °C}."""
        src = body.get("source")
        if src not in {s["id"] for s in self.sources()}:
            raise ApiError(f"unknown sensor '{src}'")
        colors = body.get("colors") or []
        if not 2 <= len(colors) <= 3 or not all(_hex_ok(c) for c in colors):
            raise ApiError("temperature colours need 2 or 3 #rrggbb colours")
        try:
            lo, hi = (int(v) for v in body.get("range") or [])
        except (TypeError, ValueError):
            raise ApiError("range must be [low, high] in °C") from None
        if not 0 <= lo < hi <= 120:
            raise ApiError("range must be low < high, within 0-120 °C")
        return {"mode": "temperature", "source": src, "colors": colors, "range": [lo, hi]}

    def _signal_reason(self):
        """Why the lights should show the alert now, or None."""
        sig = self.state["signal"]
        t = sig.get("temp")
        v = self.src_values.get(t["source"]) if t else None
        if v is not None:
            self.sig_hot = v >= t["above"] or (self.sig_hot and v > t["above"] - 3)
        if time.monotonic() < self.sig_test:
            return "Test"
        if not sig["enabled"]:
            return None
        stalls = [a for a in self.alerts.values() if a["kind"] == "stall"]
        if sig["stall"] and stalls:
            return stalls[0]["message"]
        lost = [f["name"] for f in self.lc.failed] + sorted(self.lc_seen - set(self.lc.devices))
        if sig["lost"] and lost:
            return f"Device lost: {', '.join(lost)}"
        if t and self.sig_hot:
            return f"{self._src_label(t['source'])} is over {t['above']:{'+' if self._is_delta(t['source']) else ''}} °C"
        return None

    def _signal_targets(self):
        """(key, send) for each light the alert may use: the lighting ThermalHub sets, as
        chosen in the alert settings (none chosen: all). Hidden and paused OpenRGB devices are left out."""
        chosen = set(self.state["signal"]["devices"])
        for dev in self.lc.devices.values():
            if "fixed" in dev.color_modes and (not chosen or f"lc:{dev.key}" in chosen):
                for ch in self.state["color"].get(dev.key, {}):
                    if ch in dev.color_channels:
                        yield (
                            f"lc:{dev.key}:{ch}",
                            lambda h, d=dev, c=ch: self.lc.set_color(d, c, {"mode": "fixed", "colors": [h]}),
                        )
        if self.orgb.connected and not self.orgb.paused:
            for dev_id in self.state["openrgb"]:
                if not chosen or f"orgb:{dev_id}" in chosen:
                    yield (
                        f"orgb:{dev_id}",
                        lambda h, d=dev_id: self.orgb.apply(d, {"mode": self.orgb.solid_mode(d), "colors": [h]}),
                    )

    def _restore_lighting(self):
        """Every saved lighting setting again (temperature colours: the loop re-sends them)."""
        errors = []
        self.light_sent.clear()
        for dev in self.lc.devices.values():
            for ch, cfg in self.state["color"].get(dev.key, {}).items():
                if cfg.get("mode") == "temperature" or ch not in dev.color_channels:
                    continue
                try:
                    self.lc.set_color(dev, ch, cfg)
                except Exception as e:
                    errors.append(f"{dev.name} {ch}: {e}")
        if self.orgb.connected and not self.orgb.paused:
            self._apply_openrgb()
        return errors

    def _run_lighting(self):
        """The alert signal while there is a problem, else temperature colours: send each target its
        colour when it changes."""
        reason = self._signal_reason()
        if reason != self.signal:
            log.info("alert lighting: %s", reason or "cleared")
            if self.signal and not reason:
                self._restore_lighting()
            self.signal = reason
            self.rev += 1
        busy = set()
        if reason:
            self.blink = not self.blink
            sig = self.state["signal"]
            h = sig["color"] if self.blink or not sig["flash"] else "#000000"
            for key, send in list(self._signal_targets()):
                busy.add(key)
                self._send(key, h, send)
        for dev in self.lc.devices.values():
            for ch, cfg in self.state["color"].get(dev.key, {}).items():
                if cfg.get("mode") == "temperature" and ch in dev.color_channels and f"lc:{dev.key}:{ch}" not in busy:
                    self._send_temp(
                        f"lc:{dev.key}:{ch}",
                        cfg,
                        lambda h, d=dev, c=ch: self.lc.set_color(d, c, {"mode": "fixed", "colors": [h]}),
                    )
        if self.orgb.connected and not self.orgb.paused:
            for dev_id, cfg in self.state["openrgb"].items():
                if cfg.get("mode") == "temperature" and f"orgb:{dev_id}" not in busy:
                    self._send_temp(
                        f"orgb:{dev_id}",
                        cfg,
                        lambda h, d=dev_id: self.orgb.apply(d, {"mode": self.orgb.solid_mode(d), "colors": [h]}),
                    )

    def _send_temp(self, key, cfg, send):
        t = self.src_values.get(cfg["source"])
        if t is None:
            return  # keep the last colour until the sensor is back
        self._send(key, temp_hex(cfg, round(t)), send)  # whole degrees: no resend for sensor noise

    def _send(self, key, h, send):
        if self.light_sent.get(key) == h:
            return
        try:
            send(h)
            self.light_sent[key] = h
        except KeyError:
            pass  # OpenRGB device not present right now
        except OSError as e:
            if key.startswith("orgb:"):
                self.orgb.drop(e)
            else:
                log.warning("%s: colour: %s", key, e)
        except Exception as e:
            log.warning("%s: colour: %s", key, e)

    def set_signal(self, body):
        """Alert lighting: {"enabled", "color", "flash", "stall", "lost", "temp": {"source", "above"} | null,
        "devices": [target ids, none = all]}, any subset; {"test": true} shows it for SIGNAL_TEST s."""
        with self.lock:
            if body.get("test"):
                self.sig_test = time.monotonic() + SIGNAL_TEST
                self._run_lighting()
                return {"test": SIGNAL_TEST}
            sig = dict(self.state["signal"])
            for k in ("enabled", "flash", "stall", "lost"):
                if k in body:
                    sig[k] = bool(body[k])
            if "color" in body:
                if not _hex_ok(body["color"]):
                    raise ApiError("color must be #rrggbb")
                sig["color"] = body["color"]
            if "temp" in body:
                t = body["temp"]
                if t is not None:
                    if t.get("source") not in {s["id"] for s in self.sources()}:
                        raise ApiError(f"unknown sensor '{t.get('source')}'")
                    try:
                        above = int(t.get("above"))
                    except (TypeError, ValueError):
                        raise ApiError("above must be °C") from None
                    lo, hi = (1, 50) if self._is_delta(t["source"]) else (30, 110)  # a difference sensor: a few degrees
                    if not lo <= above <= hi:
                        raise ApiError(f"above must be {lo}-{hi} °C")
                    t = {"source": t["source"], "above": above}
                sig["temp"] = t
            if "devices" in body:
                devs = body["devices"]
                if not isinstance(devs, list) or not all(isinstance(d, str) for d in devs):
                    raise ApiError("devices must be a list of ids")
                sig["devices"] = devs
            if self.signal:  # start again from normal lighting with the new settings
                self._restore_lighting()
                self.signal = None
            self.state["signal"] = sig
            self.save()
            self._run_lighting()
            return sig

    def sync_lighting(self, body):
        """One setting on every NZXT and OpenRGB lighting device:
        {"mode": "static" | "off" | "temperature", "colors", "source", "range"}. Each device keeps it as
        its own setting, so a device changed afterwards simply overrides it."""
        mode = body.get("mode")
        if mode not in ("static", "off", "temperature"):
            raise ApiError("mode must be static, off or temperature")
        colors = body.get("colors") or []
        if mode == "static" and not (colors and _hex_ok(colors[0])):
            raise ApiError("static needs a #rrggbb colour")
        if mode == "temperature":
            self._check_temp(body)  # refuse before touching any device
        colors = {"static": colors[:1], "off": []}.get(mode, colors)
        done, errors = set(), []

        def run(key, name, fn, b):
            try:
                fn(b)
                done.add(key)
            except Exception as e:
                errors.append(f"{name}: {e}")

        with self.lock:
            for dev in self.lc.devices.values():
                for ch in ["sync"] if "sync" in dev.color_channels else dev.color_channels:
                    lm = {"static": "fixed"}.get(mode, mode)
                    run(
                        dev.key,
                        dev.name,
                        self.set_color,
                        {**body, "device": dev.key, "channel": ch, "mode": lm, "colors": colors},
                    )
            if self.orgb.connected:
                for d in self.orgb.describe()["devices"]:
                    names = [m["name"] for m in d["modes"]]
                    solid = self.orgb.solid_mode(d["id"])
                    if mode == "temperature":
                        b = {**body, "mode": "temperature"}
                    elif mode == "off" and "Off" in names:
                        b = {"mode": "Off", "colors": []}
                    elif solid:
                        b = {"mode": solid, "colors": colors or ["#000000"]}
                    else:
                        errors.append(f"{d['name']}: no steady-colour mode")
                        continue
                    run(d["id"], d["name"], self.set_openrgb, {**b, "device": d["id"]})
        return {"devices": len(done), "errors": errors}

    def set_lcd(self, body):
        with self.lock:
            dev = self._dev(body.get("device"))
            if not dev.lcd:
                raise ApiError(f"{dev.key} has no LCD")
            action, value = body.get("action"), body.get("value")
            if action == "brightness":
                value = int(value)
                if not 0 <= value <= 100:
                    raise ApiError("brightness must be 0-100")
            elif action == "orientation":
                value = int(value)
                if value not in (0, 90, 180, 270):
                    raise ApiError("orientation must be 0, 90, 180 or 270")
            elif action == "screen":
                if value != "liquid":
                    raise ApiError("screen must be 'liquid'; use action 'image' or 'sensors' for the others")
            elif action == "image":
                self._save_lcd_image(dev, value)
                action, value = "screen", "image"
            elif action == "sensors":
                lcd = self.state["lcd"].setdefault(dev.key, {})
                lcd["sensors"] = self._check_sensor_pages(dev, value)
                action, value = "screen", "sensors"
            elif action == "tilt":  # for a pump head mounted at an angle; pictures only
                value = int(value)
                if not -45 <= value <= 45:
                    raise ApiError("tilt must be -45 to 45 degrees")
            else:
                raise ApiError("action must be brightness, orientation, screen, image or tilt")
            lcd = self.state["lcd"].setdefault(dev.key, {})
            lcd[action] = value
            if action != "tilt":
                self._set_lcd(dev, action, value)
            if action in ("orientation", "tilt") and lcd.get("screen") in ("image", "sensors"):
                self._set_lcd(dev, "screen", lcd["screen"])  # the picture is turned as it is sent
            self.save()
            return {action: value}

    # ------------------------------------------------------------------ LCD pictures
    MAX_IMAGE_PIXELS = 4096 * 4096
    LCD_MIN_GAP = 5  # seconds between sensor frames that only update values

    def _lcd_image(self, dev):
        return os.path.join(os.path.dirname(self.cfg["state_file"]), f"lcd-{dev.key}.png")

    def _save_lcd_image(self, dev, data):
        """Check an uploaded picture (base64, or a data: URL), crop it to the screen and keep it,
        so it can be sent again after a reconnect or a rotation."""
        import base64
        import binascii
        import io

        from PIL import Image, ImageOps

        if not isinstance(data, str) or not data:
            raise ApiError("image must be base64 data")
        try:
            raw = base64.b64decode(data.split(",", 1)[-1], validate=True)
            im = Image.open(io.BytesIO(raw))
            if im.width * im.height > self.MAX_IMAGE_PIXELS:  # checked before decoding the pixels
                raise ApiError("image is too large (at most 4096 × 4096)")
            im = ImageOps.exif_transpose(im).convert("RGB")
        except ApiError:
            raise
        except (binascii.Error, OSError, ValueError, Image.DecompressionBombError):
            raise ApiError("not an image ThermalHub can read (PNG, JPEG, GIF, WebP or BMP)") from None
        size = tuple(getattr(dev.drv, "lcd_resolution", None) or (240, 240))
        ImageOps.fit(im, size).save(self._lcd_image(dev))

    def _check_sensor_pages(self, dev, v):
        """{"pages": [page, ...up to 6], "seconds": 3-60}. A page is [source id, ...up to 3], ["image"],
        ["gauge", source id], ["load"] (CPU and GPU usage with their temperatures) or
        ["history", source id, minutes 10-60]."""
        if not isinstance(v, dict) or not isinstance(v.get("pages"), list) or not 1 <= len(v["pages"]) <= 6:
            raise ApiError("sensors needs 1 to 6 pages")
        known = {s["id"] for s in self.sources()}
        pages = []
        for p in v["pages"]:
            if not isinstance(p, list) or not 1 <= len(p) <= 3:
                raise ApiError("a page shows 1 to 3 sensors, or your picture")
            if p == ["image"]:
                if not os.path.exists(self._lcd_image(dev)):
                    raise ApiError("upload a picture first")
            elif p == ["load"]:
                pass
            elif p[0] == "gauge":
                if len(p) != 2 or p[1] not in known:
                    raise ApiError(f"a gauge shows one known sensor: {p}")
            elif p[0] == "history":
                if len(p) != 3 or p[1] not in known or not isinstance(p[2], int) or not 10 <= p[2] <= 60:
                    raise ApiError(f"a history shows one known sensor over 10-60 minutes: {p}")
            elif not all(isinstance(s, str) and s in known for s in p):
                raise ApiError(f"unknown sensor in {p}")
            pages.append(list(p))
        seconds = int(v.get("seconds") or 10)
        if not 3 <= seconds <= 60:
            raise ApiError("seconds per page must be 3 to 60")
        return {"pages": pages, "seconds": seconds}

    def _lcd_sent(self, dev):
        return self._lcd_image(dev)[: -len(".png")] + "-sent.png"

    def _send_frame(self, dev, im):
        """Tilt, keep as the dashboard's preview, and send to the screen."""
        from PIL import Image

        tilt = self.state["lcd"].get(dev.key, {}).get("tilt") or 0
        if tilt:
            im = im.rotate(-tilt, resample=Image.Resampling.BICUBIC)  # positive = clockwise
        path = self._lcd_sent(dev)
        im.save(path)
        self.lc.set_lcd(dev, "image", path)
        self.lcd_frames[dev.key] = (self.lcd_frames.get(dev.key) or 0) + 1  # None after the coolant screen

    def _set_lcd(self, dev, action, value):
        if action == "screen" and value == "image":
            from PIL import Image

            self._send_frame(dev, Image.open(self._lcd_image(dev)))
        elif action == "screen" and value == "sensors":
            self.lcd_shown.pop(dev.key, None)
            self._run_lcd(dev)
        else:
            self.lc.set_lcd(dev, action, value)
            if action == "screen":  # back to the cooler's own screen: no preview
                self.lcd_frames[dev.key] = None

    def lcd_preview(self, key):
        """The last frame sent to a screen (PNG bytes), or None when the cooler draws its own."""
        with self.lock:
            dev = self.lc.devices.get(key)
            if not dev or not self.lcd_frames.get(key):
                return None
            try:
                with open(self._lcd_sent(dev), "rb") as f:
                    return f.read()
            except OSError:
                return None

    def _run_lcd(self, dev, now=None):
        """Sensor screens: draw the current page and send it when the page or a value changes."""
        from PIL import Image

        cfg = self.state["lcd"].get(dev.key, {}).get("sensors")
        if not cfg:
            return
        now = time.time() if now is None else now
        i = int(now // cfg["seconds"]) % len(cfg["pages"])
        page = cfg["pages"][i]
        size = tuple(getattr(dev.drv, "lcd_resolution", None) or (240, 240))
        draw, shown = self._lcd_page(page, size)
        shown = (i, shown)
        last = self.lcd_shown.get(dev.key)
        if shown == last:
            return
        if last and last[0] == i and time.monotonic() - self.lcd_sent_at.get(dev.key, 0) < self.LCD_MIN_GAP:
            return  # same page, new values: a send takes about 1 s, so not more often than this
        im = Image.open(self._lcd_image(dev)) if page == ["image"] else draw()
        self._send_frame(dev, im)
        self.lcd_shown[dev.key] = shown
        self.lcd_sent_at[dev.key] = time.monotonic()

    def _lcd_page(self, page, size):
        """(draw, shown) for a sensor-screen page: shown holds what the frame shows, rounded as drawn,
        so a frame is only drawn and sent when it would look different."""
        from . import lcdscreen

        if page == ["image"]:
            return None, "image"
        srcs = {s["id"]: s for s in self.sources()}

        def val(sid):
            t = srcs.get(sid, {}).get("value")
            return None if t is None else round(t)

        def name(sid):
            return lcdscreen.short_label(srcs.get(sid, {"id": sid}))

        if page[0] == "gauge":
            sid = page[1]
            lo, hi = (20, 50) if sid.startswith("liquid:") else (20, 100)
            args = (name(sid), val(sid), lo, hi)
            return lambda: lcdscreen.gauge(*args, size), ("gauge", *args)
        if page[0] == "load":
            gpu = next((s for s in srcs.values() if s.get("kind") == "gpu"), None)
            busy = self.nv.usage() if self.nv and self.nv.ok else self.sysmon.data.get("gpu_busy")
            rows = [("CPU", self.sysmon.data.get("cpu_total"), val("cpu"))]
            if gpu or busy is not None:
                rows.append(("GPU", busy, val(gpu["id"]) if gpu else None))
            rows = [(label, None if p is None else round(p), t) for label, p, t in rows]
            return lambda: lcdscreen.load(rows, size), ("load", tuple(rows))
        if page[0] == "history":
            sid, minutes = page[1], page[2]
            col = f"temp:{sid}"
            q = self.history.query(minutes, [col])
            k = q["columns"].index(col) if col in q["columns"] else None
            pts = [r[k] if k else None for r in q["rows"]]
            pts = [None] * (minutes * 60 // HISTORY_STEP - len(pts)) + pts  # a short history starts on the right
            step = max(1, len(pts) // 60)  # at most 60 points: plenty for 170 px, and fewer resends
            pts = [None if p is None else round(p * 2) / 2 for p in pts[::step]]  # half degrees: smooth, few resends
            args = (name(sid), val(sid), pts, minutes)
            return lambda: lcdscreen.history(*args, size), ("history", args[0], args[1], tuple(pts))
        vals = [(name(s), val(s)) for s in page]
        return lambda: lcdscreen.render(vals, size), tuple(vals)

    def _restore_lcd(self, dev):
        """Brightness, then rotation, then the screen, so a picture is sent the right way up."""
        errors = []
        for action in ("brightness", "orientation", "screen"):
            v = self.state["lcd"].get(dev.key, {}).get(action)
            if v is not None:
                try:
                    self._set_lcd(dev, action, v)
                except Exception as e:
                    errors.append(f"{action}: {e}")
        return errors

    def set_openrgb(self, body):
        with self.lock:
            if not self.orgb.connected:
                raise ApiError("OpenRGB is not connected", 409)
            dev_id = body.get("device")
            try:
                if body.get("mode") == "temperature":
                    if not self.orgb.solid_mode(dev_id):
                        raise ValueError("this device has no steady-colour mode")
                    cfg = self._check_temp(body)
                else:
                    colors = body.get("colors") or []
                    if not all(_hex_ok(c) for c in colors):
                        raise ApiError("colors must be #rrggbb strings")
                    speed = body.get("speed")
                    if speed is not None and not 0 <= float(speed) <= 100:
                        raise ApiError("speed must be 0-100")
                    zones = body.get("zones") or {}
                    if not isinstance(zones, dict) or len(zones) > 64 or not all(_hex_ok(c) for c in zones.values()):
                        raise ApiError("zones must map zone names to #rrggbb colours")
                    cfg = {"mode": str(body.get("mode")), "colors": colors[:16], "speed": speed}
                    if zones:
                        cfg["zones"] = {str(k)[:64]: v for k, v in zones.items()}
                    self.orgb.apply(dev_id, cfg)
            except (KeyError, ValueError) as e:
                raise ApiError(str(e.args[0]) if e.args else str(e)) from None
            except OSError as e:
                self.orgb.drop(e)
                raise ApiError(f"OpenRGB connection lost: {e}", 502) from e
            sid = self.orgb.current_id(dev_id) or dev_id
            self.state["openrgb"][sid] = cfg
            self.save()
            self.light_sent.pop(f"orgb:{sid}", None)
            self._run_lighting()
            return cfg

    def save_preset(self, body):
        name = str(body.get("name", "")).strip()[:40]
        if not name:
            raise ApiError("preset needs a name")
        with self.lock:
            self.state["presets"][name] = {k: copy.deepcopy(self.state[k]) for k in STATE_KEYS}
            self.save()
        return {"saved": name}

    def apply_preset(self, body, by=None):
        name = body.get("name")
        by = by or f"preset “{name}”"
        with self.lock:
            p = self.state["presets"].get(name)
            if not p:
                raise ApiError(f"no preset '{name}'", 404)
            self._no_bench()
            errors = self._apply_settings(p, by)
            self.last_preset = name
            self.save()
        return {"applied": name, "errors": errors}

    def _apply_settings(self, p, by):
        """Make p ({STATE_KEYS: …}, a preset or what game mode saved) the settings, and apply them."""
        with self.lock:
            for k in STATE_KEYS:
                self.state[k] = copy.deepcopy(p.get(k, {}))
            errors = []
            for ch in self.channels().values():
                cfg = self.state["channels"].get(ch.id)
                if cfg is None and ch.backend in ("hwmon", "nvidia"):
                    cfg = {"mode": "auto"}  # preset doesn't mention it: give it back to the BIOS
                if cfg is None:
                    cfg = self._default_for(ch)
                if cfg:
                    try:
                        self._apply(ch, self.validate(ch, cfg, strict=False), by)
                    except Exception as e:
                        errors.append(f"{ch.label}: {e}")
            errors += self._restore_lighting()
            for dev in self.lc.devices.values():
                if dev.lcd:
                    errors += [f"{dev.name} screen: {e}" for e in self._restore_lcd(dev)]
            return errors

    # ------------------------------------------------------------------ game mode (#36)
    def set_game(self, body):
        """{"enabled": bool, "preset": name}: apply the preset while a game runs, then put back the
        settings from before it."""
        with self.lock:
            g = self.state["game"]
            if "preset" in body:
                if body["preset"] not in self.state["presets"]:
                    raise ApiError(f"no preset '{body['preset']}'")
                g["preset"] = body["preset"]
            if "enabled" in body:
                if body["enabled"] and g["preset"] not in self.state["presets"]:
                    raise ApiError("choose the preset for games first")
                g["enabled"] = bool(body["enabled"])
            self.save()
            self.rev += 1
            return {k: g[k] for k in ("enabled", "preset")}

    def game_hook_call(self, body):
        """GameMode's [custom] start=/end= scripts: {"running": true|false}."""
        if not isinstance(body.get("running"), bool):
            raise ApiError('send {"running": true} or {"running": false}')
        with self.lock:
            self.game_hook = body["running"]
            self.game_checked = float("-inf")  # act on the next pass
        return {"running": self.game_hook}

    def _check_game(self, now=None):
        """Every 5 s: a game started → save the settings and apply the game preset; the last one
        ended → put the saved settings back. Kept in the state file, so a restart mid-game still
        puts them back."""
        now = time.monotonic() if now is None else now
        if now - self.game_checked < 5:
            return
        self.game_checked = now
        steam = sorted(steam_games())
        what = f"Steam game {steam[0]}" if steam else "a GameMode game" if self.game_hook else None
        if what != self.game_now:
            self.game_now = what
            self.rev += 1
        if what and self.bench:
            self._bench_end(f"{what} started")
        g = self.state["game"]
        if what and g["enabled"] and g["before"] is None and g["preset"] in self.state["presets"]:
            g["before"] = {k: copy.deepcopy(self.state[k]) for k in STATE_KEYS}
            errors = self._apply_settings(self.state["presets"][g["preset"]], f"game mode, while {what} runs")
            log.info("game mode: %s started, preset '%s'%s", what, g["preset"], f" with errors: {errors}" if errors else "")
            self.save()
        elif not what and g["before"] is not None:
            before, g["before"] = g["before"], None
            errors = self._apply_settings(before, "game mode: the game ended, settings from before it")
            log.info("game mode: game ended, settings put back%s", f" with errors: {errors}" if errors else "")
            self.save()

    # ------------------------------------------------------------------ automatic presets
    PROFILES = ("power-saver", "balanced", "performance")

    def set_schedule(self, body):
        """{"rules": [{"at": "HH:MM", "preset": name} | {"profile": "performance", "preset": name}]}"""
        rules = body.get("rules")
        if not isinstance(rules, list) or len(rules) > 20:
            raise ApiError("rules must be a list of at most 20")
        clean = []
        with self.lock:
            for r in rules:
                preset = str(r.get("preset", ""))
                if preset not in self.state["presets"]:
                    raise ApiError(f"no preset '{preset}'")
                if "at" in r:
                    at = str(r["at"])
                    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
                        raise ApiError("time must be HH:MM")
                    clean.append({"at": at, "preset": preset})
                elif r.get("profile") in self.PROFILES:
                    clean.append({"profile": r["profile"], "preset": preset})
                else:
                    raise ApiError(f"a rule needs a time or a power profile ({', '.join(self.PROFILES)})")
            self.state["schedule"] = clean
            self.save()
        return clean

    def _read_power_profile(self):
        """power-profiles-daemon's active profile, or None if it isn't installed or running."""
        if not shutil.which("powerprofilesctl"):
            return None
        try:
            out = subprocess.run(["powerprofilesctl", "get"], capture_output=True, text=True, timeout=5).stdout.strip()
        except Exception:
            return None
        return out if out in self.PROFILES else None

    def _run_schedule(self, now=None):
        """Apply a preset when its time is reached or its power profile becomes active. Rules fire on
        the change only, so a restart never overrides what was set by hand."""
        now = time.localtime() if now is None else now
        if self.bench:
            return  # a preset now would spoil the benchmark; rules fire on the change, so it's not missed for long
        due = []
        clock = time.strftime("%H:%M", now)
        if clock != self.clock:
            if self.clock is not None:
                due += [(r["preset"], f"at {clock}") for r in self.state["schedule"] if r.get("at") == clock]
            self.clock = clock
        if any("profile" in r for r in self.state["schedule"]) and time.monotonic() - self.power_checked >= 10:
            self.power_checked = time.monotonic()
            prof = self._read_power_profile()
            if prof and prof != self.power_profile:
                if self.power_profile is not None:
                    due += [(r["preset"], f"on {prof}") for r in self.state["schedule"] if r.get("profile") == prof]
                self.power_profile = prof
        if self.state["game"]["before"] is not None:
            return  # a game runs: game mode owns the settings until it ends
        for name, when in dict.fromkeys(due):
            try:
                errors = self.apply_preset({"name": name}, f"preset “{name}”, scheduled {when}")["errors"]
                log.info("schedule: applied preset '%s'%s", name, f" with errors: {errors}" if errors else "")
            except ApiError as e:
                log.warning("schedule: %s", e)

    def delete_preset(self, name):
        with self.lock:
            if self.state["presets"].pop(name, None) is None:
                raise ApiError(f"no preset '{name}'", 404)
            self.state["schedule"] = [r for r in self.state["schedule"] if r["preset"] != name]
            self.save()
        return {"deleted": name}

    def snapshot(self):
        with self.lock:
            chans = []
            for ch in self.channels().values():
                d = ch.describe()
                d["floor"] = self.floor(ch)
                d["calibration"] = self.state["calibration"].get(ch.id)
                d["bands"] = [{"rpm": [lo, hi], "duty": [a, b]} for lo, hi, a, b in self._band_duties(ch)]
                d["calibrating"] = self.calibrating.get(ch.id)
                d["listening"] = ch.id in self.listening
                d["setting"] = (
                    self.state["channels"].get(ch.id)
                    or self._default_for(ch)
                    or ({"mode": "auto"} if "auto" in ch.modes else None)
                )
                d["why"] = self.why(ch, d["setting"])
                d["health"] = self._health_of(ch)
                chans.append(d)
            return {
                "ok": True,
                "rev": self.rev,
                "time": time.time(),
                "dust_left": self._dust_left(),
                "benchmark": {
                    "stress_ng": bool(shutil.which("stress-ng")),
                    "cpu_limit": self._cpu_limit(),
                    "running": self.bench.progress(time.monotonic()) if self.bench else None,
                    "runs": [
                        {k: v for k, v in r.items() if k != "samples" or i == len(self.state["benchmarks"]) - 1}
                        for i, r in enumerate(self.state["benchmarks"])
                    ],
                },
                "game": {
                    **{k: self.state["game"][k] for k in ("enabled", "preset")},
                    "running": self.game_now,
                    "active": self.state["game"]["before"] is not None,
                },
                "cpu": {"temp": jsonable(self.src_values.get("cpu")), "sensor": self.cpu_label},
                "channels": chans,
                "sources": self.sources(),
                "devices": [d.describe() for d in self.lc.devices.values()],
                "lcd_frames": self.lcd_frames,
                "failed": self.lc.failed,
                "nvidia": None if not self.nv or self.nv.ok else self.nv.reason,
                "openrgb": self.orgb.describe(),
                "settings": {k: self.state[k] for k in ("color", "lcd", "openrgb", "signal")},
                "signal": {
                    "active": self.signal,
                    "targets": [
                        {"id": f"lc:{d.key}", "name": d.name}
                        for d in self.lc.devices.values()
                        if "fixed" in d.color_modes and self.state["color"].get(d.key)
                    ]
                    + (
                        [
                            {"id": f"orgb:{i}", "name": i.split("@")[0]}
                            for i in self.state["openrgb"]
                            if self.orgb.current_id(i) == i
                        ]
                        if self.orgb.connected
                        else []
                    ),
                },
                "presets": sorted(self.state["presets"]),
                "alerts": list(self.alerts.values()),
                "schedule": self.state["schedule"],
                "mqtt": self.mqtt.describe() if self.mqtt else {"enabled": False},
                "calibration_error": self.last_calibration_error,
                "power_profile": self.power_profile,
                "reconnecting": self.need_reconnect,
                "system": self.sysmon.data,
            }

    # ------------------------------------------------------------------ calibration
    CAL_SETTLE = 8  # at most this many 1 s readings per step; a step ends when the speed settles
    CAL_MAX_CPU = 85  # abort above this CPU temperature

    # ------------------------------------------------------------------ cooling benchmark (#43)
    def _no_bench(self):
        if self.bench:
            raise ApiError("a cooling benchmark is running: stop it first", 409)

    def benchmark(self, body):
        """{"minutes": 2-30, "fan_duty", "pump_duty", "air": source id or null, "cpu_limit", "half": bool} starts one;
        {"cancel": true} stops it; {"delete": at} forgets a run. Fans and pump are held at the duties
        (each at least its floor), the PC settles at idle, then a fixed CPU load runs."""
        with self.lock:
            if body.get("cancel"):
                if self.bench:
                    self._bench_end("stopped by hand")
                return {"running": False}
            if "delete" in body:
                n = len(self.state["benchmarks"])
                self.state["benchmarks"] = [r for r in self.state["benchmarks"] if r.get("at") != body["delete"]]
                if len(self.state["benchmarks"]) == n:
                    raise ApiError("no such run", 404)
                self.save()
                self.rev += 1
                return {"runs": len(self.state["benchmarks"])}
            self._no_bench()
            if self.calibrating:
                raise ApiError("a calibration or Find by ear is running", 409)
            if self.dust_until:
                raise ApiError("a dust clear is running", 409)
            if self.game_now:
                raise ApiError(f"{self.game_now} is running: the benchmark needs an idle PC", 409)
            if self.src_values.get("cpu") is None:
                raise ApiError("no CPU temperature: the benchmark needs one", 409)

            def num(key, lo, hi, default):
                try:
                    v = int(round(float(body.get(key, default))))
                except (TypeError, ValueError):
                    raise ApiError(f"{key} must be a number") from None
                if not lo <= v <= hi:
                    raise ApiError(f"{key} must be {lo}-{hi}")
                return v

            minutes = num("minutes", 2, 30, 10)
            fan, pump = num("fan_duty", 20, 100, 50), num("pump_duty", 20, 100, 80)
            limit = num("cpu_limit", 70, 105, self._cpu_limit())
            srcs = {s["id"] for s in self.sources()}
            air = body.get("air") or None
            if air is not None and air not in srcs:
                raise ApiError(f"unknown sensor '{air}'")
            coolant = next((s for s in sorted(srcs) if s.startswith("liquid:")), None)
            chans = [c for c in self.channels().values() if c.writable and "fixed" in c.modes and c.kind != "gpu"]
            if not chans:
                raise ApiError("no fans ThermalHub can set", 409)
            for ch in chans:
                duty = min(int(ch.hw_max), max(self.floor(ch), pump if ch.kind == "pump" else fan))
                try:
                    self._fixed(ch, duty)
                    self.bench_chans[ch.id] = duty
                except Exception as e:
                    log.error("%s: benchmark: %s", ch.id, e)
            params = {
                "duration": minutes * 60,
                "fan_duty": fan,
                "pump_duty": pump,
                "coolant": coolant,
                "air": air,
                "cpu_limit": limit,
                "half": bool(body.get("half")),
            }
            self.bench = bench.Bench(params, time.monotonic())
            self.rev += 1
            log.info(
                "cooling benchmark: %d min, fans %d %%, pump %d %%, CPU limit %d °C, %d channels held",
                minutes,
                fan,
                pump,
                limit,
                len(self.bench_chans),
            )
            return {"running": True}

    def _cpu_limit(self):
        """The benchmark's default stop: 5 °C under the CPU sensor's own critical temperature (100 °C on
        most Intel, so 95), or 90 °C when it has none."""
        crit = read_text(re.sub(r"_input$", "_crit", self.cpu_path)) if self.cpu_path else None
        try:
            return max(70, min(105, round(int(crit) / 1000) - 5))
        except (TypeError, ValueError):
            return 90

    def _bench_tick(self, now=None):
        now = time.monotonic() if now is None else now
        b = self.bench
        if b.phase == "load" and self.bench_proc and self.bench_proc.poll() is not None:
            return self._bench_end(f"the CPU load stopped by itself (code {self.bench_proc.returncode})")
        for cid in self.bench_chans:
            ch = self.channels().get(cid)
            if ch and ch.kind == "pump" and ch.read().get("rpm") == 0:
                return self._bench_end(f"{ch.label} stopped")
        stall = next((a for a in self.alerts.values() if a["kind"] == "stall"), None)
        if stall:
            return self._bench_end(stall["message"])
        if b.elapsed(now) > bench.SETTLE_MAX + b.p["duration"] + 120:
            return self._bench_end("it took too long")
        busy = (self.sysmon.data or {}).get("cpu_total")
        r = b.tick(now, self.src_values.get("cpu"), self.src_values.get(b.p["coolant"]) if b.p["coolant"] else None,
                   self.src_values.get(b.p["air"]) if b.p["air"] else None, busy)  # fmt: skip
        if r == "load":
            try:
                self.bench_proc, b.load_name = bench.start_load(b.p["duration"] + 30, b.p["half"])
            except OSError as e:
                return self._bench_end(f"the CPU load could not start: {e}")
            log.info("cooling benchmark: idle %s; load %s for %d s", b.idle, b.load_name, b.p["duration"])
            self.rev += 1
        elif r == "done":
            self._bench_end()
        elif r:
            self._bench_end(r[1])

    def _bench_end(self, abort=None, restore=True):
        """Stop the load, put each held channel back to its setting, keep the run (an aborted one too,
        marked, so it's never compared with)."""
        b, self.bench = self.bench, None
        bench.stop_load(self.bench_proc)
        self.bench_proc = None
        held, self.bench_chans = self.bench_chans, {}
        if restore:
            for cid in held:
                ch = self.channels().get(cid)
                if not ch:
                    continue
                cfg = self.state["channels"].get(ch.id) or self._default_for(ch) or {"mode": "auto"}
                try:
                    self._apply(ch, self.validate(ch, cfg, strict=False), "back after the cooling benchmark")
                except Exception as e:
                    log.error("%s: after the benchmark: %s", ch.id, e)
        run = b.result(time.time())
        if abort or b.phase != "done":
            run["aborted"] = abort or "it ended early"
            log.warning("cooling benchmark stopped: %s", run["aborted"])
        else:
            run["compare"] = bench.compare(run, self.state["benchmarks"])
            log.info("cooling benchmark done: loaded %s, CPU over coolant %s", run["loaded"], run["cpu_over_coolant"])
        self.state["benchmarks"] = (self.state["benchmarks"] + [run])[-bench.RUNS_KEPT :]
        self.rev += 1
        try:
            self.save()
        except Exception as e:
            log.error("could not save the benchmark: %s", e)

    def dust_clear(self, body):
        """#42: every fan and pump at 100 % for DUST_SECONDS (blowing out dust, or after cleaning),
        then each back to its setting. {"cancel": true} ends it early."""
        with self.lock:
            if body.get("cancel"):
                self._dust_end()
                return {"dust_left": 0}
            if self.calibrating:
                raise ApiError("a calibration is running", 409)
            self._no_bench()
            if not self.dust_until:
                self.dust_chans = [c for c in self.channels().values() if c.writable and "fixed" in c.modes]
                for ch in self.dust_chans:
                    try:
                        self._fixed(ch, 100)
                    except Exception as e:
                        log.error("%s: dust clear: %s", ch.id, e)
                log.info("dust clear: %d fans and pumps at 100 %% for %d s", len(self.dust_chans), DUST_SECONDS)
            self.dust_until = time.monotonic() + DUST_SECONDS
            self.rev += 1
            return {"dust_left": DUST_SECONDS}

    def _dust_left(self):
        return max(0, round(self.dust_until - time.monotonic())) if self.dust_until else 0

    def _dust_end(self):
        """Each channel back to its setting, as at start-up; one never set goes back to auto."""
        if not self.dust_until:
            return
        self.dust_until = 0.0
        for ch in self.dust_chans:
            cfg = self.state["channels"].get(ch.id) or self._default_for(ch) or {"mode": "auto"}
            # ponytail: a cooler channel with no setting and no in-cooler curve stays at 100 %
            try:
                self._apply(ch, self.validate(ch, cfg, strict=False), "back after the dust clear")
            except Exception as e:
                log.error("%s: after dust clear: %s", ch.id, e)
        self.dust_chans = []
        self.rev += 1
        log.info("dust clear over: fans back to their settings")

    def calibrate(self, body):
        """Start measuring a fan in the background: duty -> rpm from 100 % down, the duty where it
        stops, and the duty where it starts again. Pumps are never calibrated and AIO fans never go
        below their floor; case and GPU fans may, briefly, to find where they stop."""
        with self.lock:
            ch = self.channels().get(body.get("id"))
            if not ch:
                raise ApiError(f"unknown channel '{body.get('id')}'", 404)
            if ch.kind == "pump":
                raise ApiError("pumps are not calibrated: they must never stop")
            if not ch.writable or "fixed" not in ch.modes:
                raise ApiError(f"{ch.label} cannot be controlled")
            if ch.read().get("rpm") is None:
                raise ApiError(f"{ch.label} has no speed sensor")
            if self.calibrating:
                raise ApiError("a calibration is already running", 409)
            if self.dust_until:
                raise ApiError("a dust clear is running", 409)
            self._no_bench()
            cpu = self.src_values.get("cpu")
            if cpu is not None and cpu > self.CAL_MAX_CPU - 10:  # it would abort part-way
                raise ApiError(f"the CPU is at {cpu:.0f} °C; calibrate when the PC is idle", 409)
            self.calibrating[ch.id] = "starting"
            self.rev += 1
        threading.Thread(target=self._calibrate, args=(ch,), name="calibrate", daemon=True).start()
        return {"started": ch.id}

    def _calibrate(self, ch):
        lo = self.floor(ch) if ch.kind == "fan" else 0  # AIO fans keep their floor
        top = int(ch.hw_max)
        table, stop, start, error = [], None, None, None

        def step(duty, what):
            with self.lock:
                self.calibrating[ch.id] = f"{what} {duty} %"
                self._fixed(ch, duty)
                self.rev += 1  # the dashboard shows the progress
            reads = []
            for _ in range(self.CAL_SETTLE):  # until two readings in a row agree within 5 %
                self.sleep(1)
                cpu = self.src_values.get("cpu")
                if cpu is not None and cpu > self.CAL_MAX_CPU:
                    raise RuntimeError(f"stopped: CPU reached {cpu:.0f} °C")
                reads.append(ch.read().get("rpm") or 0)
                if len(reads) >= 3 and abs(reads[-1] - reads[-2]) <= 0.05 * max(reads[-1], reads[-2]):
                    break
            return sorted(reads[-3:])[1]  # median: one jittery tachometer reading doesn't count

        try:
            for duty in range(top, lo - 1, -10):
                rpm = step(duty, "measuring")
                table.append([duty, rpm])
                if rpm == 0:
                    stop = duty
                    break
            if table and table[0][1] == 0:
                raise RuntimeError("the fan does not turn at full duty")
            if stop is not None:
                for duty in range(stop, top + 1, 5):  # from standstill: where does it start again?
                    if step(duty, "restarting at") > 0:
                        start = duty
                        break
        except Exception as e:
            error = str(e)
            log.warning("%s: calibration %s", ch.id, error)
        finally:
            with self.lock:
                self.calibrating.pop(ch.id, None)
                cfg = self.state["channels"].get(ch.id) or self._default_for(ch) or {"mode": "auto"}
                try:
                    self._apply(ch, self.validate(ch, cfg, strict=False), "restored after calibration")
                except Exception as e:
                    log.error("%s: restore after calibration failed: %s", ch.id, e)
                if not error:
                    self.health.seed(ch.id, table, time.time())
                    self.band_trim.pop(ch.id, None)  # a fresh table: drift learned so far no longer applies
                    self.state["calibration"][ch.id] = {
                        "table": table,
                        "stops_at": stop,
                        "starts_at": start,
                        "at": round(time.time()),
                    }
                    self.save()
                    log.info(
                        "%s: calibrated: %s",
                        ch.id,
                        f"stops at {stop} %, starts at {start} %" if stop is not None else f"still turns at {table[-1][0]} %",
                    )
                self.last_calibration_error = {"id": ch.id, "error": error} if error else None
                self.rev += 1

    # ------------------------------------------------------------------ alerts
    def _check_stalls(self, now=None):
        """Alert when a fan that has spun reads 0 rpm for STALL_SECONDS at a duty where it should
        turn (any duty for pumps), and clear the alert when it spins again."""
        now = time.monotonic() if now is None else now
        for ch in self.channels().values():
            try:
                r = ch.read()
            except Exception:
                continue
            self.readings[ch.id] = r
            rpm, duty = r.get("rpm"), r.get("duty")
            if rpm is None or ch.id in self.calibrating:
                continue  # no tachometer, or deliberately stopped by a calibration
            if rpm > 0:
                self.spun.add(ch.id)
            if now < self.grace_until:
                continue  # just started or resumed: fans may still be spinning up
            if rpm == 0 and ch.id in self.spun and (ch.kind == "pump" or (duty or 0) >= STALL_MIN_DUTY):
                since = self.stall_since.setdefault(ch.id, now)
                if ch.id not in self.alerts and now - since >= STALL_SECONDS:
                    what = "Pump" if ch.kind == "pump" else "Fan"
                    a = {
                        "id": ch.id,
                        "kind": "stall",
                        "since": time.time(),
                        "message": f"{what} stopped: {ch.label} ({ch.group}) reads 0 rpm at {round(duty or 0)} % duty",
                    }
                    self.alerts[ch.id] = a
                    log.warning("%s", a["message"])
                    self._notify({**a, "state": "alert"})
                    self.rev += 1
            else:
                self.stall_since.pop(ch.id, None)
                a = self.alerts.pop(ch.id, None)
                if a:
                    log.info("%s: spinning again", ch.id)
                    self._notify({**a, "state": "cleared", "message": f"Spinning again: {ch.label} ({ch.group})"})
                    self.rev += 1

    # ------------------------------------------------------------------ cooling health
    def _coolant(self, ch):
        """The liquid source of the cooler a pump belongs to, or None."""
        if ch.kind != "pump" or ch.backend != "liquidctl":
            return None
        sid = f"liquid:{ch.id.split(':')[1]}"
        return sid if sid in self.src_values else None

    def _check_health(self, now=None):
        """Feed the health baselines (see health.py) and raise or clear their alerts."""
        now = time.time() if now is None else now
        chans = self.channels()
        stored = False
        for cid, r in self.readings.items():
            ch = chans.get(cid)
            if ch is None or cid in self.calibrating:
                self.health.steady.pop(cid, None)
                continue
            stored |= self.health.add(cid, r.get("duty"), r.get("rpm"), now)
            liquid = self._coolant(ch)
            if liquid:
                cpu = self.sysmon.data.get("cpu_total")
                stored |= self.health.add_idle(f"coolant:{liquid}", self.src_values.get(liquid), cpu, now)
        if not stored:
            return
        for ch in chans.values():
            for key, bad, msg in self._health_judged(ch):
                aid = f"health:{key}"
                if bad is True and aid not in self.alerts:
                    a = {"id": aid, "kind": "health", "since": now, "message": msg}
                    self.alerts[aid] = a
                    log.warning("%s", msg)
                    self._notify({**a, "state": "alert"})
                    self.rev += 1
                elif bad is False and aid in self.alerts:
                    self.alerts.pop(aid)
                    log.info("%s: back to its baseline", key)
                    self._notify(
                        {"id": aid, "kind": "health", "state": "cleared", "message": f"Back to normal: {ch.label} ({ch.group})"}
                    )
                    self.rev += 1
        if time.monotonic() - self.health_saved >= 600:  # baselines change slowly: save every 10 min
            self.health_saved = time.monotonic()
            try:
                self.save()
            except OSError as e:
                log.error("could not save state: %s", e)

    def _health_judged(self, ch):
        """[(key, bad, sentence)] for a channel (and a pump's coolant): bad is True past the alert
        threshold, False once well back from it, None in between or while learning."""
        out = []
        st = self.health.status(ch.id)
        if st and "change" in st:
            limit = health.SLOWER.get(ch.kind, health.SLOWER_DEFAULT)
            slower = -st["change"]
            what = "Pump" if ch.kind == "pump" else "Fan"
            hint = (
                "Check the pump's power cable; a pump that keeps slowing down is failing."
                if ch.kind == "pump"
                else "Clean the fan and its dust filter; if it stays slow, the fan is wearing out."
            )
            msg = (
                f"{what} {slower:.0%} slower than its baseline: {ch.label} ({ch.group}) turns "
                f"{st['recent']:.0f} rpm at {st['step']} % duty, was {st['base']:.0f} rpm. {hint}"
            )
            out.append((ch.id, True if slower >= limit else False if slower < limit * health.CLEAR else None, msg))
        liquid = self._coolant(ch)
        cst = self.health.status(f"coolant:{liquid}") if liquid else None
        if cst and "change" in cst:
            warmer = cst["change"]
            msg = (
                f"Coolant {warmer:.0f} °C warmer at idle than its baseline: {cst['recent']:.0f} °C, was "
                f"{cst['base']:.0f} °C. Clean the radiator and check the pump; a warmer room also raises it."
            )
            out.append(
                (
                    f"coolant:{liquid}",
                    True if warmer >= health.WARMER else False if warmer < health.WARMER * health.CLEAR else None,
                    msg,
                )
            )
        return out

    def _health_of(self, ch):
        """The dashboard's health line for a channel: {"status", "text"} or None (no speed sensor)."""
        st = self.health.status(ch.id)
        if st is None and ch.id not in self.spun:
            return None  # no speed sensor, or an empty header that never turned
        parts, status = [], "learning"
        if not st or "learning" in st:
            n = st["learning"] if st else 0
            parts.append(f"Learning what's normal: {n} of {health.BASE_N + health.RECENT_N} minutes at a steady speed.")
        else:
            status = "ok"
            slower = -st["change"]
            if any(a == f"health:{ch.id}" for a in self.alerts):
                status = "drift"
            parts.append(
                f"{st['recent']:.0f} rpm at {st['step']} % duty, baseline {st['base']:.0f} rpm"
                + (f" ({slower:.0%} slower)." if slower >= 0.03 else " (as when it was new)." if abs(slower) < 0.03 else ".")
            )
        liquid = self._coolant(ch)
        cst = self.health.status(f"coolant:{liquid}") if liquid else None
        if cst and "change" in cst:
            if f"health:coolant:{liquid}" in self.alerts:
                status = "drift"
            parts.append(f"Coolant at idle {cst['recent']:.0f} °C, baseline {cst['base']:.0f} °C.")
        return {"status": status, "text": " ".join(parts)}

    def reset_health(self, body):
        """{"id": channel id}: forget its baseline (and its coolant's), e.g. after replacing the fan."""
        with self.lock:
            ch = self.channels().get(body.get("id"))
            if not ch:
                raise ApiError(f"unknown channel '{body.get('id')}'", 404)
            keys = [ch.id] + ([f"coolant:{self._coolant(ch)}"] if self._coolant(ch) else [])
            for k in keys:
                self.health.reset(k)
                self.alerts.pop(f"health:{k}", None)
            self.rev += 1
            self.save()
        return {"reset": keys}

    def current_values(self):
        vals = {f"temp:{k}": v for k, v in self.src_values.items()}
        for cid, r in self.readings.items():
            vals[f"rpm:{cid}"], vals[f"duty:{cid}"] = r.get("rpm"), r.get("duty")
        return vals

    def _record(self, now=None):
        """Store a history sample every history.STEP s; MQTT publishes the same samples."""
        vals = self.current_values()
        if self.history.add(time.time() if now is None else now, vals) and self.mqtt:
            self.mqtt.publish_state(vals)

    def start_mqtt(self):
        if self.mqtt:
            self.mqtt.stop()
            self.mqtt = None
        m = self.cfg.get("mqtt") or {}
        if m.get("enabled") and m.get("host"):
            from .mqtt import MqttBridge

            self.mqtt = MqttBridge(self, m)
            self.mqtt.start()

    def get_history(self, minutes, cols=None):
        with self.lock:
            return self.history.query(minutes, cols)

    def history_csv(self, minutes):
        with self.lock:
            return self.history.csv(minutes)

    def metrics(self):
        with self.lock:
            chans = self.channels()
            labels = {cid: f"{ch.group} · {ch.label}" for cid, ch in chans.items()}
            return prometheus(self.sources(), dict(self.readings), labels, self.alerts)

    def _notify(self, alert):
        url = self.cfg.get("alert_webhook")
        if not url:
            return

        def post():
            req = urllib.request.Request(
                url, data=json.dumps({"title": "ThermalHub", **alert}).encode(), headers={"Content-Type": "application/json"}
            )
            try:
                urllib.request.urlopen(req, timeout=10).read()
            except Exception as e:
                log.warning("alert webhook failed: %s", e)

        threading.Thread(target=post, name="webhook", daemon=True).start()

    # ------------------------------------------------------------------ loop
    def loop(self):
        while not self.stop.is_set():
            sd_notify("WATCHDOG=1")  # from this loop, not a thread: a stuck pass stops the pings (#29)
            slept = _slept()
            if slept - self.slept > 5:
                log.info("resumed from suspend: %d s for sensors and coolers to come back", GRACE)
                self.grace_until = time.monotonic() + GRACE
            self.slept = slept
            retry = 5 if time.monotonic() < self.grace_until else 60
            if self.lc.failed and time.monotonic() - self.last_connect > retry:
                log.info("retrying devices that failed to connect")
                self.need_reconnect = True
            if self.need_reconnect:
                try:
                    self.connect_lc()
                except Exception as e:
                    log.error("reconnect failed: %s", e)
                    self.stop.wait(5)
                    continue
            try:
                self.sysmon.sample()
            except Exception as e:
                log.debug("system sample failed: %s", e)
            with self.lock:
                try:
                    self.lc.poll()
                except Exception as e:
                    log.error("liquidctl: %s — will reconnect", e)
                    self.need_reconnect = True
                self._refresh_sources()
                if self.dust_until and time.monotonic() >= self.dust_until:
                    self._dust_end()
                if self.bench:
                    self._bench_tick()
                for cid, until in list(self.listening.items()):
                    if time.monotonic() >= until:
                        if cid in self.channels():
                            self._end_listen(self.channels()[cid])
                        else:
                            self.listening.pop(cid, None)
                            self.calibrating.pop(cid, None)
                for ch in self.channels().values():
                    cfg = self.state["channels"].get(ch.id)
                    if self.dust_until and ch in self.dust_chans:
                        continue  # held at 100 % until the dust clear ends
                    if ch.id in self.bench_chans:
                        continue  # held at the benchmark's duty
                    if cfg and cfg.get("mode") in SOFTWARE and ch.id not in self.calibrating:
                        self._drive(ch, cfg)
                self._feed_watchdog()
                self._check_stalls()
                self._check_band_drift()
                self._check_health()
                self._record()
                self._check_game()
                self._run_schedule()
                self._run_lighting()
                for dev in self.lc.devices.values():
                    if dev.lcd and self.state["lcd"].get(dev.key, {}).get("screen") == "sensors":
                        try:
                            self._run_lcd(dev)
                        except Exception as e:
                            log.warning("%s: sensor screen: %s", dev.key, e)
                if self.orgb.ensure() and not self.orgb.paused:
                    self.orgb.restored()
                    self._apply_openrgb()
                self.orgb.refresh()
            self.stop.wait(self.cfg["poll_interval"])

    # ------------------------------------------------------------------ settings (dashboard)
    def _cpu_chips(self):
        from .util import hwmon_chips

        return sorted({name for _p, name, _k in hwmon_chips() if not name.startswith("nzxt")})

    def get_settings(self):
        from . import __version__
        from .settings import editable_view

        with self.lock:
            return {
                "values": editable_view(self.cfg),
                "defaults": editable_view(self.cfg["_base"]),
                "overridden": sorted(
                    k for k in load_overrides_keys(self.cfg["settings_file"]) if k not in ("token", "read_token")
                ),
                "meta": {
                    "version": __version__,
                    "bind": self.cfg["bind"],
                    "port": self.cfg["port"],
                    "config_file": self.cfg.get("config_file"),
                    "settings_file": self.cfg["settings_file"],
                    "cpu_chips": self._cpu_chips(),
                    "cpu_sensor_now": self.cpu_label,
                    "running_as_root": os.geteuid() == 0,
                    "tls": bool(self.cfg.get("tls_cert") and self.cfg.get("tls_key")),
                    "read_token": self.cfg.get("read_token") or None,
                },
                "setup": self.setup_checks(),
            }

    def update_settings(self, patch):
        from .settings import load_overrides, save_overrides, validate

        with self.lock:
            clean = validate(patch, self.cfg, self._cpu_chips())
            over = load_overrides(self.cfg["settings_file"])
            for k, v in clean.items():
                if k in ("openrgb", "fallback_curves", "mqtt"):
                    over[k] = {**over.get(k, {}), **v}
                    self.cfg[k] = {**self.cfg[k], **v}
                else:
                    over[k] = v
                    self.cfg[k] = v
            save_overrides(self.cfg["settings_file"], over)
            self._apply_live(set(clean))
            self.rev += 1
            return {"changed": sorted(clean)}

    def reset_settings(self, _body=None):
        from .settings import EDITABLE, load_overrides, save_overrides

        with self.lock:
            over = load_overrides(self.cfg["settings_file"])
            keep = {k: v for k, v in over.items() if k == "token"}
            save_overrides(self.cfg["settings_file"], keep)
            for k in EDITABLE:
                self.cfg[k] = copy.deepcopy(self.cfg["_base"][k])
            self._apply_live(set(EDITABLE))
            self.rev += 1
            return {"reset": True}

    def rotate_token(self, _body=None):
        import secrets

        from .settings import load_overrides, save_overrides

        with self.lock:
            tok = secrets.token_urlsafe(24)
            over = load_overrides(self.cfg["settings_file"])
            over["token"] = tok
            save_overrides(self.cfg["settings_file"], over)
            self.cfg["token"] = tok
            log.info("access token rotated from the dashboard")
            return {"token": tok}

    def set_read_token(self, body):
        """{"enabled": true} creates a new read-only token (replacing any), false removes it."""
        import secrets

        from .settings import load_overrides, save_overrides

        with self.lock:
            tok = secrets.token_urlsafe(24) if body.get("enabled") else ""
            over = load_overrides(self.cfg["settings_file"])
            over["read_token"] = tok
            save_overrides(self.cfg["settings_file"], over)
            self.cfg["read_token"] = tok
            log.info("read-only token %s from the dashboard", "created" if tok else "removed")
            return {"read_token": tok or None}

    def rescan(self, _body=None):
        with self.lock:
            if self.cfg.get("hwmon", True):
                self.hw = HwmonBackend()
            if self.cfg.get("nvidia", True) and not (self.nv and self.nv.ok):
                self.nv = NvBackend()
            self.cpu_path, self.cpu_label = find_cpu_sensor(self.cfg["cpu_sensor"])
            self.start_static()
            self.need_reconnect = True
            self.orgb.last_try = 0
            self.rev += 1
        return {"rescanned": True}

    def _apply_live(self, changed):
        if "cpu_sensor" in changed:
            self.cpu_path, self.cpu_label = find_cpu_sensor(self.cfg["cpu_sensor"])
            self._refresh_sources()
        if "hwmon" in changed:
            if not self.cfg["hwmon"] and self.hw:
                for ch in self.hw.channels():
                    self._release_channel(ch)
                self.hw = None
            elif self.cfg["hwmon"] and not self.hw:
                self.hw = HwmonBackend()
                self.start_static()
        if "nvidia" in changed:
            if not self.cfg["nvidia"] and self.nv:
                for ch in self.nv.channels():
                    self._release_channel(ch)
                self.nv = None
            elif self.cfg["nvidia"] and not self.nv:
                self.nv = NvBackend()
                self.start_static()
        if "mqtt" in changed:
            self.start_mqtt()
        if "openrgb" in changed:
            if self.orgb.connected:
                self.orgb.drop("settings changed")
            self.orgb = OrgbBackend(self.cfg["openrgb"])
            self.orgb.ensure()
            if self.orgb.connected:
                self._apply_openrgb()
        if changed & {"pump_min_duty", "fan_min_duty", "case_fan_min_duty", "gpu_fan_min_duty", "fallback_curves"}:
            # re-apply so every channel respects the new floors / default curves right away
            self._apply_saved(
                [
                    c
                    for c in self.channels().values()
                    if (self.state["channels"].get(c.id) or {}).get("mode") not in (None, "auto") or self._default_for(c)
                ]
            )

    # ------------------------------------------------------------------ setup checklist
    def setup_checks(self):
        SETUP = "sudo thermalhub-setup"
        out = []

        def add(cid, status, title, detail=None, fix=None):
            out.append({"id": cid, "status": status, "title": title, "detail": detail, "fix": fix})

        devs, failed = list(self.lc.devices.values()), self.lc.failed
        if failed:
            add(
                "coolers",
                "error",
                f"{len(failed)} cooler/controller(s) could not be opened",
                "; ".join(f"{f['name']}: {f['error']}" for f in failed),
                SETUP,
            )
        elif devs:
            add("coolers", "ok", f"{len(devs)} liquidctl device(s) connected", ", ".join(d.name for d in devs))
        else:
            add(
                "coolers",
                "warn",
                "No coolers or fan/RGB controllers found",
                "Check the internal USB cable, and close NZXT CAM or other fan tools.",
                None,
            )

        if not self.cfg.get("hwmon", True):
            add("mobo", "info", "Motherboard & AMD GPU fans are switched off", "Turn them on under Hardware.")
        else:
            hw = self.hw.channels() if self.hw else []
            case = [c for c in hw if c.kind == "case"]
            perm = [c for c in hw if not c.writable and "permission" in (c.note or "")]
            if not case:
                add(
                    "mobo",
                    "warn",
                    "No motherboard fan controls found",
                    "The board's fan-controller driver is not loaded. Setup detects and loads it.",
                    SETUP,
                )
            elif perm:
                add("mobo", "warn", f"{len(perm)} fan header(s) not writable", "Permissions are missing.", SETUP)
            else:
                ro = [c for c in case if not c.writable]
                if len(ro) == len(case):
                    add("mobo", "warn", f"{len(case)} motherboard fan header(s) found, none controllable", None)
                else:
                    add(
                        "mobo",
                        "ok",
                        f"{len(case) - len(ro)} motherboard fan header(s) controllable",
                        f"{len(ro)} header(s) have no manual mode on this board." if ro else None,
                    )
            wd = self.hw.watchdog_chips() if self.hw else []
            if wd and self.hw.watchdog_error:
                add("safety", "warn", "The fan driver's safety lease can't be renewed", self.hw.watchdog_error, SETUP)
            elif wd:
                add(
                    "safety",
                    "ok",
                    f"Kernel safety net on {', '.join(wd)}",
                    f"If ThermalHub stops responding, the fan driver hands these fans back to the BIOS within {self._lease()} s.",
                )

            # #45: why, and the fix for this machine. The unit hides the kernel log from the service; its
            # root ExecStartPre saves the lines the rules use (thermalhub --kernel-log).
            cal = {cid: c["table"] for cid, c in self.state["calibration"].items() if c.get("table")}
            saved = os.path.join(os.path.dirname(self.cfg["state_file"]), doctor.KLOG_FILE)
            out += doctor.findings(doctor.gather(klog=False, klog_file=saved), cal, list(self.alerts))

        if self.cpu_path:
            add("cpu", "ok", f"CPU temperature: {self.cpu_label}")
        else:
            add("cpu", "error", "No CPU temperature sensor", "CPU curves would run fans at 100%.", SETUP)

        if self.cfg.get("nvidia", True) and self.nv and self.nv.ok and self.nv.channels():
            if self.nv.channels()[0].writable:
                add("nvidia", "ok", f"NVIDIA fans controllable ({len(self.nv.channels())})")
            else:
                add(
                    "nvidia",
                    "info",
                    "NVIDIA fans are read-only",
                    "NVIDIA only allows fan control as root. Setup can run ThermalHub as root if you accept that.",
                    "sudo thermalhub-setup --nvidia-control",
                )

        o = self.orgb
        if not o.enabled:
            add("openrgb", "info", "OpenRGB is switched off", "Turn it on under OpenRGB.")
        elif o.lib is None:
            add("openrgb", "warn", "OpenRGB support library missing", None, SETUP)
        elif not o.connected:
            add(
                "openrgb",
                "warn",
                "OpenRGB server not running",
                o.error,
                "Setup installs OpenRGB and starts its server at login: " + SETUP,
            )
        elif o.paused:
            add(
                "openrgb",
                "warn",
                "OpenRGB crashed twice right after ThermalHub restored its lighting",
                "Automatic restore and temperature colours are paused for OpenRGB devices. A device is "
                "probably crashing OpenRGB (seen with a Genesis Xenon 200 mouse): add it under OpenRGB → "
                "Hide, which also ends the pause.",
            )
        else:
            n = len(o.describe().get("devices", []))
            add("openrgb", "ok", f"OpenRGB connected ({n} device{'s' if n != 1 else ''})")

        rivals = self._rival_processes()
        if rivals:
            add(
                "conflicts",
                "warn",
                "Other fan/RGB tools are running: " + ", ".join(rivals),
                "Two programs controlling the same fans fight each other. Stop or uninstall them.",
            )

        port, bind = self.cfg["port"], self.cfg["bind"]
        tailscale = f"sudo tailscale serve --bg {port}"
        try:
            local = bind == "localhost" or ipaddress.ip_address(bind).is_loopback
        except ValueError:
            local = False
        if local:
            add(
                "access",
                "info",
                "Dashboard on this PC only",
                f"Phones and other PCs can't open it. Allow them, over HTTPS: {SETUP} --network. "
                f"Or reach it from your devices anywhere with Tailscale: {tailscale}",
            )
        elif self.cfg.get("tls_cert") and self.cfg.get("tls_key"):
            add(
                "access",
                "info",
                f"Dashboard open to your network at port {port}, over HTTPS",
                "The certificate is self-signed, so browsers warn once per device. For a trusted "
                f"certificate and remote access, use Tailscale: {tailscale}",
            )
        else:
            add(
                "access",
                "warn",
                f"Dashboard open to your network at port {port} over plain HTTP",
                "Its token crosses the network unencrypted. Turn on HTTPS, or keep it on this PC with --local.",
                f"{SETUP} --network",
            )
        return out

    @staticmethod
    def _rival_processes():
        names = {
            "coolercontrold": "CoolerControl",
            "coolercontrol": "CoolerControl",
            "fancontrol": "fancontrol",
            "liqctld": "CoolerControl",
            "nbfc_service": "NBFC",
            "thinkfan": "thinkfan",
        }
        found = set()
        for comm in glob_proc_comms():
            if comm in names:
                found.add(names[comm])
        return sorted(found)

    # ------------------------------------------------------------------ release
    def _release_channel(self, ch):
        cfg = self.state["channels"].get(ch.id) or {}
        try:
            if ch.backend in ("hwmon", "nvidia"):
                orig = self.state["hw_original"].get(ch.id)
                if orig is not None or getattr(ch, "taken", False) or getattr(ch, "original", None) is not None:
                    ch.set_auto(original=orig)
                    self.state["hw_original"].pop(ch.id, None)
                    log.info("%s: handed back to automatic control", ch.id)
            elif cfg.get("mode") in SOFTWARE:
                fb = self._default_for(ch)
                if fb:
                    ch.set_hardware(self.validate(ch, fb, strict=False)["points"])
                    log.info("%s: handed over to hardware fallback curve", ch.id)
                else:
                    ch.set_fixed(max(self.floor(ch), int(self.cfg.get("release_duty", 70))))
                    log.info("%s: left at fixed safe duty", ch.id)
        except Exception as e:
            log.error("%s: release failed: %s", ch.id, e)

    def _lease(self):
        """Seconds the fan driver waits for a renewal: four missed poll passes, at least 30 s."""
        return min(300, max(30, round(4 * self.cfg["poll_interval"])))

    def _feed_watchdog(self, now=None):
        """Renew the fan driver's lease (see hwmon.py) and take back headers the BIOS took: after
        resume, a lapsed lease, or firmware that reclaims them (#32). The third time in
        RECLAIM_WINDOW raises an alert and leaves the header to the BIOS until a new setting."""
        if not self.hw:
            return
        now = time.monotonic() if now is None else now
        for ch in self.hw.feed(self._lease()):
            cfg = self.state["channels"].get(ch.id)
            aid = f"reclaim:{ch.id}"
            if not cfg or cfg.get("mode") not in ("fixed", *SOFTWARE) or ch.id in self.calibrating or aid in self.alerts:
                continue
            times = [t for t in self.reclaims.get(ch.id, []) if now - t < RECLAIM_WINDOW] + [now]
            if len(times) >= RECLAIM_LIMIT:
                a = {
                    "id": aid,
                    "kind": "reclaim",
                    "since": time.time(),
                    "message": f"The BIOS keeps taking {ch.label} ({ch.group}) back ({len(times)} times in "
                    f"{RECLAIM_WINDOW // 60} minutes), so it controls it now. Check the BIOS fan settings; "
                    "save a setting to try again.",
                }
                self.alerts[aid] = a
                log.warning("%s", a["message"])
                self._notify({**a, "state": "alert"})
                self.rev += 1
                continue
            log.warning("%s: the BIOS took it back; taking it back", ch.id)
            try:
                self._apply(ch, cfg, "taken back from the BIOS")
            except Exception as e:
                log.error("%s: %s", ch.id, e)
            self.reclaims[ch.id] = times  # after _apply, which starts a new setting's count

    def release(self, clean=False):
        """Leave every channel safe without this process. Used on stop and by --release."""
        with self.lock:
            if self.bench:
                self._bench_end("ThermalHub stopped", restore=False)  # the channels are handed back just below
            self.state["clean_stop"] = clean
            for ch in self.channels().values():
                self._release_channel(ch)
            if self.hw:
                self.hw.disarm()  # only now: if handing a header back failed, the lease still does it
            for dev in self.lc.devices.values():
                if dev.lcd and self.state["lcd"].get(dev.key, {}).get("screen") == "sensors":
                    try:  # numbers that stop updating would mislead: the cooler's own screen instead
                        self.lc.set_lcd(dev, "screen", "liquid")
                    except Exception as e:
                        log.warning("%s: could not restore the coolant screen: %s", dev.key, e)
            try:
                self.save()
            except Exception as e:
                log.error("could not save state: %s", e)
            self.lc.disconnect()

    def release_needs_lc(self):
        if self.state.get("clean_stop"):
            return False  # the bridge already released everything on a clean stop
        return any(cid.startswith("lc:") and cfg.get("mode") in SOFTWARE for cid, cfg in self.state["channels"].items())
