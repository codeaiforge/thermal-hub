# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""#46: one archive for a bug report, redacted before anything is written.

`sudo thermalhub --diag` (everything, with --diagnose and the journal) or Settings -> Setup ->
Diagnostics archive (GET /api/v1/diag: what the running service knows, with its own recent log).
REDACTED.txt says what was taken out, by kind and count, never the values.
"""

import collections
import contextlib
import copy
import glob
import io
import json
import logging
import os
import platform
import re
import socket
import subprocess
import tarfile
import time

from . import doctor
from .util import read_text

LOG_FILE = "thermalhub.log"  # in the state directory: the service's own log, for the dashboard's archive
LOG_BYTES = 512 * 1024  # and one older file beside it


def log_to(state_dir):
    """The service can't read its journal, so it keeps its own small log (this file and one older), which
    lasts across restarts and crashes. Returns the handler, or None if the folder can't be written."""
    from logging.handlers import RotatingFileHandler

    try:
        h = RotatingFileHandler(os.path.join(state_dir, LOG_FILE), maxBytes=LOG_BYTES, backupCount=1)
    except OSError:
        return None
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(h)
    return h


def _own_log(state_dir, n=2000):
    lines = []
    for f in (LOG_FILE + ".1", LOG_FILE):
        lines += (read_text(os.path.join(state_dir, f)) or "").splitlines()
    return "\n".join(lines[-n:]) + "\n" if lines else "(no log kept yet)\n"


SECRET_KEYS = {"token": "token", "read_token": "token", "password": "password", "username": "mqtt user",
               "alert_webhook": "webhook URL", "host": "host"}  # fmt: skip
