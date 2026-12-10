# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""--diagnose: what the service user can see and do."""

import glob
import os

from .util import read_text


def diagnose(find_liquidctl_devices, cfg, probe=False):
    """Print what the service user can see and do. Run as: sudo -u thermalhub <venv python> bridge.py --diagnose"""
    import grp
    import pwd
    import time
    import traceback

    print(f"user: {pwd.getpwuid(os.getuid()).pw_name}  groups: {[grp.getgrgid(g).gr_name for g in os.getgroups()]}")
    print("\n== NZXT hidraw nodes ==")
    for d in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        ue = read_text(os.path.join(d, "device", "uevent")) or ""
        if ":00001E71:" not in ue.upper():
            continue
        node = "/dev/" + os.path.basename(d)
        drv = os.path.basename(os.path.realpath(os.path.join(d, "device", "driver")))
        st = os.stat(node)
        print(
            f"{node}  mode={oct(st.st_mode & 0o777)} group={grp.getgrgid(st.st_gid).gr_name}  "
            f"rw={os.access(node, os.R_OK | os.W_OK)}  kernel-driver={drv}"
        )
    print("\n== NZXT usb nodes ==")
    for d in glob.glob("/sys/bus/usb/devices/*"):
        if read_text(os.path.join(d, "idVendor")) != "1e71":
            continue
        node = "/dev/bus/usb/%03d/%03d" % (int(read_text(os.path.join(d, "busnum"))), int(read_text(os.path.join(d, "devnum"))))
        st = os.stat(node)
        print(
            f"{node}  product={read_text(os.path.join(d, 'idProduct'))} mode={oct(st.st_mode & 0o777)} "
            f"group={grp.getgrgid(st.st_gid).gr_name} rw={os.access(node, os.R_OK | os.W_OK)}"
        )
    print("\n== liquidctl ==")
    try:
        drivers = list(find_liquidctl_devices())
    except Exception:
        print("ENUMERATION FAILED:")
        traceback.print_exc()
        drivers = []
    for drv in drivers:
        print(f"\n-- {drv.description}")
        for attempt in (1, 2):  # a running service polling the same device can steal a reply
            try:
                drv.connect()
                lines = [f"   init   {k}: {v} {u}" for k, v, u in drv.initialize(direct_access=True) or []]
                lines += [f"   status {k}: {v} {u}" for k, v, u in drv.get_status(direct_access=True) or []]
                print("\n".join(lines))
                print(f"   speed channels: {list((getattr(drv, '_speed_channels', {}) or {}).keys())}")
                print(f"   color channels: {list((getattr(drv, '_color_channels', {}) or {}).keys())}")
                print("   OK")
                break
            except Exception:
                if attempt == 2:
                    print("   FAILED:")
                    traceback.print_exc()
                time.sleep(1)
            finally:
                try:
                    drv.disconnect()
                except Exception:
                    pass

    print("\n== hwmon PWM (motherboard / AMD GPU) ==")
    from .hwmon import HwmonBackend

    chans = HwmonBackend().channels()
    if not chans:
        print("   none found — run: sudo thermalhub-setup (detects and loads the fan controller driver)")
    for c in chans:
        r = c.read()
        print(
            f"   {c.id:40s} {c.label:14s} rpm={r['rpm']} duty={r['duty']}%  writable={c.writable}"
            + (f"  ({c.note})" if c.note else "")
        )
    print("\n== Doctor: fans that can't be seen or controlled ==")
    from . import doctor

    cal = {}
    try:
        import json

        with open(cfg["state_file"]) as f:
            cal = {cid: c["table"] for cid, c in json.load(f).get("calibration", {}).items() if c.get("table")}
    except (OSError, ValueError, KeyError, AttributeError):
        pass
    found = doctor.findings(doctor.gather(probe=probe), cal)
    if not found:
        print("   nothing to fix")
    for d in found:
        print(f"   [{d['status']}] {d['title']}\n      {d['detail']}" + (f"\n      Fix: {d['fix']}" if d["fix"] else ""))
    print("\n== NVIDIA ==")
    from .nvidia import NvBackend

    nv = NvBackend()
    print(
        f"   {nv.reason}"
        if not nv.ok
        else f"   {len(nv.gpus)} GPU(s), {len(nv.channels())} fan(s), control={'yes' if nv.channels() and nv.channels()[0].writable else 'no (needs root)'}"
    )
    print("\n== OpenRGB ==")
    from .orgb import OrgbBackend

    o = OrgbBackend(cfg.get("openrgb", {}))
    o.ensure()
    d = o.describe()
    if not d.get("enabled"):
        print("   disabled in config")
    elif not d.get("connected"):
        print(f"   {d.get('error')} — run: sudo thermalhub-setup (installs OpenRGB and starts its server at login)")
    else:
        for dev in d["devices"]:
            print(f"   {dev['name']} ({dev['type']}): {len(dev['modes'])} modes")


def report(find_liquidctl_devices, cfg, with_diagnose=True):
    """Paste-ready Markdown for a Hardware support issue: system and versions, then --diagnose.
    Holds no token, hostname or IP address. with_diagnose=False: the versions only (the running
    service can't run --diagnose: it would talk to devices it already drives)."""
    import contextlib
    import io
    import platform
    from importlib import metadata

    from . import __version__

    def ver(pkg):
        try:
            return metadata.version(pkg)
        except Exception:
            return "not installed"

    try:
        distro = platform.freedesktop_os_release().get("PRETTY_NAME", "?")
    except OSError:
        distro = "?"
    board = " ".join(filter(None, (read_text(f"/sys/class/dmi/id/board_{k}") for k in ("vendor", "name")))) or "?"
    cpu = next(
        (ln.split(":", 1)[1].strip() for ln in (read_text("/proc/cpuinfo") or "").splitlines() if ln.startswith("model name")),
        "?",
    )
    nvidia = "none"
    try:
        import pynvml

        pynvml.nvmlInit()
        d = pynvml.nvmlSystemGetDriverVersion()
        nvidia = d.decode() if isinstance(d, bytes) else d
    except Exception:
        pass
    buf = io.StringIO()
    if with_diagnose:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            diagnose(find_liquidctl_devices, cfg)
    print(f"""**ThermalHub {__version__}** on {distro}, kernel {platform.release()}

| | |
|---|---|
| Board | {board} |
| CPU | {cpu} |
| NVIDIA driver | {nvidia} |
| liquidctl | {ver("liquidctl")} |
| openrgb-python | {ver("openrgb-python")} |
| Python | {platform.python_version()} |

<details><summary>Diagnose output</summary>

```text
{buf.getvalue().rstrip()}
```
</details>""")
