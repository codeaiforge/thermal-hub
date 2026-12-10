# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""Settings edited from the dashboard.

They are stored as overrides in settings.json next to the state file (the service may not write
/etc). Precedence: built-in defaults < /etc/thermalhub/config.json < settings.json.
Network settings (bind, port) are deliberately not editable here: a wrong value would lock the
dashboard out of the bridge.
"""

import json
import os
import re

from .util import ApiError

EDITABLE = (
    "pump_min_duty",
    "fan_min_duty",
    "case_fan_min_duty",
    "gpu_fan_min_duty",
    "release_duty",
    "keep_apart_rpm",
    "alert_webhook",
    "poll_interval",
    "cpu_sensor",
    "hwmon",
    "nvidia",
    "openrgb",
    "fallback_curves",
    "mqtt",
)
PASSWORD_MASK = "********"  # what the dashboard sees instead of a stored MQTT password
HOST_RE = re.compile(r"^[A-Za-z0-9.\-:]{1,253}$")


def load_overrides(path):
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        return {}


def save_overrides(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # may hold the token
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def apply_overrides(cfg, overrides):
    for k, v in overrides.items():
        if k in ("openrgb", "fallback_curves", "mqtt") and isinstance(v, dict):
            cfg[k] = {**cfg.get(k, {}), **v}
        elif k in EDITABLE or k in ("token", "read_token"):
            cfg[k] = v
    cfg["pump_min_duty"] = max(20, int(cfg["pump_min_duty"]))
    return cfg


def _int(v, name, lo, hi):
    try:
        x = int(round(float(v)))
    except (TypeError, ValueError):
        raise ApiError(f"{name} must be a number") from None
    if not lo <= x <= hi:
        raise ApiError(f"{name} must be between {lo} and {hi}")
    return x


def _curve(pts, name, floor):
    if not isinstance(pts, list) or not 2 <= len(pts) <= 10:
        raise ApiError(f"{name}: 2-10 points")
    out = []
    for p in pts:
        t = _int(p[0], f"{name} temperature", 0, 100)
        d = _int(p[1], f"{name} duty", 0, 100)
        out.append([t, max(floor, d)])
    out.sort()
    if len({t for t, _ in out}) != len(out):
        raise ApiError(f"{name}: temperatures must be unique")
    for i in range(1, len(out)):
        out[i][1] = max(out[i][1], out[i - 1][1])
    return out


def validate(patch, cfg, cpu_chips):
    """Return clean overrides for the keys present in patch."""
    if not isinstance(patch, dict):
        raise ApiError("settings must be an object")
    clean = {}
    for k, v in patch.items():
        if k not in EDITABLE:
            raise ApiError(f"'{k}' can't be changed from the dashboard")
        if k == "pump_min_duty":
            clean[k] = _int(v, "Pump minimum", 20, 100)
        elif k in ("fan_min_duty", "case_fan_min_duty", "gpu_fan_min_duty"):
            clean[k] = _int(v, "Fan minimum", 0, 100)
        elif k == "keep_apart_rpm":
            clean[k] = _int(v, "Keep fans apart", 0, 300)
        elif k == "release_duty":
            clean[k] = _int(v, "Stop duty", 30, 100)
        elif k == "alert_webhook":
            if not isinstance(v, str) or len(v) > 500 or (v and not re.match(r"^https?://\S+$", v)):
                raise ApiError("Alert webhook must be empty or an http(s) URL")
            clean[k] = v
        elif k == "poll_interval":
            try:
                x = float(v)
            except (TypeError, ValueError):
                raise ApiError("Poll interval must be a number") from None
            if not 1 <= x <= 10:
                raise ApiError("Poll interval must be 1-10 s")
            clean[k] = round(x, 1)
        elif k == "cpu_sensor":
            if v != "auto" and v not in cpu_chips:
                raise ApiError(f"unknown sensor chip '{v}'")
            clean[k] = v
        elif k in ("hwmon", "nvidia"):
            if not isinstance(v, bool):
                raise ApiError(f"{k} must be true or false")
            clean[k] = v
        elif k == "openrgb":
            if not isinstance(v, dict):
                raise ApiError("openrgb must be an object")
            o = {}
            for ok, ov in v.items():
                if ok == "enabled":
                    if not isinstance(ov, bool):
                        raise ApiError("OpenRGB enabled must be true or false")
                    o[ok] = ov
                elif ok == "host":
                    if not isinstance(ov, str) or not HOST_RE.match(ov):
                        raise ApiError("OpenRGB host must be a hostname or IP address")
                    o[ok] = ov
                elif ok == "port":
                    o[ok] = _int(ov, "OpenRGB port", 1, 65535)
                elif ok == "exclude":
                    if isinstance(ov, str):
                        ov = [x.strip() for x in ov.split(",")]
                    if not isinstance(ov, list) or not all(isinstance(x, str) for x in ov):
                        raise ApiError("OpenRGB exclude must be a list of names")
                    o[ok] = [x.strip()[:40] for x in ov if x.strip()][:20]
                else:
                    raise ApiError(f"unknown OpenRGB setting '{ok}'")
            clean[k] = o
        elif k == "mqtt":
            if not isinstance(v, dict):
                raise ApiError("mqtt must be an object")
            o = {}
            for mk, mv in v.items():
                if mk in ("enabled", "tls"):
                    if not isinstance(mv, bool):
                        raise ApiError(f"MQTT {mk} must be true or false")
                    o[mk] = mv
                elif mk == "host":
                    if not isinstance(mv, str) or (mv and not HOST_RE.match(mv)):
                        raise ApiError("MQTT host must be a hostname or IP address")
                    o[mk] = mv
                elif mk == "port":
                    o[mk] = _int(mv, "MQTT port", 1, 65535)
                elif mk in ("username", "password", "discovery_prefix"):
                    if not isinstance(mv, str) or len(mv) > 200:
                        raise ApiError(f"MQTT {mk} must be text")
                    if mk == "password" and mv == PASSWORD_MASK:
                        continue  # unchanged
                    o[mk] = mv
                else:
                    raise ApiError(f"unknown MQTT setting '{mk}'")
            clean[k] = o
        elif k == "fallback_curves":
            if not isinstance(v, dict):
                raise ApiError("fallback_curves must be an object")
            pump_floor = clean.get("pump_min_duty", cfg["pump_min_duty"])
            fan_floor = clean.get("fan_min_duty", cfg["fan_min_duty"])
            fc = {}
            for ck, cv in v.items():
                if ck not in ("pump", "fan"):
                    raise ApiError(f"unknown fallback curve '{ck}'")
                fc[ck] = _curve(cv, f"{ck} fallback curve", pump_floor if ck == "pump" else fan_floor)
            clean[k] = fc
    return clean


def editable_view(cfg):
    out = {k: cfg.get(k) for k in EDITABLE}
    if isinstance(out.get("mqtt"), dict):  # never send the password back, not even to the full token
        out["mqtt"] = {**out["mqtt"], "password": PASSWORD_MASK if out["mqtt"].get("password") else ""}
    return out
