# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""#45: why the motherboard's fans can't be seen or controlled, and the fix for this machine.

gather() reads what any user can (DMI, loaded modules, hwmon, the kernel command line, modprobe.d,
Secure Boot) and the kernel log when it may (root; never inside the service, whose unit hides it).
findings() turns those facts into Setup-checklist items. Nothing here changes anything: it only
names the command or BIOS setting, and what it risks.

ponytail: rules for the failures the forums keep hitting (ACPI conflicts, it87 on Gigabyte, nct6687
on MSI, Secure Boot, blacklists, DC/PWM headers); the Super-I/O chip ID itself is not read, because
that means poking I/O ports while ACPI may be using them. Add rules as reports come in.
"""

import glob
import os
import re
import subprocess

from .hwmon import hwmon_chips
from .util import read_text

SETUP = "sudo thermalhub-setup"
LAPTOP = {
    "8",
    "9",
    "10",
    "14",
    "31",
    "32",
}  # DMI chassis types: portable, laptop, notebook, sub-notebook, convertible, detachable
SUPER_IO = ("nct6775", "nct6683", "nct6687", "it87", "f71882fg", "w83627ehf")
SECURE_BOOT = "/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-e098032b8c"
DRIVER_BUSY = re.compile(r"\b(it87|nct6775|nct6683|nct6687|f71882fg|w83627ehf)\S*:.*(ACPI|resource|busy)", re.I)
ACPICA_TAG = re.compile(r"\s*\(\d{8}/[\w-]+\)$")  # "(20230628/utaddress-204)": the ACPICA version, not for people
OPREGION = re.compile(r"SystemIO range 0x([0-9a-f]+)-.*conflicts with OpRegion", re.I)


def acpi_conflicts(klog):
    """Kernel log lines where ACPI reserves the fan controller. The OpRegion warning doesn't name the
    driver, and the SMBus one is common and harmless, so only Super-I/O addresses and regions count.
    ponytail: the usual ports (0x2e/0x4e, 0x290-0x29f, 0xa00-0xaff) and names; widen as boards show up."""
    out = []
    for ln in klog.splitlines():
        m = OPREGION.search(ln)
        port = int(m.group(1), 16) if m else -1
        sio = port in (0x2E, 0x2F, 0x4E, 0x4F) or 0x290 <= port <= 0x29F or 0xA00 <= port <= 0xAFF
        if DRIVER_BUSY.search(ln) or sio or (m and re.search(r"\\\S*(SIO|HWM)", ln)):
            out.append(ln.strip())
    return out


KLOG_FILE = "kernel-log.txt"  # in the state directory: what kernel_lines() kept at the last service start
SIGNING = re.compile(r"unavailable key is rejected|Key was rejected by service|module verification failed", re.I)
FOUND = re.compile(r"\b(it87|nct6775|nct6683|nct6687|f71882fg|w83627ehf)\S*: .*(Found|chip|EC base|unconfigured)", re.I)


def kernel_lines(klog):
    """Only the kernel log lines the rules use: what the service may keep (#45). The service can't read
    the log itself (ProtectKernelLogs), so the unit's root ExecStartPre saves these at each start."""
    keep = set(acpi_conflicts(klog))
    keep.update(ln.strip() for ln in klog.splitlines() if SIGNING.search(ln) or FOUND.search(ln))
    return [ln.strip() for ln in klog.splitlines() if ln.strip() in keep][-50:]


# Super-I/O chips by device ID (registers 0x20/0x21), from lm-sensors' sensors-detect. driver: the
# kernel module that controls it, "it87*" / "nct6687d*" for the out-of-tree drivers setup can build,
# None when no Linux driver controls it. ponytail: the fan-controller families only.
CHIP_IDS = [
    # (name, devid, mask, driver)
    ("Nuvoton NCT6683D", 0xC730, 0xFFF0, "nct6683"),
    ("Nuvoton NCT6687D", 0xD590, 0xFFF0, "nct6687d*"),
    ("Nuvoton NCT6681D/NCT6682D", 0xB270, 0xFFF0, None),
    ("Nuvoton NCT5572D/NCT6771F/NCT6772F/NCT6775F", 0xB470, 0xFFF0, "nct6775"),
    ("Nuvoton NCT6102D/NCT6104D/NCT6106D", 0xC450, 0xFFF8, "nct6775"),
    ("Nuvoton NCT6112D/NCT6114D/NCT6116D", 0xD280, 0xFFF8, "nct6775"),
    ("Nuvoton NCT5573D/NCT5577D/NCT6776F", 0xC330, 0xFFF8, "nct6775"),
    ("Nuvoton NCT5532D/NCT6779D", 0xC560, 0xFFF8, "nct6775"),
    ("Nuvoton NCT6791D", 0xC800, 0xFFF8, "nct6775"),
    ("Nuvoton NCT6792D", 0xC910, 0xFFF8, "nct6775"),
    ("Nuvoton NCT6793D", 0xD120, 0xFFF8, "nct6775"),
    ("Nuvoton NCT6795D", 0xD350, 0xFFF8, "nct6775"),
    ("Nuvoton NCT6796D", 0xD420, 0xFFF8, "nct6775"),
    ("Nuvoton NCT6798D", 0xD428, 0xFFF8, "nct6775"),
    ("Nuvoton NCT6797D", 0xD450, 0xFFF8, "nct6775"),
    ("Nuvoton NCT6799D", 0xD800, 0xFFF8, "nct6775"),
    ("Nuvoton W83667HG-B (NCT5571D)", 0xB350, 0xFFF0, "w83627ehf"),
    ("Winbond W83627UHG/NCT6627UD", 0xA230, 0xFFF0, "w83627ehf"),
    *(
        (f"Fintek {n}", i, 0xFFFF, d)
        for n, i, d in (
            ("F71808E", 0x0901, "f71882fg"),
            ("F71808A", 0x1001, "f71882fg"),
            ("F71862FG", 0x0601, "f71882fg"),
            ("F71868A", 0x1106, "f71882fg"),
            ("F71869F/E", 0x0814, "f71882fg"),
            ("F71869A", 0x1007, "f71882fg"),
            ("F71858DG", 0x0507, "f71882fg"),
            ("F71882FG/F71883FG", 0x0541, "f71882fg"),
            ("F71889FG/F81801U", 0x0723, "f71882fg"),
            ("F71889ED", 0x0909, "f71882fg"),
            ("F71889A", 0x1005, "f71882fg"),
            ("F71805F/FG", 0x0406, "f71805f"),
            ("F71806FG/F71872FG", 0x0341, "f71805f"),
        )
    ),
    # ITE: the kernel's it87 controls these (sensors-detect lists IT8792E under 0x8733)
    *(
        (f"ITE IT{i:04X}", i, 0xFFFF, "it87")
        for i in (
            0x8603,
            0x8620,
            0x8622,
            0x8623,
            0x8628,
            0x8705,
            0x8712,
            0x8716,
            0x8718,
            0x8720,
            0x8721,
            0x8726,
            0x8728,
            0x8732,
            0x8771,
            0x8772,
            0x8781,
            0x8782,
            0x8783,
            0x8786,
            0x8790,
            0x8733,
            0x8695,
        )
    ),
]


def chip_for(devid):
    """(name, driver) for a Super-I/O device ID. ITE chips the kernel's it87 doesn't know (IT8686E,
    IT8688E, IT8689E, IT8696E, …, mostly Gigabyte) are for the out-of-tree it87."""
    for name, d, mask, drv in CHIP_IDS:
        if devid & mask == d:
            return name, drv
    if 0x8600 <= devid <= 0x87FF:
        return f"ITE IT{devid:04X}E", "it87*"
    return None, None


def probe_chip(port_file="/dev/port"):
    """Read the Super-I/O chip's ID, as sensors-detect does: enter config mode at 0x2e/0x4e (Nuvoton,
    Winbond and Fintek: 87 87; ITE: 87 01 55 55/aa), read registers 0x20/0x21, leave it again.

    Root only, opt-in (--diagnose --probe-chip), and refused while a fan-chip driver is loaded: that
    driver already knows the chip, and these port writes bypass its locking. The firmware may be using
    the chip at the same moment (the reason ACPI reserves it); sensors-detect takes the same risk.
    Returns {"port", "id", "name", "driver"}, {"error": …} or None (nothing answered)."""
    if any(os.path.isdir(f"/sys/module/{m}") for m in SUPER_IO):
        return {"error": "a fan-chip driver is loaded, so it isn't probed (the driver already names the chip)"}
    try:
        f = open(port_file, "r+b", buffering=0)
    except OSError as e:
        why = "kernel lockdown (Secure Boot) blocks /dev/port" if e.errno == 1 else str(e)
        return {"error": f"can't read the chip: {why}"}
    with f:

        def outb(port, v):
            f.seek(port)
            f.write(bytes([v]))

        def inb(port):
            f.seek(port)
            return f.read(1)[0]

        def reg(addr, r):
            outb(addr, r)
            return inb(addr + 1)

        def leave(addr):  # sensors-detect's exit_superio
            outb(addr, 0xAA)  # some chips (SMSC, Winbond) want this
            outb(addr, 0x02)  # return to "Wait For Key" state (PnP ISA)
            outb(addr + 1, 0x02)

        for addr in (0x2E, 0x4E):  # as sensors-detect's scan_superio: reset, try each family, leave once
            leave(addr)
            found = None
            for enter in ((0x87, 0x87), (0x87, 0x01, 0x55, 0x55 if addr == 0x2E else 0xAA)):
                for v in enter:
                    outb(addr, v)
                devid = reg(addr, 0x20) << 8 | reg(addr, 0x21)
                if devid not in (0x0000, 0xFFFF):
                    found = devid
                    break
            leave(addr)
            if found is not None:
                name, drv = chip_for(found)
                return {"port": addr, "id": found, "name": name, "driver": drv}
    return None


def gather(klog=True, fan_driver_mark="/etc/thermalhub/fan-driver", klog_file=None, probe=False):
    """The facts findings() works from. klog: try the kernel log (it needs root on most distros);
    klog_file: else the lines kernel_lines() saved. probe: read the chip ID (root; see probe_chip)."""
    from .hwmon import HwmonBackend

    blacklists = {}
    for f in sorted(glob.glob("/etc/modprobe.d/*.conf")):
        if os.path.basename(f).startswith("thermalhub-"):
            continue  # setup's own: it replaced the in-kernel driver on purpose
        for m in re.findall(r"^\s*(?:blacklist|install)\s+(\S+)", read_text(f) or "", re.M):
            if m.replace("-", "_") in SUPER_IO:
                blacklists[m] = f
    log = None
    if klog:
        try:
            r = subprocess.run(["dmesg"], capture_output=True, text=True, timeout=5)
            log = r.stdout if r.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            pass
    if log is None and klog_file:
        log = read_text(klog_file)  # None when setup's unit hasn't saved any yet
    sb = None
    try:
        with open(SECURE_BOOT, "rb") as f:
            sb = f.read()[-1:] == b"\x01"
    except OSError:
        pass
    mark = (read_text(fan_driver_mark) or "").split()
    return {
        "vendor": read_text("/sys/class/dmi/id/board_vendor") or "",
        "board": read_text("/sys/class/dmi/id/board_name") or "",
        "chassis": read_text("/sys/class/dmi/id/chassis_type") or "",
        "chips": sorted({chip for _p, chip, _k in hwmon_chips()}),
        "fans": [{"chip": c.chip, "writable": c.writable, "note": c.note} for c in HwmonBackend().channels() if c.kind == "case"],
        "modules": sorted(m for m in os.listdir("/sys/module") if m in SUPER_IO) if os.path.isdir("/sys/module") else [],
        "cmdline": read_text("/proc/cmdline") or "",
        "blacklists": blacklists,
        "secure_boot": sb,
        "fan_driver": mark[0] if mark else None,  # what thermalhub-setup --fan-driver installed
        "klog": log,
        "root": os.geteuid() == 0,
        "chip": probe_chip() if probe else None,
    }


def findings(f, calibration=None, alerts=()):
    """Setup items {"id", "status", "title", "detail", "fix"} for the facts from gather(). calibration
    (channel id -> table) and alerts come from the running service, when there is one."""
    out = []

    def add(rule, status, title, detail, fix=None):
        out.append({"id": f"doctor:{rule}", "status": status, "title": title, "detail": detail, "fix": fix})

    fans, mods, klog = f["fans"], set(f["modules"]), f["klog"] or ""
    vendor = f["vendor"].lower()
    gigabyte, msi = "gigabyte" in vendor, "micro-star" in vendor or vendor.startswith("msi")
    lax = "acpi_enforce_resources=lax" in f["cmdline"]

    want = {"nct6687d": "nct6687", "it87": "it87"}.get(f["fan_driver"])
    if want and want not in mods:
        if f["secure_boot"] or "unavailable key is rejected" in klog or "Key was rejected" in klog:
            add(
                "signing",
                "error",
                f"The {f['fan_driver']} driver setup built is not loaded: Secure Boot refuses it",
                "Secure Boot only loads drivers signed with a key it knows. DKMS signed this one with its "
                "own key, which has to be enrolled once: the command asks for a one-time password; reboot, "
                "and a blue MOK screen asks for it (Enroll MOK → Continue → Yes).",
                "sudo mokutil --import /var/lib/dkms/mok.pub",
            )
        elif "EC base I/O port unconfigured" in klog:
            add(
                "nct6687-ec",
                "error",
                "The nct6687 driver loads before the chip is ready",
                "The kernel log says 'EC base I/O port unconfigured'. Loading i2c_i801 first fixes it "
                "on these boards (the driver's README). Reboot after the command.",
                "echo 'softdep nct6687 pre: i2c_i801' | sudo tee /etc/modprobe.d/nct6687-softdep.conf",
            )
        else:
            add(
                "fan-driver",
                "warn",
                f"The {f['fan_driver']} driver setup built is not loaded",
                "Usually it was built for another kernel (after an update). Setup builds it for this one.",
                SETUP,
            )

    chip = f.get("chip")
    if chip and chip.get("error"):
        add("chip", "info", "The fan chip wasn't probed", chip["error"])
    elif chip and chip["driver"] is None:
        add(
            "chip",
            "warn",
            f"Fan chip: {chip['name'] or 'unknown'} (ID {chip['id']:04x} at {chip['port']:#x})",
            "No Linux driver controls this chip yet, so its fans stay with the BIOS."
            if chip["name"]
            else "ThermalHub doesn't know this ID. Search it with the board's name: a driver may exist.",
        )
    elif chip:
        oot = chip["driver"].endswith("*")
        drv = chip["driver"].rstrip("*")
        add(
            "chip",
            "warn",
            f"Fan chip: {chip['name']} (ID {chip['id']:04x} at {chip['port']:#x})",
            f"It needs the out-of-tree {drv} driver, which setup can build; read the warning it shows first."
            if oot
            else f"The kernel's {drv} driver controls it, but it isn't loaded. Setup loads it and keeps it "
            "loaded at boot; if it refuses, the kernel log says why (run the check again as root).",
            f"{SETUP} --fan-driver={drv}" if oot else SETUP,
        )
    if not fans:
        if f["chassis"] in LAPTOP:
            add(
                "laptop",
                "info",
                "This is a laptop: its fans are run by the embedded controller",
                "Laptops rarely expose fan headers to Linux. ThermalHub can't control laptop fans yet; "
                "nbfc-linux, thinkpad_acpi (fan_control=1) or the vendor's own tool may.",
            )
            return out
        for m, path in sorted(f["blacklists"].items()):
            add(
                f"blacklist-{m}",
                "warn",
                f"{m} is blocked from loading by {path}",
                "That file (not from ThermalHub) keeps the fan-controller driver from loading. Remove the "
                f"line for {m} if nothing else needs it there, then run setup.",
                f"sudoedit {path}",
            )
        conflict = acpi_conflicts(klog)
        if conflict and not lax:
            it87 = "it87" in klog or gigabyte
            add(
                "acpi",
                "error",
                "The firmware (ACPI) reserves the fan controller",
                f"The kernel log says: {ACPICA_TAG.sub('', conflict[0].strip())[:200]}. "
                + (
                    "The it87 driver (the out-of-tree one, and the kernel's own since 6.2) can ignore that "
                    "for itself (ignore_resource_conflict=1), which is narrower than the system-wide acpi_enforce_resources=lax: that one can stop some "
                    "systems from booting. Either way the firmware and the driver may then use the chip "
                    "at once; the worst the driver's README has seen is an unexpected reboot."
                    if it87
                    else "acpi_enforce_resources=lax lets the driver use it anyway. The firmware and the "
                    "driver may then use the chip at once (rarely, an unexpected reboot), and on some "
                    "systems it stops the boot: then remove it from the boot menu's kernel line. Reboot "
                    "after the command."
                ),
                "echo 'options it87 ignore_resource_conflict=1' | sudo tee /etc/modprobe.d/it87-acpi.conf && " + SETUP
                if it87
                else f"{SETUP} --acpi-lax",
            )
        elif gigabyte and f["fan_driver"] != "it87":
            add(
                "it87",
                "warn",
                "No fan controls found on a Gigabyte board",
                "Most Gigabyte boards use ITE chips (IT8688E, IT8689E, IT8696E, IT87952E, …) that the "
                "kernel's it87 driver doesn't control. Setup can build the maintained out-of-tree it87 "
                "driver; read the warning it shows first.",
                f"{SETUP} --fan-driver=it87",
            )
        elif f["klog"] is None and not f["root"]:
            add(
                "need-root",
                "info",
                "Why the fan controls are missing needs the kernel log",
                "Run the check as root to read it: it then names ACPI conflicts and drivers that refused to load.",
                "sudo thermalhub --diagnose",
            )
        return out

    ro = [c for c in fans if not c["writable"]]
    if any(c["chip"] == "nct6687" for c in ro) and "nct6687" not in mods:
        add(
            "nct6687",
            "info",
            "Motherboard fans are read-only (Nuvoton NCT6687D)",
            "The kernel's nct6683 driver can only read this chip. Setup can build the out-of-tree "
            "nct6687d driver (it blocks nct6683, since only one can be loaded); read the warning it shows first.",
            f"{SETUP} --fan-driver=nct6687d",
        )
    elif gigabyte and ro and len(ro) == len(fans) and f["fan_driver"] == "it87":
        add(
            "gigabyte-chip",
            "info",
            "Fan speeds read, but can't be set (Gigabyte)",
            "Some Gigabyte boards drive the fans from a second chip that no Linux driver controls yet "
            "(the it87 driver's README). The BIOS fan curves stay in charge.",
        )
    if msi and any(a.startswith("reclaim:hw:nct6687") for a in alerts):
        add(
            "msi-smart-fan",
            "warn",
            "The BIOS keeps taking the fans back (MSI)",
            "In the BIOS fan settings (Hardware Monitor), turn Smart Fan Mode off and Fan Type Auto "
            "Detect on for each fan. Until ThermalHub starts, the fans then run at the fixed speed the "
            "BIOS shows, so set it to 100 % or a speed you're happy to boot with.",
        )
    for cid, table in (calibration or {}).items():
        rpms = [r for _d, r in table if r]
        if len(rpms) >= 3 and max(rpms) < 1.15 * min(rpms):
            add(
                f"flat:{cid}",
                "warn",
                f"{cid.split(':')[-1]}: its speed barely changes with the setting",
                f"The calibration measured {min(rpms)}–{max(rpms)} rpm from its lowest step to 100 %. The "
                "header is probably in the wrong mode for the fan: a 4-pin fan on a DC header, or a 3-pin "
                "fan on a PWM one. In the BIOS, set the header to Auto (or PWM for a 4-pin fan, DC for a "
                "3-pin one), then calibrate again.",
            )
    return out
