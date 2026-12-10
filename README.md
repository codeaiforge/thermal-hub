<div align="center">

<img src="src/thermalhub/web/icon.svg" width="88" alt="ThermalHub logo">

# ThermalHub

**Fan, pump and RGB control for Linux — from any browser, or installed as an app on your desktop and phone.**

[![CI](https://github.com/codeaiforge/thermal-hub/actions/workflows/ci.yml/badge.svg)](https://github.com/codeaiforge/thermal-hub/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/codeaiforge/thermal-hub?sort=semver)](https://github.com/codeaiforge/thermal-hub/releases/latest)
[![License: GPL v3+](https://img.shields.io/badge/license-GPL--3.0--or--later-blue)](LICENSE)
![Platform: Linux](https://img.shields.io/badge/platform-Linux-informational)
![Python 3.10–3.14](https://img.shields.io/badge/python-3.10%E2%80%933.14-informational)

</div>

ThermalHub is a system service for Linux with a web dashboard for your AIO cooler, motherboard
and GPU fans, RGB lighting and sensors. It enforces minimum speeds, only accepts curves that rise
with temperature, and hands every fan back to the BIOS when it stops, including after a crash.

<p align="center">
  <img src="docs/images/dashboard.png" width="760" alt="ThermalHub dashboard: temperatures, system panel, pump and fan curves">
  &nbsp;
  <img src="docs/images/mobile.png" width="200" alt="ThermalHub on a phone">
</p>

<p align="center"><b><a href="https://codeaiforge.github.io/thermal-hub/?demo">Try the live demo</a></b> (simulated hardware, runs in your browser)</p>

## Contents

- [Features](#features)
- [How it works](#how-it-works)
- [Supported hardware](#supported-hardware)
- [Install](#install)
- [First steps](#first-steps)
- [Safety model](#safety-model)
- [Configuration](#configuration)
- [Command line](#command-line)
- [HTTP API](#http-api)
- [Troubleshooting](#troubleshooting)
- [Development](#development)
- [Contributing, security and license](#contributing-security-and-license)

## Features

- **Fan modes.** Pumps, AIO fans, motherboard headers and GPU fans support *Auto* (BIOS or
  driver), *Fixed*, *Curve* and *Target* (hold the coolant at a temperature, with as little fan as
  it takes: gentle, normal or firm). A curve can follow any temperature sensor (CPU, coolant, GPU,
  NVMe, motherboard), the hottest or average of two, or a virtual sensor (a difference such as
  coolant − case air, or an offset), with optional hysteresis, response
  time, and separate limits on how fast fans speed up and slow down. Supported coolers also offer an *In-cooler curve* stored in the device.
- **Lighting.** Effects, colours, speed and direction on liquidctl RGB controllers, and
  motherboard, RAM, GPU and peripheral RGB through [OpenRGB](https://openrgb.org), with a colour
  per zone. **All lighting** sets every device at once, and *Temperature* colours follow a sensor
  from cool to hot.
- **Kraken LCD.** Your own picture, sensor screens (one to three temperatures, or a carousel of pages), or the coolant screen; a live preview, brightness, rotation and tilt.
- **Dashboard.** Installable web app (PWA) for desktop and phone with live temperatures and
  history in °C or °F, a system panel (per-core CPU load, memory, network, disk, all sensors),
  presets, a one-click dust clear (every fan at 100 % for 60 s) and a demo mode.
- **Cooling benchmark.** The same test each time (fixed fan and pump speeds, idle, then a fixed CPU
  load), kept and compared with earlier runs: CPU over coolant shows the paste and mount, coolant
  over air the radiator and dust. Uses `stress-ng` when installed (recommended by the packages; on
  Arch, `pacman -S stress-ng`), else a built-in load; runs
  are only compared with runs on the same load.
- **History.** The service keeps 24 h of temperatures, speeds and duties: the chart shows 10 min,
  1 h or 24 h, **CSV** downloads it, and `/metrics` serves it to Prometheus.
- **Home Assistant.** With an MQTT broker set under **Settings**, ThermalHub shows up in Home
  Assistant by itself: temperatures, fan speeds and duties, a problem sensor for stopped fans, and
  a select that applies presets.
- **Settings.** Safety limits, fallback curves, sensors, backends, OpenRGB and the access token
  can be changed from the dashboard. A setup checklist shows what is missing and how to fix it.
- **Automated setup.** The installer loads your fan-controller driver, writes udev rules and
  permissions, installs and configures OpenRGB, opens the firewall to your local network only and
  runs a self-check.
- **Unprivileged service.** Runs as a dedicated system user in a sandboxed systemd unit, with a
  token-protected API.

## How it works

ThermalHub is one service on your PC. Every browser or phone talks to it over HTTP with a token;
only the service touches hardware.

```mermaid
flowchart LR
  subgraph clients["Your devices"]
    direction TB
    pc["Desktop browser<br/>or installed app"]
    phone["Phone<br/>installed web app"]
  end
  subgraph svc["ThermalHub service · systemd, unprivileged"]
    direction TB
    api["Dashboard + HTTP API<br/>port 8420, token"]
    ctl["Controller<br/>floors · curves · alerts"]
    api --> ctl
  end
  subgraph hw["Your PC's hardware"]
    direction TB
    aio["AIO coolers, fan and RGB hubs<br/>liquidctl · USB"]
    mb["Motherboard and AMD GPU fans<br/>hwmon · sysfs"]
    nv["NVIDIA GPU fans<br/>NVML"]
    rgb["Other RGB devices<br/>OpenRGB SDK"]
  end
  pc -- "HTTP + token" --> api
  phone -- "HTTP + token" --> api
  ctl --> aio & mb & nv & rgb
```

## Supported hardware

| Backend | Hardware | Controls |
|---|---|---|
| [liquidctl](https://github.com/liquidctl/liquidctl) 1.16 | NZXT Kraken X3/Z3/2023, Smart Device, RGB controllers; Corsair Hydro & Commander; Aquacomputer; Lian Li Uni … ([full list](https://github.com/liquidctl/liquidctl#supported-devices)) | Pump and fan duty, in-cooler curves¹, lighting, Kraken LCD |
| Linux hwmon | Motherboard fan headers (Nuvoton nct67xx, ITE it87, Fintek, Winbond …), AMD GPUs | Auto, fixed, curves |
| NVIDIA NVML | GeForce / RTX GPUs with the proprietary driver | Readings; control when allowed² |
| OpenRGB | Motherboards, RAM, GPUs, peripherals | Mode, colours, speed |
| `/proc`, `/sys` | CPU, memory, network, disk, all sensors | Read-only |

¹ Kraken X3/Z3/2023 and Corsair Hydro Platinum. ² NVIDIA only allows fan control to root; it is
an explicit opt-in. Details and known limits: [docs/hardware.md](docs/hardware.md).

## Install

Download the package for your distribution from the
[latest release](https://github.com/codeaiforge/thermal-hub/releases/latest):

| Distribution | Command |
|---|---|
| Debian 12+, Ubuntu 22.04+, Linux Mint 21+ | `sudo apt install ./thermalhub_*_amd64.deb` |
| Fedora 40+ | `sudo dnf install ./thermalhub-*.x86_64.rpm` |
| openSUSE and others | *Install from source* below (`install.sh` supports zypper) |
| Arch, Manjaro, EndeavourOS | `sudo pacman -U thermalhub-*.pkg.tar.zst` |

Then run the interactive setup once. It sets up OpenRGB for your desktop user, asks about NVIDIA
and runs sensor detection if needed:

```bash
sudo thermalhub-setup
```

<details>
<summary><b>Install from source</b></summary>

```bash
git clone https://github.com/codeaiforge/thermal-hub.git
cd thermal-hub
./install.sh            # asks for your password once
```

`install.sh` supports apt, dnf, zypper and pacman. It is safe to re-run and is installed as
`sudo thermalhub-setup`. Remove with `./uninstall.sh` (settings are kept).
</details>

<details>
<summary><b>What setup does</b></summary>

| Step | What happens |
|---|---|
| Service | System user `thermalhub`, Python environment in `/opt/thermalhub`, hardened systemd unit, suspend/resume hook |
| Fan controller | Tries the Super I/O drivers (nct6775, nct6683, it87, f71882fg, w83627ehf), which only probe their own ports; falls back to `sensors-detect --auto` (interactive setup only). Whatever works is loaded at every boot. For chips the kernel can only read (NCT6687D on many MSI boards, newer ITE chips) it names the out-of-tree driver, which `--fan-driver` builds with DKMS on request |
| Permissions | udev rules and ACLs for USB coolers and fan PWM controls, so the service never needs root |
| OpenRGB | Installs it (your distribution, else Flathub), runs its SDK server at login as a user service, and switches off OpenRGB's NZXT detectors so the two never fight over a device |
| Firewall | ufw/firewalld: allows the dashboard port from your local network (and Tailscale) only, when the network may open the dashboard |
| NVIDIA | Asks whether to allow fan control (runs the service as root) |
| Other tools | Detects CoolerControl, fancontrol, thinkfan, NBFC and offers to stop them |
| Migration | Carries settings over from the pre-release `nzxt-bridge` and removes it |

Options: `--nvidia-control`, `--no-nvidia-control`, `--acpi-lax`, `--no-openrgb`,
`--no-firewall`, `--yes`, `--link`, `--network`, `--local`, `--tls`, `--no-tls`, `--fan-driver=nct6687d|it87`,
`--remove-fan-driver`. See `thermalhub-setup --help`.
</details>

## First steps

1. Setup asks who may open the dashboard: **only this PC**, or **phones and other PCs on this
   network**, which turns on HTTPS with a self-signed certificate (browsers warn once per
   device). Change it later with `sudo thermalhub-setup --network` or `--local`. A package
   install doesn't ask and starts with this PC only; run `sudo thermalhub-setup` to choose.
   Setup ends with your dashboard link (and a QR code for your phone when the network may open
   it): `https://<your-pc>:8420/#token=…`. The browser stores the token. The link is the password, so
   it is printed only to a terminal, never into a log; show it again with
   `sudo thermalhub-setup --link`.
2. On a phone, use *Add to Home Screen*.
3. Open **Settings** (gear icon) and check that every item in the **Setup** list is green.
4. Pick a mode per fan, press **Apply**, and save combinations as **Presets**. Under
   **Automatically**, presets can switch at a time of day, with the power profile, or while a
   game runs.

**Away from home / install as an app on every device:** use
[Tailscale](https://tailscale.com) and run `sudo tailscale serve --bg 8420` on the PC. You get
HTTPS and a private address without opening router ports. Never port-forward 8420.

**HTTPS on your network without Tailscale:** `sudo thermalhub-setup --network` opens the
dashboard to your network with a self-signed certificate; browsers warn once per device. To use
your own certificate, set `tls_cert` and `tls_key` in `/etc/thermalhub/config.json`. An install
from before 0.7 that is open to the network over plain HTTP keeps working, with a warning in
setup and in **Settings → Setup**.

**If a link leaks:** the `#token=…` part never reaches a server, but it does stay in browser
history, and a photo of the QR code is the token. **Settings → Access → New token** makes the
old one stop working everywhere; every device then needs the new link.

**Game mode:** under **Automatically**, tick *While a game runs, apply* and pick a preset (save
one first, for example with every fan on a steeper curve and the lighting you want while
playing). When a game starts, ThermalHub applies it; when the last game ends, the settings from
before come back, and schedules wait in between. Steam games are found by themselves (each runs
under Steam's `reaper` wrapper). For games outside Steam, let
[GameMode](https://github.com/FeralInteractive/gamemode) tell ThermalHub: launch them with
`gamemoderun` and add this to `~/.config/gamemode.ini`, with your token and `https` if the
dashboard uses it:

```ini
[custom]
start=curl -sk -X POST -H "Authorization: Bearer YOUR_TOKEN" -d '{"running":true}' http://localhost:8420/api/game/hook
end=curl -sk -X POST -H "Authorization: Bearer YOUR_TOKEN" -d '{"running":false}' http://localhost:8420/api/game/hook
```

The token is the password to your fans, so keep that file private (`chmod 600`).

**Read-only link:** **Settings → Access → Create read-only link** gives a second token that can
view everything and change nothing, for wall displays, Home Assistant or Prometheus.

## Safety model

| Guarantee | How |
|---|---|
| Minimum speeds | Pump 60 %, AIO fans 20 %, case fans 20 %, GPU fans 25 % (or the GPU's own minimum), enforced by the service; no client or preset can go below them |
| Sane curves | Duty can never fall as temperature rises; points are clamped to the floor |
| Lost sensor | A curve whose sensor stops reporting runs its fans at 100 % |
| Stalled fan | A pump, or a fan above 30 % duty, that has spun and then reads 0 rpm for 10 s raises an alert: dashboard banner, journal and an optional webhook |
| Hand-back | On every stop, including crashes and `kill -9` (`ExecStopPost=thermalhub --release`), motherboard/AMD fans return to their recorded BIOS mode, NVIDIA fans to the driver, and AIO channels on a ThermalHub curve get an in-cooler fallback curve |
| Untouched by default | Motherboard and GPU fans stay on *Auto* until you change them |
| Coexistence | NZXT devices are hidden from OpenRGB, and conflicting fan daemons are detected |

Whatever stops ThermalHub, every fan ends up under something that still reacts to temperature:

```mermaid
flowchart TD
  run["ThermalHub running<br/>fans on Fixed or Curve"] --> how{"How does it stop?"}
  how -- "systemctl stop, reboot, upgrade" --> rel["The service hands back<br/>before it exits"]
  how -- "crash, kill -9, out of memory" --> post["systemd runs<br/>thermalhub --release"]
  rel & post --> back(["Hand-back"])
  back --> mb & nv & aio
  mb["Motherboard and AMD fans<br/>back to their BIOS mode"]
  nv["NVIDIA fans<br/>back to the driver"]
  aio["AIO pump and fans<br/>in-cooler curve on coolant temperature"]
```

The design is explained in [docs/architecture.md](docs/architecture.md).

## Configuration

Most settings live in the dashboard (**Settings**) and apply immediately. They are stored in
`/var/lib/thermalhub/settings.json`; precedence is *defaults < `/etc/thermalhub/config.json`
< settings.json*. Address and port are only read from `config.json`, so a typo in the dashboard
can never lock you out.

| Key | Default | Description |
|---|---|---|
| `config_version` | `1` | The config file's layout, written by setup. A config for a newer ThermalHub is refused instead of half understood |
| `bind`, `port` | set by setup, `8420` | Listen address: `127.0.0.1` (this PC only, and Tailscale) or `0.0.0.0` (your network); `--local` and `--network` set it |
| `token` | generated | API token; rotate from the dashboard |
| `read_token` | none | Optional read-only token (GET routes only); create or remove it in the dashboard |
| `mqtt` | off | `{"enabled", "host", "port": 1883, "username", "password", "tls", "discovery_prefix": "homeassistant"}`: Home Assistant over MQTT; the password is never sent back to the dashboard |
| `tls_cert`, `tls_key` | none | Certificate and key files: the service then serves HTTPS (`config.json` only; `--tls` sets them) |
| `pump_min_duty` | `60` | Pump floor (never below 20) |
| `fan_min_duty` / `case_fan_min_duty` / `gpu_fan_min_duty` | `20` / `20` / `25` | Fan floors |
| `release_duty` | `70` | Duty left on AIO fans without an in-cooler curve when ThermalHub stops |
| `keep_apart_rpm` | `0` | Keep calibrated fans at least this many rpm apart, so fans at nearly the same speed don't throb. Curve and Target fans are raised up to 5 %; Fixed fans keep their duty and are steered around; 50 is plenty, 0 is off. **Settings → Quiet** |
| `alert_webhook` | empty | URL that receives stall alerts as a JSON POST (`title`, `message`, `id`, `state`) |
| `cpu_sensor` | `auto` | `coretemp`, `k10temp`, `zenpower` … |
| `poll_interval` | `2.0` | Seconds |
| `hwmon` / `nvidia` | `true` | Backends on/off |
| `openrgb` | `{"enabled": true, "host": "127.0.0.1", "port": 6742, "exclude": ["NZXT"]}` | OpenRGB connection |
| `fallback_curves` | see source | In-cooler pump/fan curves `[[°C, %], …]` |

## Command line

```text
thermalhub --version
sudo -u thermalhub thermalhub --diagnose   # what the service can see and write
sudo thermalhub --diagnose                 # as root: the doctor also reads the kernel log
sudo thermalhub --diagnose --probe-chip    # and reads the fan chip's ID (opt-in; see troubleshooting)
sudo thermalhub --diag                     # a redacted archive to attach to a bug report
sudo thermalhub-setup [options]            # check and repair the installation
sudo thermalhub-setup --link               # show the dashboard link and QR code again
systemctl status thermalhub                # service state
journalctl -u thermalhub -f                # logs
```

## HTTP API

All endpoints except `/api/health` require `Authorization: Bearer <token>`.

```bash
curl -s -H "Authorization: Bearer $TOKEN" http://localhost:8420/api/v1/state | jq '.channels[] | {id, rpm, duty}'
curl -s -H "Authorization: Bearer $TOKEN" -X POST http://localhost:8420/api/v1/channel \
     -d '{"id":"hw:nct6798.nct6798.656:pwm2","mode":"curve","source":"cpu","points":[[40,25],[70,60],[85,100]]}'
```

Scripts should use the `/api/v1/` paths: they, the MQTT topics, the metric names and the config keys are kept stable from 1.0 ([what is covered](docs/api.md#versions-and-stability)). Full reference: [docs/api.md](docs/api.md).

## Troubleshooting

Start with **Settings → Setup** in the dashboard or `sudo thermalhub-setup`; both say what is
wrong and how to fix it. [docs/troubleshooting.md](docs/troubleshooting.md) covers the common
cases: no motherboard fans, a cooler that won't open, OpenRGB not connecting and NVIDIA
read-only.

## Development

```bash
make dev        # virtualenv with pytest, ruff, pyyaml
make check      # ruff, shellcheck, dashboard JS syntax, pytest
make demo       # dashboard with simulated hardware at http://localhost:8777/?demo
make deb        # local .deb without nfpm (release packages are built by CI with nfpm)
```

The test suite runs against fake liquidctl, NVML and OpenRGB modules and a fake
`/sys/class/hwmon` tree, so it needs no hardware. Layout:

```text
src/thermalhub/       service: controller, backends (lc, hwmon, nvidia, orgb), HTTP API, web/ dashboard
packaging/            systemd unit, udev rules, helpers, nfpm config, package scripts
install.sh            setup (also installed as thermalhub-setup)
tests/                pytest suite with hardware fakes
docs/                 architecture, API, hardware, troubleshooting
```

## Contributing, security and license

- See [CONTRIBUTING.md](CONTRIBUTING.md). To report new hardware, open a *Hardware support*
  issue with the `--diagnose` output.
- Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).
- Everyone participating agrees to the [Code of Conduct](CODE_OF_CONDUCT.md).

ThermalHub is free software under the [GNU General Public License v3.0 or later](LICENSE).
Copyright © 2026 [CodeAIForge](https://codeaiforge.com). Third-party components and trademark
notes are listed in [NOTICE](NOTICE).

ThermalHub is not affiliated with NZXT, Corsair, NVIDIA, AMD or any other hardware vendor. It
builds on [liquidctl](https://github.com/liquidctl/liquidctl),
[OpenRGB](https://openrgb.org), [openrgb-python](https://github.com/jath03/openrgb-python) and
the Linux hwmon and [lm-sensors](https://github.com/lm-sensors/lm-sensors) projects.

> **Disclaimer.** ThermalHub changes fan and pump speeds. You are responsible for keeping your
> hardware within safe operating conditions. The software is provided without warranty (see
> LICENSE).
