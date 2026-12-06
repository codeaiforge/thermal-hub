# Architecture

ThermalHub is a single Python process (`python -m thermalhub`) run by systemd as the unprivileged
user `thermalhub`. It has no runtime dependencies beyond liquidctl, openrgb-python and
nvidia-ml-py, and serves its own dashboard.

```text
 browser / PWA ──HTTP──▶ server.py ──▶ controller.py ──┬─▶ lc.py      liquidctl (USB HID)
   (token auth)            static web/                  ├─▶ hwmon.py   /sys/class/hwmon/*/pwmN
                                                        ├─▶ nvidia.py  NVML
                                                        ├─▶ orgb.py    OpenRGB SDK (TCP 6742)
                                                        └─▶ sysmon.py  /proc, /sys (read-only)
```

## Channels

Every controllable fan or pump is a **channel** (`channels.py`) with an id, a kind
(`pump`, `fan`, `case`, `gpu`), a hardware duty range and the modes its backend supports:

| Mode | Meaning | Who runs it |
|---|---|---|
| `auto` | BIOS / GPU driver decides | firmware |
| `fixed` | constant duty | device |
| `curve` | duty = f(any temperature source), re-evaluated every poll | ThermalHub |
| `hardware` | coolant-temperature curve stored in the cooler | cooler |

Channel ids are stable across reboots: `lc:<device-slug>:<channel>`,
`hw:<chip>.<device>:pwmN` (the hwmon *device* name, not the unstable `hwmonN` number) and
`nv:<gpu>:fan<N>`.

## Control loop

Every `poll_interval` seconds (default 2) the controller samples system metrics, reads every
liquidctl device, refreshes temperature sources and smooths them (fast rise, slow fall), then
evaluates each `curve` channel and writes only when the duty changes by ≥ 2 points. Devices that
fail are re-initialised; failed devices are retried every 60 s.

## Safety

* **Floors** (`Controller.floor`) are applied in validation, so they bind every caller: API,
  presets, saved state and settings changes. Raising a floor re-applies all channels at once.
* **Monotonic curves**: validation forces each point to be at least the previous one.
* **Missing source** → 100 %.
* **Hand-back**: before the first write to an hwmon or NVIDIA channel the original control mode
  is recorded in memory *and* in `state.json` (`hw_original`). `release()` restores it — called
  on normal stop and by `thermalhub --release` from `ExecStopPost`, which systemd runs after
  every stop including crashes. If the recorded mode was already manual, a known automatic mode
  for the chip family is used, else the fan is left at 100 %.
* AIO channels that were on a ThermalHub `curve` receive the in-cooler fallback curve (or
  `release_duty` if the device has no curve memory).

## State and configuration

| File | Owner | Contents |
|---|---|---|
| `/etc/thermalhub/config.json` | root:thermalhub 0640 | bind, port, initial token, optional defaults |
| `/var/lib/thermalhub/settings.json` | thermalhub 0600 | dashboard overrides (incl. rotated token) |
| `/var/lib/thermalhub/state.json` | thermalhub | channel settings, lighting, LCD, presets, `hw_original` |

## Permissions

The service never needs root (except the NVIDIA opt-in):

* `70-thermalhub.rules` — NZXT (`1e71`) hidraw/USB nodes → group `thermalhub`.
* `99-thermalhub-acl.rules` — adds a group ACL, because other packages' `uaccess` ACLs mask the
  plain group bits.
* `71-thermalhub-hwmon.rules` + `hwmon-perms.sh` — `pwmN` and `pwmN_enable` writable by the
  group (NZXT kernel hwmon drivers are skipped; liquidctl owns those devices).

The unit uses `ProtectSystem=strict`, `ProtectHome`, `NoNewPrivileges`, an empty capability set
and restricted address families. `ProtectKernelTunables` is deliberately off because it makes
`/sys` read-only.
