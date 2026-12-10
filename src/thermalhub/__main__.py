# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""
ThermalHub — fan, pump and RGB control for Linux, with a web dashboard.

Run:  thermalhub [--config PATH] [--diagnose | --report | --release] [-v]

Backends
  liquidctl   AIO coolers and fan/RGB controllers (NZXT Kraken, Corsair, Aquacomputer, …)
  hwmon       motherboard fan headers and AMD GPU fans (Linux PWM interface)
  nvidia      NVIDIA GPU fans and temperature (NVML; control needs root)
  openrgb     motherboard/RAM/GPU/peripheral lighting via OpenRGB's SDK server

Safety model
  * Duty floors per channel kind (pump, AIO fan, case fan, GPU fan) that no client can go below.
  * Device-stored ("hardware") curves keep running if the bridge dies.
  * Bridge-run curves go to 100 % when their sensor disappears.
  * On stop — and after a crash, via `--release` in ExecStopPost — motherboard and GPU fans are
    handed back to the BIOS/driver, and AIO channels on bridge curves get a hardware fallback.
  * Every API call except /api/health needs `Authorization: Bearer <token>`.
"""

import argparse
import copy
import json
import logging
import os
import signal
import sys
import threading
from http.server import ThreadingHTTPServer

from thermalhub import __version__

HERE = os.path.dirname(os.path.abspath(__file__))
log = logging.getLogger("thermalhub")

# The config file's layout (#47). A config without config_version is 1. Bump it with a step in
# load_config when a key changes meaning, so older files keep working.
CONFIG_VERSION = 1
CONFIG_STEPS = {}  # version N -> N + 1: a function of the file's dict, run on every load; the file stays as written

DEFAULT_CONFIG = {
    "bind": "0.0.0.0",
    "port": 8420,
    "token": "",
    "read_token": "",
    "tls_cert": "",
    "tls_key": "",
    "state_file": "/var/lib/thermalhub/state.json",
    "web_dir": os.path.join(HERE, "web"),
    "poll_interval": 2.0,
    "pump_min_duty": 60,
    "fan_min_duty": 20,
    "case_fan_min_duty": 20,
    "gpu_fan_min_duty": 25,
    "release_duty": 70,
    "keep_apart_rpm": 0,
    "alert_webhook": "",
    "cpu_sensor": "auto",
    "hwmon": True,
    "nvidia": True,
    "openrgb": {"enabled": True, "host": "127.0.0.1", "port": 6742, "exclude": ["NZXT"]},
    "mqtt": {
        "enabled": False,
        "host": "",
        "port": 1883,
        "username": "",
        "password": "",
        "tls": False,
        "discovery_prefix": "homeassistant",
    },
    "fallback_curves": {
        "pump": [[20, 60], [30, 70], [40, 85], [50, 100]],
        "fan": [[20, 25], [30, 40], [35, 60], [40, 80], [45, 100]],
    },
}


def load_config(path):
    """defaults < config.json < settings.json (dashboard overrides). Keeps the pre-override
    config in cfg["_base"] so the dashboard can reset to it."""
    from thermalhub.settings import apply_overrides, load_overrides

    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if path and os.path.exists(path):
        with open(path) as f:
            user = json.load(f)
        if not isinstance(user, dict):
            raise ValueError("must be a JSON object: { ... }")
        v = user.pop("config_version", 1)
        if type(v) is not int or v < 1:
            raise ValueError("'config_version' must be a whole number, 1 or more")
        if v > CONFIG_VERSION:
            raise ValueError(
                f"it is for a newer ThermalHub (config_version {v}; this one, {__version__}, reads up to "
                f"{CONFIG_VERSION}): upgrade ThermalHub, or restore the config from before"
            )
        for n in range(v, CONFIG_VERSION):
            user = CONFIG_STEPS[n](user)
        for k in ("fallback_curves", "openrgb", "mqtt"):
            if isinstance(user.get(k), dict):
                cfg[k].update(user.pop(k))
        cfg.update(user)
    cfg["pump_min_duty"] = max(20, int(cfg["pump_min_duty"]))  # pump hardware floor
    cfg.setdefault("settings_file", os.path.join(os.path.dirname(cfg["state_file"]), "settings.json"))
    cfg["config_file"] = path
    base = copy.deepcopy(cfg)
    apply_overrides(cfg, load_overrides(cfg["settings_file"]))
    cfg["_base"] = base
    return cfg


EX_CONFIG = 78  # the unit's RestartPreventExitStatus: no restart loop on a broken config


def check_config(cfg):
    """Raise ValueError naming what is wrong; the service would fail on it later anyway."""
    if not isinstance(cfg.get("token"), str) or len(cfg["token"]) < 16:
        raise ValueError("'token' must be at least 16 characters")
    if not isinstance(cfg.get("bind"), str):
        raise ValueError("'bind' must be an address such as \"0.0.0.0\"")
    if not isinstance(cfg.get("port"), int) or not 1 <= cfg["port"] <= 65535:
        raise ValueError("'port' must be a number from 1 to 65535")
    if bool(cfg.get("tls_cert")) != bool(cfg.get("tls_key")):
        raise ValueError("'tls_cert' and 'tls_key' must be set together")
    for k in ("tls_cert", "tls_key"):
        if cfg.get(k) and not os.access(cfg[k], os.R_OK):
            raise ValueError(f"'{k}' {cfg[k]} cannot be read")


def save_kernel_lines(cfg):
    """Run as root before the service starts (the unit's ExecStartPre=-+): keep the few kernel log
    lines the doctor's rules use where the service, which can't read the log, finds them (#45)."""
    import pwd
    import subprocess

    from thermalhub.doctor import KLOG_FILE, kernel_lines

    path = os.path.join(os.path.dirname(cfg["state_file"]), KLOG_FILE)
    try:
        klog = subprocess.run(["dmesg"], capture_output=True, text=True, timeout=5, check=True).stdout
        with open(path + ".tmp", "w") as f:
            f.write("".join(ln + "\n" for ln in kernel_lines(klog)))
        if os.geteuid() == 0:  # the service user must be able to read what root wrote
            try:
                u = pwd.getpwnam("thermalhub")
                os.chown(path + ".tmp", u.pw_uid, u.pw_gid)
            except KeyError:
                pass  # running from source, without the service user
        os.replace(path + ".tmp", path)
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("could not save the kernel log lines for the doctor: %s", e)


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        """A client that drops or speaks plain HTTP to the HTTPS port (an old http:// bookmark) is
        one line, not a traceback; anything else keeps the traceback."""
        import ssl

        e = sys.exc_info()[1]
        if isinstance(e, (ssl.SSLError, ConnectionError, TimeoutError)):
            log.info("%s: %s", client_address[0], e)
        else:
            super().handle_error(request, client_address)


def find_devices():
    from liquidctl import find_liquidctl_devices

    return find_liquidctl_devices()


def main():
    ap = argparse.ArgumentParser(prog="thermalhub", description="ThermalHub " + __version__)
    ap.add_argument("--config", default="/etc/thermalhub/config.json")
    ap.add_argument("--version", action="version", version="%(prog)s " + __version__)
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--diagnose", action="store_true", help="check device access and exit")
    ap.add_argument("--report", action="store_true", help="print a hardware report to paste into an issue and exit")
    ap.add_argument("--release", action="store_true", help="hand every channel back to safe control and exit")
    ap.add_argument("--check-config", action="store_true", help="check the config file and exit (78 if it is broken)")
    ap.add_argument(
        "--probe-chip",
        action="store_true",
        help="with --diagnose, as root: read the fan chip's ID from its I/O ports, as sensors-detect does",
    )
    ap.add_argument(
        "--diag",
        nargs="?",
        const="",
        metavar="FILE",
        help="write a redacted diagnostics archive for a bug report and exit (run with sudo)",
    )
    ap.add_argument("--kernel-log", action="store_true", help=argparse.SUPPRESS)  # the unit's root ExecStartPre (#45)
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        cfg = load_config(args.config)
        if not args.release:
            check_config(cfg)
    except Exception as e:
        if not args.release:
            log.error("%s: %s", args.config, e)
            sys.exit(EX_CONFIG)
        log.error("%s: %s; releasing with the defaults", args.config, e)  # fans must still go back
        cfg = load_config(None)
    if args.check_config:
        print(f"{args.config}: OK")
        return
    if args.kernel_log:
        return save_kernel_lines(cfg)
    if args.diag is not None:
        logging.getLogger().setLevel(logging.WARNING)
        from thermalhub.diag import write

        return write(cfg, find_devices, args.diag or None)

    if args.diagnose or args.report:
        logging.getLogger().setLevel(logging.WARNING)
        from thermalhub.diagnose import diagnose, report

        if args.report:
            return report(find_devices, cfg)
        return diagnose(find_devices, cfg, probe=args.probe_chip)

    from thermalhub.controller import Controller

    if args.release:
        ctl = Controller(cfg, find_devices, with_lc=False)
        if ctl.release_needs_lc():
            try:
                ctl.lc.connect(find_devices)  # not connect_lc(): re-applying saved settings first can outlast TimeoutStopSec
            except Exception as e:
                log.error("release: liquidctl connect failed: %s", e)
        ctl.release(clean=ctl.state.get("clean_stop", False))
        return

    from thermalhub.diag import log_to
    from thermalhub.server import make_handler

    log_to(os.path.dirname(cfg["state_file"]))  # its own log, for the dashboard's diagnostics archive (#46)
    ctl = Controller(cfg, find_devices)
    ctl.start_static()
    ctl.start_mqtt()
    worker = threading.Thread(target=ctl.loop, name="poll", daemon=True)
    worker.start()

    httpd = Server((cfg["bind"], int(cfg["port"])), make_handler(ctl, cfg))
    scheme = "http"
    if cfg.get("tls_cert") and cfg.get("tls_key"):
        from thermalhub.server import wrap_tls

        wrap_tls(httpd, cfg["tls_cert"], cfg["tls_key"])
        scheme = "https"
    httpd.daemon_threads = True

    def on_signal(signum, _frame):
        log.info("signal %s: shutting down", signum)
        ctl.stop.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    from thermalhub.util import sd_notify

    sd_notify("READY=1")
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    log.info(
        "ThermalHub %s listening on %s://%s:%s (cpu sensor: %s)", __version__, scheme, cfg["bind"], cfg["port"], ctl.cpu_label
    )
    try:
        httpd.serve_forever()
    finally:
        worker.join(timeout=5)
        if ctl.mqtt:
            ctl.mqtt.stop()
        ctl.release(clean=True)
        log.info("bye")


if __name__ == "__main__":
    main()
