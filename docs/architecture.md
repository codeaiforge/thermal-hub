# Architecture

ThermalHub is a single Python process (`python -m thermalhub`) run by systemd as the unprivileged
user `thermalhub`. It has no runtime dependencies beyond liquidctl, openrgb-python, nvidia-ml-py and
paho-mqtt (only used when MQTT is on), and serves its own dashboard.

```mermaid
flowchart TB
  client["Browser or installed app"] -- "HTTP, bearer token" --> server
  subgraph proc["thermalhub process · runs as user thermalhub"]
    server["server.py<br/>API + static web/"] --> ctl["controller.py<br/>validation · floors · loop · alerts"]
    ctl <--> state[("state.json<br/>settings.json")]
    ctl --> lc["lc.py"] & hw["hwmon.py"] & nv["nvidia.py"] & orgb["orgb.py"] & sys["sysmon.py"]
  end
  lc --> usb["liquidctl<br/>USB HID"]
  hw --> sysfs["/sys/class/hwmon<br/>pwmN"]
  nv --> nvml["NVML"]
  orgb --> sdk["OpenRGB SDK<br/>TCP 6742"]
  sys --> procfs["/proc, /sys<br/>read-only"]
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
evaluates each `curve` channel and writes only when the duty changes by ≥ 2 points. A channel whose
writes keep failing for 10 s is handed back (as on stop), raises a `write` alert and is tried
again each minute; the alert clears once a write works or the channel gets a new setting.
Each pass also reads back `pwmN_enable` of every header ThermalHub controls: one the BIOS/EC put
back in automatic mode (after resume, or on its own) is taken back; the third time in 5 minutes
raises a `reclaim` alert and leaves it to the BIOS until a new setting. For 15 s after start or
resume (`CLOCK_BOOTTIME` jumping ahead of `CLOCK_MONOTONIC`), stall checks wait, a curve whose
sensor has no reading yet holds its last duty, and coolers that failed to open are retried every
5 s instead of 60 s. It then
checks every tachometer for stalls, stores a history sample every 10 s (24 h in memory, also
published over MQTT when enabled) and fires preset rules whose time or power profile has just
been reached. A pump screen on Sensors is redrawn when its carousel page turns or a shown
temperature changes by a degree, at most every 5 s for value changes, since each frame takes
about a second to send. A fan being calibrated is skipped by the curves and stall checks. Devices that fail
are re-initialised; failed devices are retried every 60 s.

```mermaid
sequenceDiagram
  autonumber
  participant L as Poll loop
  participant S as Temperature sources
  participant C as Curve channels
  participant D as Devices
  participant A as Alerts
  loop every poll_interval (2 s)
    L->>D: read liquidctl status, sample /proc and /sys
    L->>S: refresh readings, smooth each one (EMA)
    L->>C: evaluate every channel on Curve
    C->>D: write duty when it changed by 2 points or more
    L->>A: check every tachometer
    A-->>L: stall: banner, journal, webhook
    L->>L: every 10 s: history sample, MQTT state
    L->>L: preset rules: time reached or power profile changed
    L->>D: sensor screen: send a new frame if the page or a value changed
    L->>D: temperature colours: send a colour when the sensor's colour changed
    L->>D: connect OpenRGB if needed, apply saved lighting
  end
```

A curve turns readings into a duty in this order:

```mermaid
flowchart TB
  src["Source readings, each smoothed<br/>(fast rise, slow fall)"] --> t["Curve temperature<br/>one source, or several combined:<br/>max:a#124;b hottest · avg:a#124;b average"]
  t --> miss{"Any member<br/>without a reading?"}
  miss -- yes --> full["100 %"]
  miss -- no --> resp["Response time<br/>optional extra smoothing"]
  resp --> hyst["Hysteresis<br/>hold inside the band,<br/>except at the floor or 100 %"]
  hyst --> interp["Interpolate between<br/>the curve's points"]
  interp --> clamp["Clamp to the floor<br/>and the hardware maximum"]
  full --> clamp
  clamp --> write{"Changed by<br/>2 points or more?"}
  write -- yes --> out["Write the duty"]
  write -- no --> keep["Keep the current duty"]
