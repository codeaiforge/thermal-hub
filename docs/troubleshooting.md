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

### No motherboard fans
Run `sudo thermalhub-setup`. If it reports an ACPI conflict, see
[hardware.md](hardware.md#motherboard-fans-hwmon). If no driver matches, your board may need a
newer kernel or an out-of-tree driver.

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
with the `--diagnose` output and the relevant `journalctl` lines (remove the token if it appears).
