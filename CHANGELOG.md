# Changelog

All notable changes to ThermalHub are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.8.0] — 2026-12-10

Context-aware control: fans that hold the coolant at a temperature, follow what the PC is doing,
stay out of each other's way and skip the speeds that hum.

### Added

- **Target** mode: hold the coolant at a temperature (for example 34 °C) with as little fan as
  it takes, set as **gentle**, **normal** or **firm** instead of control gains. Coolant only, or
  a virtual sensor made from it: the CPU changes too fast for it. A PI controller within the
  fan's floor and maximum, with a limit on how fast it moves, that can't wind up; 100 % when the
  sensor has no reading or the coolant is 8 °C over. Tested against a simulated loop with a
  lagging sensor and a sudden extra load (#38)
- **Virtual sensors**: a sensor made from others, kept in the state file and usable like any
  sensor (curves, lighting, pump screen, history, MQTT, metrics). A **difference** (A − B, e.g.
  coolant − case air: delta-T for radiator fans) or an **offset** (A + n °C, for a sensor that
  reads high). A curve on a difference gets a 0–30° axis, alert lighting a 1–50° limit and
  temperature colours a range of a few degrees; °F shows differences as differences. The card
  says when B only approximates the air, and that a fan curve on coolant − air partly reacts to
  its own fans (#37)
- **Game mode**: apply a preset while a game runs, and put the settings from before back when
  the last game ends (kept in the state file, so a restart mid-game still does). Steam games
  are found by themselves from Steam's `reaper` wrapper; other games through a GameMode
  `[custom]` hook (`POST /api/game/hook`, README). Presets include lighting, so a game can get
  its own colours too. Schedules wait while a game runs (#36)
- **Keep matched fans apart** (Settings → Quiet): identical fans a few rpm apart throb. With
  `keep_apart_rpm` set, a calibrated fan on a curve or target is raised just enough (at most 5 %,
  written even when under the usual 2 % step) to turn that many rpm away from every other
  calibrated fan ThermalHub drives, whatever their settings, from each fan's calibration table
  and its own current duty. Fixed fans keep the duty you chose and are steered around. "Why
  this speed" says so (#40)
- **Skip speeds**: per fan, up to 4 rpm bands it never sits in (some speeds make a case or
  radiator hum), under the fan's calibration line. A curve or target whose duty falls in a band
  runs just below it until the duty passes the band's middle, then just above it, with 2 % of
  hysteresis; a Fixed duty runs at the band's nearer edge. Bands that touch are skipped as one.
  If a fan reads inside a band anyway (its calibration has drifted), ThermalHub moves that edge
  further out until it reads clear, and back in when the fan slows again (after a clean).
  **Find by ear** holds the fan at a speed you slide to, and **Hums here** adds a band around
  it. Floors, the maximum and 100 % for a missing sensor or overheating win. "Why this speed"
  says when a band was skipped. All of it works in the demo too. New `POST /api/bands` and
  `POST /api/listen` (#41)
- Curves can limit how fast fans speed up and slow down, separately (**Speed up** and **Slow
  down**, % a second), so fans can react quickly to heat but not drop right after a short load.
  "Why this speed" says when a limit holds the duty back. A new setting and a missing sensor
  are never slowed (#39)
- **Dust clear** under Presets: every fan and pump at 100 % for 60 s, for example while you
  blow the dust out, then each back to its setting; **Stop** ends it early. Curves are held
  meanwhile, and a calibration can't start (#42)
- Temperatures in **°F**: a °C/°F switch on the Temperatures card, kept per browser. Readings,
  the history chart, curve editors, hysteresis, alert lighting and temperature-colour limits,
  "why this speed", health and alerts follow it; the service, API, config and MQTT keep °C (#42)

## [0.7.0] — 2026-12-09

Unattended safety and safe defaults: ThermalHub hands the fans back on its own when it hangs, a
write keeps failing, the config is broken or the BIOS won't let go, and it is reachable only as
far as you choose.

### Added

- systemd watchdog: the control loop reports to systemd on every pass. If it hangs without
  exiting (for example on a stuck USB read), systemd kills it after 60 s, the fans and pump are
  handed back as after any stop, and the service restarts. Before, they stayed at the last
  speed ThermalHub set until someone noticed (#29)
- A fan or pump whose writes keep failing (a driver reloaded, a cooler dropped off) is handed
  back to the BIOS or the device after 10 s, with an alert in the banner, webhook and MQTT. Its
  card says why. ThermalHub tries it again each minute and clears the alert once writes work.
  Before, it kept trying and the fan stayed wherever it was (#30)
- Fans the BIOS takes back are taken back: each pass reads the header's mode, on every board,
  not only nct6687d. If the BIOS keeps doing it (3 times in 5 minutes), an alert says so and
  the fan is left to the BIOS until you save a setting; check the BIOS fan settings. For 15 s
  after start or resume, stall alerts wait, a curve whose sensor isn't back holds its speed
  instead of jumping to 100 %, and a cooler that didn't open is retried every 5 s (#32)
- Wrong tokens are throttled: after 5 within a minute from one address, it gets 429 for 60 s,
  doubling up to 15 minutes, logged once per lockout. Clients behind `tailscale serve` are told
  apart by `X-Forwarded-For`. The dashboard stops polling while it asks for a token, shows
  "Locked: try again in N s" during a lockout, and the Other PCs card stops polling a PC that
  refused its token, so neither locks you out by itself (#33)
- `thermalhub --check-config` says what is wrong with the config file (#31)

### Changed

- Who may open the dashboard is now a setup choice: **only this PC** (`127.0.0.1`, also what
  Tailscale needs) or **phones and other PCs on this network**, which turns on HTTPS with a
  self-signed certificate. New options `--network` and `--local`. A new install that can't ask
  (a package, `--yes`) starts with this PC only; before, every install listened on the network
  over plain HTTP. Existing installs keep their setting; plain HTTP on the network now shows a
  warning in setup and in **Settings → Setup** (#34)
- The service unit is tighter: kernel logs, hostname, realtime scheduling and namespaces are
  off limits, memory can't be both writable and executable, only the system calls a normal
  service needs are allowed, and new files are private. `systemd-analyze security` goes from
  5.3 MEDIUM to 2.9 OK; docs/architecture.md lists what stays off and why (#35)

### Fixed

- A broken config file no longer makes the service restart every 3 seconds forever: it exits
  with code 78, systemd leaves it stopped, and the fans go back to the BIOS. Setup runs
  `--check-config` before restarting the service, so an upgrade never restarts into a config
  it can't read (#31)
- A fan setting that failed half-way (the header taken, the speed write refused) left the
  fan stuck at whatever speed it had, with neither ThermalHub nor the BIOS driving it. A failed
  change now goes back to the previous setting, or hands the fan back if that fails too
- A plain-HTTP request to the HTTPS port, such as an old `http://` bookmark, logs one line
  instead of a traceback

## [0.6.0] — 2026-12-09

Cooling health and several PCs: ThermalHub notices fans, pumps and coolant drifting from their
own baseline, and one dashboard watches every PC that runs it.

### Added

- **Cooling health**: each fan and pump learns its own baseline, its rpm at each duty, and the
  dashboard shows how it compares. A fan that turns 15 % slower than its baseline (a pump 10 %),
  or coolant that idles 6 °C warmer, raises an alert in the banner, the webhook and MQTT, with a
  suggestion (clean the filters, check the pump). Baselines survive restarts and upgrades;
  Reset learns again after replacing a fan (#22).
- **Other PCs**: add other PCs that run ThermalHub by their dashboard link (full or read-only);
  one row each shows its hottest temperature, fans turning, alerts and whether it is reachable,
  and Open goes to its own dashboard. Kept in the browser; the browser reads each PC directly, so
  `GET /api/state` now allows cross-origin reads (token still required). Settings can show this
  PC's full-control link (#26).

### Fixed

- The demo dashboard (opened without a ThermalHub service) stayed on "Connecting…" since 0.5.0.
- MSI boards with the nct6687d driver show the header names (CPU Fan, Pump Fan, System Fan 1–6)
  instead of Header 1–8.
- The fan driver setup installs is also built for kernels already installed but not yet booted,
  and setup rebuilds it if a kernel lacks it, instead of falling back to the read-only nct6683.

## [0.5.0] — 2026-12-08

Cooling insight and safety: each fan explains its speed, the lights and the pump screen show
more, and a kernel safety net covers fans on the nct6687d driver.

### Added

- Kernel safety net for fans on the out-of-tree nct6687d driver: ThermalHub renews the driver's
  fan-control lease from its main loop, so if it stops responding without exiting, the driver
  hands the fans back to the BIOS within 30 s. The Setup list shows it (#25).
- Each fan says why it runs at its speed: on a curve, the sensor reading, the duty on the curve
  and what changed it (response time, hysteresis, floor, a missing sensor); otherwise who is in
  control (ThermalHub, the BIOS, the GPU driver or the cooler). It also names what last set it
  (by hand, a preset or a scheduled preset) and when. The same is in `/api/state` as `why` (#23).
- **Other RGB** shows what each OpenRGB device shows now, one swatch per zone, read back from
  OpenRGB every 2 s: an OpenRGB effect such as AudioSync, or another program, is visible in the
  dashboard. Hidden devices are listed too, read-only. Modes that run on the device itself, such
  as Rainbow, say that their colours can't be read back (#28).
- **Alert lighting**: the lights show a problem across the room. While a fan or pump has stopped,
  ThermalHub has lost a device or a temperature is over a limit, the chosen NZXT and OpenRGB
  lights turn to a warning colour, flashing if you like, and go back to their own lighting when
  it clears. Off by default; a Test button shows it for 10 s (#24).
- Three new pump-screen pages for the sensor carousel: a **gauge**, **CPU and GPU load** bars
  next to their temperatures, and a **history line** of the last 10, 30 or 60 minutes (#27).
- Pump-screen sensor pages now fill the round screen: bigger numbers, a gauge to the rim (#27).

### Fixed

- Switching the pump screen from the coolant screen to sensor screens failed with "unsupported
  operand type(s)" until ThermalHub restarted.

## [0.4.1] — 2026-12-08

Fixes from running 0.4.0 on real hardware: OpenRGB devices that appear late, a crash loop with
OpenRGB 1.1, and steadier fan calibration.

### Added

- Docs: music- and screen-reactive lighting with the OpenRGB Effects plugin next to ThermalHub,
  and how to keep the two off each other's devices (#21).

### Fixed

- OpenRGB could be crashed in a loop: OpenRGB 1.1 crashes when a Genesis Xenon 200 mouse is written
  to, and ThermalHub restored that mouse's lighting after every restart. ThermalHub now pauses its
  automatic OpenRGB writes after two crashes in a row right after a restore and says so in the
  Setup list; hiding the device under Settings → OpenRGB ends the pause.
- OpenRGB devices found after ThermalHub connected (OpenRGB detects for ~20 s after it starts, and
  after a crash) never appeared, and Other RGB said it lists no devices. ThermalHub now refreshes
  the device list every 10 s and applies saved lighting to devices that appear.
- Calibration reads each step until the fan's speed settles (3–8 s) and keeps the median of the
  last three readings, so one jittery tachometer reading no longer makes the table go backwards.

## [0.4.0] — 2026-12-08

Closes the P2 milestone: the Kraken LCD, unified lighting and help with motherboard fan drivers.

### Added

- Kraken LCD pictures: **Upload picture** on the Pump screen card crops a picture to the screen and
  shows it; it is sent again after reconnects and when the rotation changes, and **Tilt** turns it
  by up to 45° for a pump head mounted at an angle.
- Kraken LCD sensor screens: **Sensors** shows one to three temperatures, coloured cool to hot;
  several pages make a carousel, and a page can be your picture. When ThermalHub stops, the
  cooler's own coolant screen comes back instead of numbers that no longer update.
- A preview of the pump screen on its card: the last frame sent, in a circle like the screen. Verified on a Kraken
  2023 with firmware 2.0.0, which the docs wrongly listed as unable to show static images (#18).
- **All lighting**: one colour, temperature colours or off on every NZXT and OpenRGB device at
  once; a device changed afterwards keeps its own setting (#19).
- *Temperature* lighting: a sensor and two or three colours from cool to hot over a range, on
  liquidctl channels and OpenRGB devices (#19).
- OpenRGB zones: a colour per zone on per-LED modes such as Direct (#19).
- `thermalhub-setup --fan-driver=nct6687d` or `=it87` builds an out-of-tree fan driver with DKMS
  from a pinned upstream commit, after a warning; `--remove-fan-driver` undoes it. Setup and the
  dashboard's Setup list name it when the kernel can only read the chip (#20).

### Fixed

- Handing a header back to automatic on the out-of-tree nct6687 driver used a value it refuses.
- OpenRGB is retried every 10 s instead of 30 s, so lighting comes back sooner after OpenRGB
  restarts (OpenRGB 1.1 can crash in its USB hotplug code).

### Changed

- Pillow is listed as a direct dependency; it was already installed with liquidctl.

## [0.3.0] — 2026-12-07

Closes the P1 milestone: history, Home Assistant, automatic presets, safer remote access and fan
calibration.

### Added

- Fan calibration: **Calibrate** in a fan's editor measures duty → rpm, where it stops and where it
  restarts, then restores its setting. Pumps are never calibrated, AIO fans stay above their floor,
  and it stops if the CPU passes 85 °C (#17).
- Home Assistant over MQTT: discovery of every temperature, fan speed and duty, a problem sensor
  for stopped fans and a select that applies presets; set the broker under **Settings → Home
  Assistant (MQTT)**. New dependency: paho-mqtt 2.2.0 (#14).
- Automatic presets: apply a preset at a time of day, or when the power profile
  (power-profiles-daemon) changes; set under **Presets → Automatically** (#15).
- Optional read-only token: **Settings → Access → Create read-only link** gives a link that can view
  everything (dashboard, history, `/metrics`) and change nothing (#16).
- Optional HTTPS: `sudo thermalhub-setup --tls` makes a self-signed certificate, or set `tls_cert`
  and `tls_key` in `config.json`; links and the QR code follow the scheme (#16).
- History kept by the service: one sample every 10 s for 24 h of temperatures, rpm and duty. The
  chart shows 10 min, 1 h or 24 h and survives reloads, **CSV** downloads it, and the new
  `/api/history`, `/api/history.csv` and Prometheus `/metrics` endpoints serve it (#13).

### Fixed

- The self-signed HTTPS certificate names only the address in the dashboard link, not every
  address on the PC (Docker and VM bridges included).
- The setup check retries a cooler once when the running service reads its reply first, instead
  of printing a liquidctl traceback.
- Calibration refuses to start when the CPU is already above 75 °C, instead of aborting part-way.

## [0.2.0] — 2026-12-07

Catches up with what comparable tools offer: curves from several sensors, tunable smoothing, stall
alerts, stable OpenRGB ids and a hardware report.

### Added

- Stall alerts: a pump, or a fan above 30 % duty, that has spun and then reads 0 rpm for 10 s
  shows a dashboard banner, is logged, and is POSTed to an optional `alert_webhook` (#7).
- `thermalhub --report`: a paste-ready hardware report (system, versions, diagnose output) for
  the Hardware support issue form; docs/hardware.md lists the hardware verified so far (#11).
- A curve can follow the hottest or the average of several sensors (`max:a|b`, `avg:a|b`); if any
  of them stops reporting, the fans run at 100 % (#8).
- Per-curve hysteresis (°C) and response time (s), ignored where the curve reaches its floor or
  100 %; the defaults keep the previous behaviour (#9).

### Changed

- OpenRGB devices are identified by name plus serial or stable location instead of their position
  in OpenRGB's list, so lighting settings stay on the right device after hotplug, rescans and
  reboots; settings and presets saved by 0.1.x are re-keyed on the first connect (#10).
- Package metadata says *Alpha* instead of *Production/Stable* while ThermalHub is 0.x (#11).

## [0.1.2] — 2026-12-07

Keeps the dashboard access token out of logs.

### Security

- Setup prints the dashboard link, which contains the access token, only to a terminal. Package
  installs no longer write it to the package manager's log (`/var/log/apt/term.log`,
  `/var/log/pacman.log`); `sudo thermalhub-setup --link` shows it.
  After installing 0.1.0 or 0.1.1 from a package, make a new token under **Settings → Access**.

## [0.1.1] — 2026-12-07

Safety fixes found by testing 0.1.0 on real hardware.

### Fixed

- After a crash or `kill -9`, AIO coolers get their in-cooler fallback curve again; the release step
  re-applied saved settings first and was stopped by systemd before it handed over.
- NVIDIA fan control (`--nvidia-control`) failed with "Insufficient Permissions": the service ran as
  root but without `CAP_SYS_ADMIN`. Upgrading the package, or
  re-running `sudo thermalhub-setup`, fixes existing installs.
- Setup no longer reports "fan controls found" for NCT6687D boards whose headers are read-only.
- The live demo is published to GitHub Pages with each release; the 0.1.0 deploy failed on
  mismatched Pages actions.

## [0.1.0] — 2026-12-06

First public release.

### Added
- **Fan and pump control** through one channel model for every backend: liquidctl (AIO coolers
  and fan/RGB controllers), Linux hwmon (motherboard headers, AMD GPUs) and NVIDIA NVML.
  Modes: *Auto* (BIOS/driver), *Fixed*, *Curve* on any temperature sensor, and *In-cooler curve*
  stored in Kraken X3/Z3/2023 and Corsair Hydro Platinum coolers.
- **Safety model**: per-kind duty floors that no client or preset can undercut, curves forced
  to rise with temperature, 100 % when a curve's sensor disappears, and hand-back of every fan
  to the BIOS/driver on stop — including crashes, via `ExecStopPost=thermalhub --release`.
- **Lighting**: liquidctl RGB controllers (effects, colours, speed, direction) and OpenRGB
  devices (motherboard, RAM, GPU, peripherals) with NZXT devices excluded from OpenRGB.
- **Kraken LCD**: screen on/off, brightness, rotation, coolant-temperature screen.
- **Web dashboard / PWA** for desktop and phone: live temperatures and history, system panel
  (CPU per core, memory, network, disk, all sensors), presets, demo mode.
- **Settings panel** with a setup checklist, safety limits, fallback curves, sensor and backend
  selection, OpenRGB connection and token rotation — applied live, stored in
  `/var/lib/thermalhub/settings.json`.
- **Automatic setup** (`install.sh` / `thermalhub-setup`): dependencies for apt, dnf, zypper and
  pacman; fan-controller driver detection and persistence; udev rules and ACLs so the service
  runs unprivileged; OpenRGB install, user service and NZXT-detector switch-off; firewall rule
  for the local network; NVIDIA opt-in; detection of conflicting fan tools; `--diagnose`.
- **Packages**: `.deb`, `.rpm` and Arch packages with an offline wheelhouse, built by CI.
- Token-protected HTTP API (`/api/state`, `/api/channel`, `/api/settings`, …).

### Migration
- Installs of the pre-release `nzxt-bridge` are migrated automatically: configuration, token,
  fan settings and presets are carried over and the old service, rules and user are removed.

[Unreleased]: https://github.com/codeaiforge/thermal-hub/compare/v0.8.0...HEAD
[0.8.0]: https://github.com/codeaiforge/thermal-hub/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/codeaiforge/thermal-hub/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/codeaiforge/thermal-hub/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/codeaiforge/thermal-hub/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/codeaiforge/thermal-hub/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/codeaiforge/thermal-hub/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/codeaiforge/thermal-hub/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/codeaiforge/thermal-hub/compare/v0.1.2...v0.2.0
[0.1.2]: https://github.com/codeaiforge/thermal-hub/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/codeaiforge/thermal-hub/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/codeaiforge/thermal-hub/releases/tag/v0.1.0