PATTERNS = [  # (kind, regex, replacement); applied in order
    ("token link", re.compile(r"(#token=|[?&]token=)[^\s\"'&]+"), r"\1<token>"),
    ("token", re.compile(r"(Bearer\s+)[A-Za-z0-9_\-.~+/=]{8,}"), r"\1<token>"),
    ("URL login", re.compile(r"(\w+://)[^/\s:@\"']+:[^/\s@\"']+@"), r"\1<login>@"),
    ("MAC address", re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b"), "<mac>"),
    ("IP address", re.compile(r"(?<![\w.])(?!127\.0\.0\.1\b|0\.0\.0\.0\b)(?:\d{1,3}\.){3}\d{1,3}(?![\w.])"), "<ip>"),
    (
        "IP address",
        re.compile(
            r"(?<![\w:])(?=[0-9A-Fa-f:]*::|(?:[0-9A-Fa-f]{1,4}:){5})(?!::1\b)[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![\w:])"
        ),
        "<ip>",
    ),  # fmt: skip
    ("serial number", re.compile(r"(?i)\b(serial(?: number| no\.?)?|uuid)(\W{1,3})[A-Za-z0-9\-]{4,}"), r"\1\2<serial>"),
    ("user name", re.compile(r"/home/[^/\s\"']+"), "/home/<user>"),
]


class Redactor:
    """Takes out what identifies the PC, its network or its owner, and counts what it took."""

    def __init__(self, cfg, state=None):
        self.counts = collections.Counter()
        self.names = self._chosen(state or {})
        self.exact = []  # (kind, value): every place it appears
        for k, kind in (("token", "token"), ("read_token", "token"), ("alert_webhook", "webhook URL")):
            if cfg.get(k):
                self.exact.append((kind, str(cfg[k])))
        mq = cfg.get("mqtt") or {}
        for k, kind in (("password", "password"), ("username", "mqtt user"), ("host", "host")):
            if mq.get(k) and mq[k] != "********":
                self.exact.append((kind, str(mq[k])))
        names = {socket.gethostname(), socket.gethostname().split(".")[0], socket.getfqdn()}
        self.hosts = sorted((h for h in names if len(h) >= 3 and h != "localhost"), key=len, reverse=True)
        self.users = sorted(self._people(), key=len, reverse=True)

    @staticmethod
    def _chosen(state):
        """Names typed in the dashboard (presets, virtual sensors): each gets a stand-in, "<name N>", the
        same everywhere, so the archive still shows which preset a schedule or game uses."""
        names = set(state.get("presets") or {}) | {v.get("name") for v in state.get("virtual") or [] if isinstance(v, dict)}
        names = sorted((n for n in names if isinstance(n, str) and n.strip()), key=lambda n: (-len(n), n))
        return {n: f"<name {i}>" for i, n in enumerate(names, 1)}

    @staticmethod
    def _people():
        """Login names of the PC's people (UID 1000 and up): they turn up in paths like /media/<user>."""
        import pwd

        names = {os.environ.get("SUDO_USER", "")}
        try:
            names |= {p.pw_name for p in pwd.getpwall() if 1000 <= p.pw_uid < 65534}
        except OSError:
            pass
        return {n for n in names if len(n) >= 3 and n != "thermalhub"}

    def _sub(self, kind, rx, rep, s):
        s, n = rx.subn(rep, s)
        self.counts[kind] += n
        return s

    def text(self, s):
        for kind, rx, rep in PATTERNS[:3]:  # links and logins first: an exact value inside one would hide it
            s = self._sub(kind, rx, rep, s)
        for kind, v in self.exact:  # whole words only, so a short user name can't mangle other text
            if kind in ("mqtt user", "host") and len(v) < 3:
                continue
            s = self._sub(kind, re.compile(rf"(?<![A-Za-z0-9]){re.escape(v)}(?![A-Za-z0-9])"), f"<{kind}>", s)
        for h in self.hosts:
            s = self._sub("hostname", re.compile(rf"(?<![A-Za-z0-9]){re.escape(h)}(?![A-Za-z0-9])"), "<hostname>", s)
        for name, alias in self.names.items():
            s = self._sub("name you chose", re.compile(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])"), alias, s)
        for u in self.users:
            s = self._sub("user name", re.compile(rf"(?<![A-Za-z0-9]){re.escape(u)}(?![A-Za-z0-9])"), "<user>", s)
        for kind, rx, rep in PATTERNS[3:]:
            s = self._sub(kind, rx, rep, s)
        return s

    def obj(self, o):
        """A JSON value with secret keys' values replaced, then the text rules on what's left."""
        o = copy.deepcopy(o)

        def walk(x):
            if isinstance(x, dict):
                for k in [k for k in x if k in self.names]:  # a name as a key (presets): the same stand-in
                    x[self.names[k]] = x.pop(k)
                    self.counts["name you chose"] += 1
                for k, v in x.items():
                    if k in SECRET_KEYS and isinstance(v, str) and v and v != "********":
                        x[k] = f"<{SECRET_KEYS[k]}>"
                        self.counts[SECRET_KEYS[k]] += 1
                    else:
                        walk(v)
            elif isinstance(x, list):
                for v in x:
                    walk(v)

        walk(o)
        return self.text(json.dumps(o, indent=2, default=str))

    def summary(self):
        lines = [f"{n} × {kind}" for kind, n in sorted(self.counts.items()) if n]
        return "Replaced before writing this archive (values not kept):\n" + ("\n".join(lines) or "nothing")


def _hwmon():
    out = []
    for d in sorted(glob.glob(os.path.join(os.environ.get("THERMALHUB_HWMON", "/sys/class/hwmon"), "hwmon*"))):
        out.append(f"{os.path.basename(d)}: {read_text(os.path.join(d, 'name'))}")
        for f in sorted(os.listdir(d)):
            if re.fullmatch(r"(temp|fan|pwm|in)\d+(_\w+)?|pwm\d+", f) and os.path.isfile(os.path.join(d, f)):
                out.append(f"  {f} = {read_text(os.path.join(d, f))}")
    return "\n".join(out) + "\n"


def _json_file(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _run(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        return r.stdout if r.returncode == 0 else f"({' '.join(cmd)}: {r.stderr.strip() or r.returncode})\n"
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"({' '.join(cmd)}: {e})\n"


def build(cfg, find_devices=None, ctl=None):
    """The archive's bytes. From the CLI (find_devices, as root): --report with --diagnose, the doctor
    with the kernel log, the journal. From the service (ctl): its state, Setup items and recent log."""
    from .diagnose import report

    state = _json_file(cfg["state_file"])
    red = Redactor(cfg, state if isinstance(state, dict) else None)
    files = {}
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            report(find_devices, cfg, with_diagnose=ctl is None)
        except Exception as e:
            print(f"(report failed: {e})")
    files["report.md"] = red.text(buf.getvalue())
    saved = os.path.join(os.path.dirname(cfg["state_file"]), doctor.KLOG_FILE)
    facts = doctor.gather(klog=ctl is None, klog_file=saved)
    facts["klog"] = doctor.kernel_lines(facts["klog"] or "")  # only the lines the rules use, never the whole log
    cal = {}
    if isinstance(state, dict):
        cal = {cid: c["table"] for cid, c in state.get("calibration", {}).items() if c.get("table")}
    found = doctor.findings({**facts, "klog": "\n".join(facts["klog"])}, cal, list(ctl.alerts) if ctl else ())
    files["doctor.json"] = red.obj({"findings": found, "facts": facts})
    base = {k: v for k, v in cfg.items() if not k.startswith("_")}
    files["config.json"] = red.obj(base)
    files["settings.json"] = red.obj(_json_file(cfg.get("settings_file", "")) or {})
    files["state.json"] = red.obj(state or {})
    files["hwmon.txt"] = red.text(_hwmon())
    files["system.txt"] = red.text(
        f"{platform.platform()}\n{read_text('/proc/version') or ''}\n\nloaded modules:\n"
        + "".join(f"  {m}\n" for m in sorted(os.listdir("/sys/module")) if os.path.isdir(f"/sys/module/{m}/holders"))
    )
    if ctl is not None:
        files["state-live.json"] = red.obj(ctl.snapshot())
        files["setup.json"] = red.obj(ctl.get_settings().get("setup", []))
        files["log.txt"] = red.text(_own_log(os.path.dirname(cfg["state_file"])))
    else:
        files["log.txt"] = red.text(_run(["journalctl", "-u", "thermalhub", "-b", "--no-pager", "-n", "2000", "-o", "short-iso"]))
    files["REDACTED.txt"] = red.summary() + "\n"
    files["README.txt"] = (
        f"ThermalHub diagnostics, {time.strftime('%Y-%m-%d %H:%M %Z')}, "
        f"{'from the dashboard' if ctl is not None else 'from thermalhub --diag'}.\n"
        "Tokens, links, passwords, webhook URLs, the hostname, IP and MAC addresses, serial numbers, user\n"
        "names and the names you gave presets and virtual sensors (as <name N>) were replaced before\n"
        "writing; see REDACTED.txt. Look through it before posting all the same.\n"
    )
    out = io.BytesIO()
    now = time.time()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"thermalhub-diag/{name}")
            info.size, info.mtime, info.mode = len(data), now, 0o644
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def filename():
    return time.strftime("thermalhub-diag-%Y%m%d-%H%M%S.tar.gz")


def write(cfg, find_devices, path=None):
    """--diag: write the archive, owned by whoever ran sudo, and say where."""
    path = path or filename()
    data = build(cfg, find_devices)
    with open(path, "wb") as f:
        f.write(data)
    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if os.geteuid() == 0 and uid and gid:
        with contextlib.suppress(OSError):
            os.chown(path, int(uid), int(gid))
    print(f"wrote {path} ({len(data) // 1024 + 1} KB). Look through it, then attach it to the issue.")