```

## Safety

* **Floors** (`Controller.floor`) are applied in validation, so they bind every caller: API,
  presets, saved state and settings changes. Raising a floor re-applies all channels at once.
* **Monotonic curves**: validation forces each point to be at least the previous one.
* **Missing source** → 100 %, including when any member of a combined source is missing.
* **Stall alerts**: a pump, or a fan at 30 % duty or more, that has spun since start and then
  reads 0 rpm for 10 s raises an alert (banner, journal, optional webhook). Channels never seen
  spinning, such as empty headers, never alert.
* **Hand-back**: before the first write to an hwmon or NVIDIA channel the original control mode
  is recorded in memory *and* in `state.json` (`hw_original`). `release()` restores it — called
  on normal stop and by `thermalhub --release` from `ExecStopPost`, which systemd runs after
  every stop including crashes. If the recorded mode was already manual, a known automatic mode
  for the chip family is used, else the fan is left at 100 %.
* AIO channels that were on a ThermalHub `curve` receive the in-cooler fallback curve (or
  `release_duty` if the device has no curve memory).
* A hang without exiting is covered by systemd: the unit is `Type=notify` with
  `WatchdogSec=60`, and the poll loop (not a thread) sends `WATCHDOG=1` each pass. A pass stuck
  for 60 s gets the process killed, which runs `ExecStopPost` (`--release`) and then a restart.
  On nct6687d boards the driver's own lease (#25) hands those headers back sooner.
* A broken config (bad JSON, short token, bad port, unreadable TLS files) exits with 78, and
  `RestartPreventExitStatus=78` stops the restart loop. `--release` still runs, with the
  defaults, so the fans are handed back. Setup runs `--check-config` before restarting.
* `--release` after a crash only connects and hands back; it does not re-apply saved settings
  first, so it finishes well inside `TimeoutStopSec=30`.
* After `kill -9`, the hand-back to a USB cooler can come up to about 20 s late. The process
  cannot exit until the kernel has closed its USB HID connection, and that waits for any transfer
  to the cooler that was in flight (`usbhid_close` → `usb_kill_urb`; 0.3–20 s measured on a
  Kraken 2023). Meanwhile the cooler keeps ThermalHub's last duty, which is never below the
  floors. See [#12](https://github.com/codeaiforge/thermal-hub/issues/12).

```mermaid
sequenceDiagram
  participant S as systemd
  participant T as thermalhub (service)
  participant R as thermalhub --release
  participant H as Hardware
  T->>T: before the first write to a header or NVIDIA fan,<br/>record its mode in state.json (hw_original)
  T->>H: Fixed and Curve duties
  alt clean stop (systemctl stop, reboot, upgrade)
    S->>T: SIGTERM
    T->>H: restore recorded modes, in-cooler fallback curves
    T->>T: mark clean_stop
    S->>R: ExecStopPost
    R->>H: restore recorded modes again (harmless), skip liquidctl
  else crash, kill -9, out of memory
    S--xT: process gone
    S->>R: ExecStopPost
    R->>H: connect, restore recorded modes, in-cooler fallback curves
  end
  Note over S,R: TimeoutStopSec=30 bounds the whole stop
```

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

The unit uses `ProtectSystem=strict`, `ProtectHome`, `NoNewPrivileges`, an empty capability set,
restricted address families, `ProtectKernelLogs`, `ProtectHostname`, `RestrictRealtime`,
`RestrictNamespaces`, `MemoryDenyWriteExecute`, `SystemCallFilter=@system-service` and
`UMask=0077`. `systemd-analyze security thermalhub.service` scores it **2.9 OK** (it was 5.3
MEDIUM before 0.7), measured on the dev machine with the NVIDIA drop-in, which runs it as root
with only `CAP_SYS_ADMIN`; without the drop-in it runs as the `thermalhub` user and scores lower.
Checked there with the Kraken, OpenRGB, nct6687d headers and NVIDIA fan control.

One step runs as root: `ExecStartPre=-+… --kernel-log`, before each start. It reads the kernel
log, keeps only the lines the doctor's rules use (ACPI conflicts on the fan chip's ports, fan
drivers found or refused, module signature rejections; at most 50) and writes them to
`/var/lib/thermalhub/kernel-log.txt` for the service, which can't read the log itself. It takes no
input but the config file's `state_file`, and the `-` keeps a failure from stopping the start.

Off on purpose, as the unit's comments say:

* `ProtectKernelTunables`: makes `/sys` read-only, so no fan writes.
* `ProtectClock`, `DeviceAllow`, `PrivateDevices`: a device allow-list would cut off the cooler
  (`hidraw`, USB) and the NVIDIA GPU; `ProtectClock` implies `DeviceAllow=char-rtc r`.
* `ProtectProc=invisible`: hides other fan tools from the conflict check.
* `ProcSubset=pid`: hides `/proc/stat` (CPU load) and `/proc/driver/nvidia`.
* `PrivateUsers`, `PrivateNetwork`, `IPAddressDeny`: hardware access as root, and a network
  service.
