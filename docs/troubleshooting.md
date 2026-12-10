# Troubleshooting

First run `sudo thermalhub-setup` or open **Settings → Setup** in the dashboard — both detect
most problems and print the fix. For the details of what the service can see:

```bash
sudo -u thermalhub thermalhub --diagnose
journalctl -u thermalhub -b
```

### The dashboard doesn't load
* `systemctl status thermalhub` — is it running? If it stopped with `status=78`, the config file
  is broken and systemd won't restart it until it's fixed: `sudo thermalhub --check-config` says
  what's wrong. Meanwhile the fans are back with the BIOS.
* From another device: is a firewall active? Setup opens the port for your local network only.
* The URL is `http://<pc-ip>:8420/` — not https, unless you use `tailscale serve`.

### "Token rejected"
Open the link from `sudo thermalhub-setup --link` (`…/#token=…`) or enter the token under **Settings → Access**.
After **New token**, other devices need the new one.

### A cooler shows "Not connected"
* Close other tools that talk to it (NZXT CAM in a VM, CoolerControl, OpenRGB with NZXT detectors on).
* Check the internal USB cable.
* `--diagnose` shows whether `/dev/hidraw*` is writable for `thermalhub`; if not, run
  `sudo thermalhub-setup` to restore the udev rules and ACLs.

### No motherboard fans, or fans that can't be controlled
Run `sudo thermalhub-setup`, then:

```bash
sudo thermalhub --diagnose
```

Its **Doctor** section (also in **Settings → Setup**, without the kernel log) names the fix for
this machine, and what it risks: the firmware (ACPI) reserving the chip, a Gigabyte board that
needs the out-of-tree it87 driver, an MSI board whose NCT6687D the kernel only reads, a driver
Secure Boot refuses (enrolling its key), a driver blocked by a file in `/etc/modprobe.d`, an MSI
BIOS that keeps taking the fans back (Smart Fan Mode), a header in the wrong DC/PWM mode for its
fan, or a laptop whose fans belong to the embedded controller. It never changes anything itself.
Run as root, it also reads the kernel log; the service can't, so each time it starts, a small
root step saves the few lines the doctor uses for **Settings → Setup**. If no driver is loaded at
all, it can also read the fan chip's ID from its I/O ports, as `sensors-detect` does, and name the
chip and its driver:

```bash
sudo thermalhub --diagnose --probe-chip
```

That is opt-in because the firmware may use the chip at the same moment (the same risk as
`sensors-detect`); it refuses while a fan-chip driver is loaded, and kernel lockdown (Secure Boot
on some distributions) blocks it. See [hardware.md](hardware.md#motherboard-fans-hwmon) for the
drivers.

### Fans changed speed when ThermalHub stopped
That is the hand-back: motherboard and GPU fans return to BIOS/driver control and AIO channels on
ThermalHub curves switch to the in-cooler fallback curve. Adjust it under
**Settings → In-cooler fallback curves**.

### OpenRGB isn't connected
Setup runs OpenRGB's SDK server as a user service at login. Check it with
`systemctl --user status openrgb-server`, or start the server in OpenRGB's **SDK Server** tab.

### NVIDIA fans are read-only
NVML only allows fan control to root: `sudo thermalhub-setup --nvidia-control`.

### Reporting a bug
Open a [bug report](https://github.com/codeaiforge/thermal-hub/issues/new?template=bug_report.yml)
with the archive from `sudo thermalhub --diag` (or **Settings → Setup → Diagnostics archive**). It
holds the versions, the doctor's findings, the config, settings and state, the hwmon tree and the
service log, with tokens, links, passwords, webhook URLs, the hostname, IP and MAC addresses, serial
numbers and user names replaced first, and the names you gave presets and virtual sensors turned
into `<name 1>`, `<name 2>`…; `REDACTED.txt` inside says what was replaced. Look through it before
you post it.
