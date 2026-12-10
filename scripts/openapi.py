#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""Write docs/openapi.json: the endpoints and their text from the tables in docs/api.md, the request
and response fields from the schemas below (#47). tests/test_http.py checks real responses against
them, so a field the service returns but this file doesn't list fails a test.

Response objects list their fields without additionalProperties: clients must accept new ones
(docs/api.md, Versions and stability), while check() treats an unlisted field as undocumented.

Usage: scripts/openapi.py            write docs/openapi.json
       scripts/openapi.py --check    exit 1 if it is out of date
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ROW = re.compile(r"^\| (GET|POST|DELETE) \| `([^`]+)` \| (.*) \|$")


# ------------------------------------------------------------------ schema shorthand
def S(desc=None, **kw):
    return {"type": "string", **({"description": desc} if desc else {}), **kw}


def _range(lo, hi):
    return {**({"minimum": lo} if lo is not None else {}), **({"maximum": hi} if hi is not None else {})}


def Int(lo=None, hi=None):
    return {"type": "integer", **_range(lo, hi)}


def Num(lo=None, hi=None):
    return {"type": "number", **_range(lo, hi)}


B = {"type": "boolean"}
ANY = {}


def E(*values):
    return {"enum": list(values)}


def A(item, lo=None, hi=None):
    n = {**({"minItems": lo} if lo is not None else {}), **({"maxItems": hi} if hi is not None else {})}
    return {"type": "array", "items": item, **n}


def Obj(props, required=(), desc=None):
    out = {"type": "object", "properties": props}
    if required:
        out["required"] = list(required)
    if desc:
        out["description"] = desc
    return out


def Map(value, desc=None):
    return {"type": "object", "additionalProperties": value, **({"description": desc} if desc else {})}


def null(s):
    return {**s, "type": [s["type"], "null"]} if "type" in s else {"anyOf": [s, {"type": "null"}]}


COLOR = S(pattern="^#[0-9a-fA-F]{6}$")
POINTS = A(A(Num(), 2, 2), 2, 10)
MODES = ("auto", "fixed", "curve", "target", "hardware")
PAIR = A(Num(), 2, 2)

SETTING = Obj(
    {
        "mode": E(*MODES),
        "duty": Num(0, 100),
        "points": POINTS,
        "source": S("A source id, or max:a|b / avg:a|b"),
        "hysteresis": Num(0, 10),
        "response": Num(0, 60),
        "step_up": Num(0, 100),
        "step_down": Num(0, 100),
        "target": Num(1, 60),
        "feel": E("gentle", "normal", "firm"),
    },
    ["mode"],
)
SIGNAL = Obj(
    {
        "enabled": B,
        "color": COLOR,
        "flash": B,
        "stall": B,
        "lost": B,
        "temp": null(Obj({"source": S(), "above": Num(1, 110)}, ["source", "above"])),
        "devices": A(S("lc:<key> or orgb:<id>")),
    }
)
SETTINGS = Obj(
    {
        "pump_min_duty": Int(20, 100),
        "fan_min_duty": Int(0, 100),
        "case_fan_min_duty": Int(0, 100),
        "gpu_fan_min_duty": Int(0, 100),
        "release_duty": Int(30, 100),
        "keep_apart_rpm": Int(0, 300),
        "alert_webhook": S(maxLength=500),
        "poll_interval": Num(1, 10),
        "cpu_sensor": S('"auto" or a chip from meta.cpu_chips'),
        "hwmon": B,
        "nvidia": B,
        "openrgb": Obj({"enabled": B, "host": S(), "port": Int(1, 65535), "exclude": A(S())}),
        "fallback_curves": Obj({"pump": POINTS, "fan": POINTS}),
        "mqtt": Obj(
            {
                "enabled": B,
                "host": S(),
                "port": Int(1, 65535),
                "username": S(maxLength=200),
                "password": S("Read back as ********", maxLength=200),
                "tls": B,
                "discovery_prefix": S(maxLength=200),
            }
        ),
    }
)
SCHEDULE_RULE = Obj({"at": S("HH:MM"), "profile": E("power-saver", "balanced", "performance"), "preset": S()}, ["preset"])
VIRTUAL = Obj(
    {
        "id": S("virt:N, kept when sent back"),
        "name": S(),
        "kind": E("diff", "offset"),
        "a": S(),
        "b": S(),
        "n": Num(-30, 30),
    },
    ["name", "kind", "a"],
)
WHY = Obj(
    {
        "text": S("The sentence the dashboard shows"),
        "mode": null(E(*MODES)),
        "by": S("What last set it"),
        "since": Int(),
        "source": S(),
        "temp": null(Num()),
        "eased": null(Num()),
        "used": null(Num()),
        "curve": Int(),
        "target": Int(),
        "stepped": Int(),
        "base": Int(),
        "band": null(A(Int(), 2, 2)),
        "apart": null(Obj({"duty": Int(), "from": S(), "gap": Int()})),
        "want": Int(),
        "duty": Int(),
    }
)
CHANNEL = Obj(
    {
        "id": S(),
        "backend": E("hwmon", "liquidctl", "nvidia"),
        "group_id": S(),
        "group": S(),
        "label": S(),
        "kind": E("pump", "fan", "case", "gpu"),
        "rpm": null(Int()),
        "duty": null(Num()),
        "modes": A(E(*MODES)),
        "writable": B,
        "note": null(S()),
        "hw_max": Int(0, 100),
        "floor": Int(0, 100),
        "calibration": null(Obj({"table": A(A(Int(), 2, 2)), "stops_at": null(Int()), "starts_at": null(Int()), "at": Int()})),
        "bands": A(Obj({"rpm": A(Int(), 2, 2), "duty": A(Int(), 2, 2)})),
        "calibrating": null(S()),
        "listening": B,
        "setting": null(SETTING),
        "why": WHY,
        "health": null(Obj({"status": E("learning", "ok", "drift"), "text": S()})),
    }
)
SOURCE = Obj(
    {
        "id": S(),
        "label": S(),
        "kind": E("cpu", "liquid", "gpu", "other", "virtual"),
        "value": null(Num()),
        "how": E("diff", "offset"),
        "name": S(),
        "a": S(),
        "b": S(),
        "n": Num(),
    }
)
DEVICE = Obj(
    {
        "key": S(),
        "name": S(),
        "error": null(S()),
        "status": Map(A(ANY), "liquidctl status: name -> [value, unit]"),
        "info": A(A(ANY)),
        "color": Obj({"channels": A(S()), "modes": Map(A(Int(), 2, 2), "mode -> [fewest, most] colours")}),
        "lcd": B,
    }
)
ORGB_MODE = Obj({"name": S(), "per_led": B, "mode_colors": B, "colors_min": Int(), "colors_max": Int(), "has_speed": B})
OPENRGB = Obj(
    {
        "enabled": B,
        "connected": B,
        "error": null(S()),
        "devices": A(Obj({"id": S(), "name": S(), "type": S(), "active": null(S()), "zones": A(S()), "modes": A(ORGB_MODE)})),
        "live": A(
            Obj(
                {
                    "name": S(),
                    "hidden": B,
                    "mode": null(S()),
                    "note": null(S()),
                    "zones": A(Obj({"name": S(), "colors": A(S())})),
                }
            )
        ),
    }
)
SYSTEM = Obj(
    {
        "hostname": S(),
        "kernel": S(),
        "model": S(),
        "threads": Int(),
        "os": S(),
        "cpu_total": Num(),
        "cpu_cores": A(Num()),
        "mem": Obj({k: Int() for k in ("total", "available", "cached", "swap_total", "swap_free")}),
        "net": Obj({"rx": Num(), "tx": Num()}, desc="bytes a second"),
        "disk": Obj({"total": Int(), "free": Int()}),
        "load": A(Num()),
        "uptime": Int(),
        "gpu_busy": Int(0, 100),
        "freq": Obj({"avg": Int(), "max": Int()}, desc="MHz"),
        "temps": A(Obj({"id": S(), "chip": S(), "label": S(), "value": null(Num())})),
        "fans": A(Obj({"chip": S(), "label": S(), "rpm": Int()})),
    }
)
TRIO = Obj({"cpu": null(Num()), "coolant": null(Num()), "air": null(Num())})
SAMPLES = A(A(null(Num())))
CMP = Obj({"at": Int(), **{k: null(Num()) for k in ("cpu", "coolant", "cpu_over_coolant", "coolant_over_air", "cpu_over_air")}})
RUN = Obj(
    {
        "at": Int(),
        "load": null(E("stress-ng matrixprod", "built-in", "stress-ng matrixprod, half the cores", "built-in, half the cores")),
        "duration": Int(),
        "fan_duty": Int(),
        "pump_duty": Int(),
        "coolant_source": null(S()),
        "air_source": null(S()),
        "idle": TRIO,
        "loaded": TRIO,
        **{k: null(Num()) for k in ("cpu_over_coolant", "coolant_over_air", "cpu_over_air", "coolant_rise", "cpu_rise")},
        "coolant_63_s": null(Int()),
        "note": null(S()),
        "aborted": S(),
        "compare": null(Obj({"first": CMP, "previous": CMP})),
        "samples": SAMPLES,
    }
)
STATE = Obj(
    {
        "ok": B,
        "access": E("full", "read"),
        "rev": Int(),
        "time": Num(),
        "dust_left": Int(),
        "benchmark": Obj(
            {
                "stress_ng": B,
                "cpu_limit": Int(),
                "running": null(
                    Obj({"phase": E("settle", "load"), "elapsed": Int(), "left": null(Int()), "text": S(), "samples": SAMPLES})
                ),
                "runs": A(RUN),
            }
        ),
        "game": Obj({"enabled": B, "preset": null(S()), "running": null(S()), "active": B}),
        "cpu": Obj({"temp": null(Num()), "sensor": null(S())}),
        "channels": A(CHANNEL),
        "sources": A(SOURCE),
        "devices": A(DEVICE),
        "lcd_frames": Map(Int(), "frames sent, per device key"),
        "failed": A(Obj({"name": S(), "error": S()})),
        "nvidia": null(S("Why NVIDIA fans can't be controlled")),
        "openrgb": OPENRGB,
        "settings": Obj(
            {
                "color": Map(Map(ANY), "device -> channel -> the /api/color body"),
                "lcd": Map(ANY, "device -> its screen settings"),
                "openrgb": Map(ANY, "device id -> the /api/openrgb body"),
                "signal": SIGNAL,
            }
        ),
        "signal": Obj({"active": null(S()), "targets": A(Obj({"id": S(), "name": S()}))}),
        "presets": A(S()),
        "alerts": A(
            Obj(
                {
                    "id": S(),
                    "kind": E("stall", "health", "write", "reclaim", "lost"),
                    "message": S(),
                    "since": Num(),
                }
            )
        ),
        "schedule": A(SCHEDULE_RULE),
        "mqtt": Obj({"enabled": B, "connected": B, "error": null(S()), "node": S()}),
        "calibration_error": null(S()),
        "power_profile": null(S()),
        "reconnecting": B,
        "system": SYSTEM,
    }
)
REQUESTS = {
    "/api/v1/settings": SETTINGS,
    "/api/v1/channel": {**SETTING, "properties": {"id": S(), **SETTING["properties"]}, "required": ["id", "mode"]},
    "/api/v1/color": Obj(
        {
            "device": S(),
            "channel": S('"sync", "led1", …'),
            "mode": S(),
            "colors": A(COLOR),
            "speed": E("slowest", "slower", "normal", "faster", "fastest"),
            "direction": E("forward", "backward"),
            "source": S(),
            "range": PAIR,
        },
        ["device", "channel", "mode"],
    ),
    "/api/v1/lcd": Obj(
        {"device": S(), "action": E("brightness", "orientation", "screen", "image", "sensors", "tilt"), "value": ANY},
        ["device", "action"],
    ),
    "/api/v1/openrgb": Obj(
        {
            "device": S(),
            "mode": S(),
            "colors": A(COLOR),
            "speed": Int(0, 100),
            "zones": Map(COLOR),
            "source": S(),
            "range": PAIR,
        },
        ["device", "mode"],
    ),
    "/api/v1/lighting/sync": Obj(
        {"mode": E("static", "off", "temperature"), "colors": A(COLOR), "source": S(), "range": PAIR}, ["mode"]
    ),
    "/api/v1/signal": {**SIGNAL, "properties": {**SIGNAL["properties"], "test": B}},
    "/api/v1/presets": Obj({"name": S()}, ["name"]),
    "/api/v1/presets/apply": Obj({"name": S()}, ["name"]),
    "/api/v1/health/reset": Obj({"id": S()}, ["id"]),
    "/api/v1/virtual": Obj({"sensors": A(VIRTUAL, 0, 8)}, ["sensors"]),
    "/api/v1/dustclear": Obj({"cancel": B}),
    "/api/v1/benchmark": Obj(
        {
            "minutes": Int(2, 30),
            "fan_duty": Int(20, 100),
            "pump_duty": Int(20, 100),
            "air": null(S()),
            "cpu_limit": Int(70, 105),
            "half": B,
            "cancel": B,
            "delete": Int(),
        }
    ),
    "/api/v1/calibrate": Obj({"id": S()}, ["id"]),
    "/api/v1/bands": Obj({"id": S(), "bands": A(A(Int(), 2, 2), 0, 4)}, ["id", "bands"]),
    "/api/v1/listen": Obj({"id": S(), "duty": Int(0, 100), "stop": B}, ["id"]),
    "/api/v1/game": Obj({"enabled": B, "preset": null(S())}),
    "/api/v1/game/hook": Obj({"running": B}, ["running"]),
    "/api/v1/schedule": Obj({"rules": A(SCHEDULE_RULE, 0, 20)}, ["rules"]),
    "/api/v1/token/read": Obj({"enabled": B}, ["enabled"]),
}
SETTINGS_META = Obj(
    {
        "version": S(),
        "bind": S(),
        "port": Int(),
        "config_file": null(S()),
        "settings_file": S(),
        "cpu_chips": A(S()),
        "cpu_sensor_now": null(S()),
        "running_as_root": B,
        "tls": B,
        "read_token": null(S()),
    }
)
SETUP_ITEM = Obj({"id": S(), "status": E("ok", "info", "warn", "error"), "title": S(), "detail": null(S()), "fix": null(S())})
RESPONSES = {
    ("get", "/api/v1/health"): Obj({"ok": B, "api": Int(1)}),
    ("get", "/api/v1/state"): STATE,
    ("get", "/api/v1/settings"): Obj(
        {"values": SETTINGS, "defaults": SETTINGS, "overridden": A(S()), "meta": SETTINGS_META, "setup": A(SETUP_ITEM)}
    ),
    ("get", "/api/v1/history"): Obj({"columns": A(S()), "rows": A(A(null(Num())))}),
}
ENVELOPE = Obj({"ok": B, "result": ANY}, ["ok"])
ERROR = {"description": "Error", "content": {"application/json": {"schema": Obj({"error": S()}, ["error"])}}}
OTHER = {".csv": "text/csv", "/preview": "image/png", "/metrics": "text/plain", "/diag": "application/gzip"}


# ------------------------------------------------------------------ build and check
def build(md, version):
    paths = {}
    for line in md.splitlines():
        m = ROW.match(line)
        if not m:
            continue
        method, path, text = m.groups()
        method = method.lower()
        path, _, query = path.partition("?")
        params = [{"name": n, "in": "query", "schema": S()} for n in re.findall(r"(\w+)=", query)]
        params += [{"name": n, "in": "path", "required": True, "schema": S()} for n in re.findall(r"<(\w+)>", path)]
        path = re.sub(r"<(\w+)>", r"{\1}", path)
        if path.startswith("/api/"):
            path = "/api/v1/" + path[5:]
        ctype = next((t for end, t in OTHER.items() if path.endswith(end)), None)
        ok = {"description": "OK"}
        if ctype:
            ok["content"] = {ctype: {"schema": S(format="binary") if ctype in ("image/png", "application/gzip") else S()}}
        elif (method, path) in RESPONSES or method != "get":
            ok["content"] = {"application/json": {"schema": RESPONSES.get((method, path), ENVELOPE)}}
        op = {"description": text.replace("\\|", "|"), "responses": {"200": ok, "default": ERROR}}
        if params:
            op["parameters"] = params
        if method == "post":
            op["requestBody"] = {"content": {"application/json": {"schema": REQUESTS.get(path, Obj({}))}}}
        if path == "/api/v1/health":
            op["security"] = []
        paths.setdefault(path, {})[method] = op
    return {
        "openapi": "3.1.0",
        "info": {"title": "ThermalHub API", "version": version, "description": "docs/api.md has the rules behind each field."},
        "servers": [{"url": "http://localhost:8420"}],
        "security": [{"token": []}],
        "components": {"securitySchemes": {"token": {"type": "http", "scheme": "bearer"}}},
        "paths": paths,
    }


def check(data, schema, at="$"):
    """Problems with data against a schema: wrong types and values, and fields it doesn't list."""
    if "anyOf" in schema:
        return [] if any(not check(data, s, at) for s in schema["anyOf"]) else [f"{at}: matches none of anyOf"]
    types = schema.get("type")
    types = [types] if isinstance(types, str) else types or []
    kinds = {
        "null": data is None,
        "boolean": isinstance(data, bool),
        "integer": isinstance(data, int) and not isinstance(data, bool),
        "number": isinstance(data, (int, float)) and not isinstance(data, bool),
        "string": isinstance(data, str),
        "array": isinstance(data, list),
        "object": isinstance(data, dict),
    }
    if types and not any(kinds[t] for t in types):
        return [f"{at}: {type(data).__name__} is not {'/'.join(types)}"]
    if "enum" in schema and data not in schema["enum"]:
        return [f"{at}: {data!r} not in {schema['enum']}"]
    out = []
    if isinstance(data, dict) and ("properties" in schema or "additionalProperties" in schema):
        props, extra = schema.get("properties", {}), schema.get("additionalProperties")
        for k, v in data.items():
            if k in props:
                out += check(v, props[k], f"{at}.{k}")
            elif isinstance(extra, dict):
                out += check(v, extra, f"{at}.{k}")
            else:
                out.append(f"{at}.{k}: not in the schema")
        out += [f"{at}.{k}: missing" for k in schema.get("required", []) if k not in data]
    if isinstance(data, list) and "items" in schema:
        for i, v in enumerate(data):
            out += check(v, schema["items"], f"{at}[{i}]")
    return out


def render():
    version = re.search(r"^API = (\d+)", (ROOT / "src/thermalhub/server.py").read_text(), re.M).group(1)
    return json.dumps(build((ROOT / "docs/api.md").read_text(), version), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    out = ROOT / "docs/openapi.json"
    if "--check" in sys.argv:
        sys.exit(0 if out.exists() and out.read_text() == render() else "docs/openapi.json is out of date: run make openapi")
    out.write_text(render())
