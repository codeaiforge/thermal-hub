# HTTP API

Base URL `http://<host>:8420`, or `https://` when `tls_cert` and `tls_key` are set. Every endpoint
except `/api/health` requires `Authorization: Bearer <token>`. The optional read-only token
works for every GET route; anything else with it returns 403. `/api/state` says which one was
used in `access` (`full` or `read`). Bodies and responses are JSON. Errors return
`{"error": "<message>"}` with status 400 (invalid input), 401 (token), 403 (read-only token),
404 (unknown id), 409 (backend not connected), 429 (too many wrong tokens) or 502 (device error).

After 5 wrong tokens within a minute from one address, that address gets 429 with `Retry-After`
for 60 s, without its token being checked; each further lockout doubles, up to 15 minutes, and a
right token resets the count. Other addresses are not affected. For a proxy on the same PC
(`tailscale serve`, Caddy, nginx) the client is the last `X-Forwarded-For` entry, so one client
guessing through it doesn't lock out the others; that header is trusted only from loopback.

## Read

| Method | Path | Returns |
|---|---|---|
| GET | `/api/health` | `{"ok": true}` (no token) |
| GET | `/api/state` | Everything the dashboard shows (below) |
| GET | `/api/settings` | Editable settings, defaults, metadata and the setup checklist |
| GET | `/api/history?minutes=60&cols=temp:cpu,rpm:` | Samples kept by the service (one per 10 s, 24 h): `{"columns": ["t", …], "rows": [[unix time, …], …]}`. `minutes` is 1–1440; `cols` keeps columns that equal or start with the given names |
| GET | `/api/history.csv?minutes=1440` | The same as CSV |
| GET | `/metrics` | Prometheus text: `thermalhub_temperature_celsius`, `thermalhub_fan_rpm`, `thermalhub_fan_duty_percent`, `thermalhub_alerts_active` |

## Home Assistant (MQTT)

With `mqtt` enabled, ThermalHub publishes, with `<node>` = `thermalhub_<hostname>`:

| Topic | Content |
|---|---|
| `thermalhub/<node>/status` | `online` / `offline` (retained; `offline` is the last will) |
| `thermalhub/<node>/state` | JSON of every history column, `alerts` (count) and `preset` (last applied), every 10 s |
| `thermalhub/<node>/preset/set` | Publish a preset name to apply it |
| `homeassistant/<component>/<node>/<object>/config` | Discovery (retained), re-sent when sensors, channels or presets change |

History columns are `temp:<source id>`, `rpm:<channel id>` and `duty:<channel id>`. History is
kept in memory, so it starts again when the service restarts. `/metrics` needs the token like
every other route; in Prometheus use `authorization: {credentials: <token>}` in the scrape config.

`GET /api/state` and `/api/health` answer cross-origin requests (`Access-Control-Allow-Origin: *`,
with a preflight that allows only `GET` and the `Authorization` header), so another PC's dashboard
can show this one in its Other PCs card. The token is still required and no cookies are used;
every other route, and every change, stays same-origin. A dashboard served over HTTPS cannot read
a PC that only speaks plain HTTP (the browser blocks mixed content).

`/api/state` contains `channels` (id, group, label, kind, rpm, duty, modes, floor, writable,
note, setting), `sources` (temperature sources: id, label, kind, value; virtual sensors also have `how`
`diff` or `offset`, `name`, `a`, and `b` or `n`), `devices` (liquidctl
devices with status, lighting channels and modes, LCD), `openrgb`, `system`, `settings`,
`presets`, `schedule`, `power_profile` (or null), `failed`, `alerts` (active alerts: id, kind `stall`, `health`, `write` or `reclaim`, message, since), `dust_left` (seconds of a dust clear left, 0 when none runs) and `rev`
(increments whenever settings or alerts change).

Each channel's `why` says why it runs at its speed: `text` (the sentence the dashboard shows),
`mode`, `by` and `since` (what last set it: `set by hand`, a preset, a scheduled preset, a restore,
and the Unix time). On a curve it also has `source`, `temp` (the smoothed reading), `eased` (after
the response time), `used` (after hysteresis), `curve` (the duty the curve gives), `target`
(after the floor and maximum), `stepped` (after the step limits) and `duty` (what was sent:
changes under 2 % are skipped).
`temp` is null when the sensor has no reading and the channel runs at 100 %.

Each channel's `health` (null without a speed sensor) compares it with its own baseline: `status`
is `learning`, `ok` or `drift`, and `text` says how. Every minute a channel holds a steady duty
gives one sample of its rpm at that duty, in 5 % steps; the first 20 make the baseline (a
calibration also seeds it), and after 20 more a slow average is compared with it. A fan 15 % slower
(a pump 10 %) than its baseline raises a `health` alert, and so does a pump's coolant running 6 °C
warmer while the CPU is idle; each clears when well back. Baselines are kept in the state file.

## Fans and pumps

`POST /api/channel`

```json
{"id": "lc:nzxt-kraken-2023:pump", "mode": "hardware", "points": [[20, 60], [40, 85], [50, 100]]}
{"id": "hw:nct6798.nct6798.656:pwm2", "mode": "curve", "source": "cpu", "points": [[40, 25], [85, 100]]}
{"id": "hw:nct6798.nct6798.656:pwm1", "mode": "curve", "source": "max:cpu|nv:0", "points": [[40, 25], [85, 100]], "hysteresis": 2, "response": 6}
{"id": "lc:nzxt-kraken-2023:fan", "mode": "target", "source": "liquid:nzxt-kraken-2023", "target": 34, "feel": "normal"}
{"id": "nv:0:fan0", "mode": "fixed", "duty": 55}
{"id": "hw:amdgpu.0000:03:00.0:pwm1", "mode": "auto"}
```

`points` are `[°C, duty %]`, 2–10 of them. Duties below the channel's floor are raised to it and
curves are made non-decreasing; the stored result is returned.

A curve's `source` is one source id, or several combined: `max:a|b` follows the hottest,
`avg:a|b` the average. A combined source with any member not reporting runs the fans at 100 %.
Optional per curve: `hysteresis` (0–10 °C) ignores smaller temperature changes, except where the
curve reaches its floor or 100 %; `response` (0–60 s) adds smoothing on top of the default;
`step_up` and `step_down` (0–100 % a second, 0 = no limit) cap how fast the duty may rise and
fall. A new setting and a sensor with no reading (100 %) are never slowed.

`target` holds a slow sensor at a temperature with as little duty as it takes: the coolant
(`liquid:…`) or a virtual sensor made from it, never the CPU, which changes too fast. `target` is
20–60 °C (1–30 on a difference sensor) and `feel` is `gentle`, `normal` (default) or `firm`. It is
a PI controller run every pass, kept within the channel's floor and maximum, with a limit on how
fast the duty moves; it runs at 100 % when the sensor has no reading or is 8 °C over the target.

## Lighting and screen

| Method | Path | Body |
|---|---|---|
| POST | `/api/color` | `{"device", "channel": "sync"\|"led1"…, "mode", "colors": ["#rrggbb"], "speed": "slowest"…"fastest", "direction": "forward"\|"backward"}`. Mode `temperature` takes `{"source": <sensor id>, "colors": [2–3 colours, cool to hot], "range": [low, high] °C}` instead: the service sends the matching steady colour whenever the sensor moves a whole degree into a new colour |
| POST | `/api/lcd` | `{"device", "action": "brightness"\|"orientation"\|"screen"\|"image"\|"sensors"\|"tilt", "value"}`. `screen` takes `"liquid"`; `image` takes a picture as base64 or a `data:` URL (PNG, JPEG, GIF, WebP, BMP; up to 4096 × 4096 and a 4 MB request), cropped to the screen and sent again after reconnects and rotations; `sensors` takes `{"pages": [page, …up to 6], "seconds": 3–60}`, where a page is `[source id, …up to 3]` (temperatures), `["gauge", source id]` (an arc, 20–100 °C or 20–50 °C for coolant), `["load"]` (CPU and GPU usage with their temperatures), `["history", source id, 10–60]` (the last minutes as a line) or `["image"]`: drawn by the service, sent only when what it shows changes, a carousel when there is more than one page, and replaced by the coolant screen when ThermalHub stops; `tilt` (−45 to 45, clockwise) turns pictures and sensor screens for a pump head mounted at an angle |
| GET | `/api/lcd/preview?device=<key>` | PNG of the last frame sent to that screen; 404 while the cooler shows its own coolant screen. `lcd_frames` in `/api/state` counts frames per device, so a client fetches it only when it changes |
| POST | `/api/openrgb` | `{"device": "<id>", "mode", "colors": ["#rrggbb"], "speed": 0-100, "zones": {"<zone name>": "#rrggbb"}}`. `zones` colours single zones on a per-LED mode such as Direct; zones left out follow `colors[0]`. Mode `temperature` works as for `/api/color`, shown through the device's Direct or Static mode. `/api/state` lists each device's `zones`, and `openrgb.live` what every device shows now, hidden ones included (`name`, `hidden`, `mode`, `zones` with up to 12 sampled `colors` each, or a `note` when the mode runs on the device and can't be read back), re-read every poll |
| POST | `/api/lighting/sync` | `{"mode": "static"\|"off"\|"temperature", "colors": ["#rrggbb"], "source", "range"}` — one setting on every liquidctl and OpenRGB lighting device. Each device keeps it as its own setting, so changing one device later overrides it there. Returns `{"devices": <number set>, "errors": ["<device>: <why>"]}` |
| POST | `/api/signal` | Alert lighting, off by default: `{"enabled", "color": "#rrggbb", "flash", "stall", "lost", "temp": {"source", "above": 30-110, or 1-50 on a difference sensor} \| null, "devices": ["lc:<key>" \| "orgb:<id>"]}`, any subset (no `devices`: every light ThermalHub sets). While a fan or pump has stopped, a liquidctl device is lost or the temperature is over the limit (it clears 3 °C below), those lights show the colour, flashing every poll if `flash`; then their own lighting comes back. Hidden OpenRGB devices and a paused OpenRGB are left alone. `{"test": true}` shows it for 10 s. `/api/state` has `settings.signal`, and `signal` with `active` (why it shows now, or null) and `targets` |

## Presets

| Method | Path | Body |
|---|---|---|
| POST | `/api/presets` | `{"name"}` — save current settings |
| POST | `/api/presets/apply` | `{"name"}` |
| POST | `/api/health/reset` | `{"id"}` forgets a channel's health baseline (and a pump's coolant baseline), e.g. after replacing the fan; it is learned again |
| POST | `/api/virtual` | `{"sensors": [...]}` replaces the virtual sensors (at most 8), made from real sensors: `{"name", "kind": "diff", "a", "b"}` reads A − B (e.g. coolant − case air) and `{"name", "kind": "offset", "a", "n"}` reads A + n °C (n −30 to 30). Each gets an id `virt:N`, kept when sent back with it, and is then a source like any other (curves, lighting, pump screen, history, MQTT, metrics). No reading if A or B has none. Removing one still in use returns 409. A difference is written with a sign in "why" text (`+3.1 °C`) |
| POST | `/api/dustclear` | `{}` runs every controllable fan and pump at 100 % for 60 s, then puts each back to its setting (one never set goes back to auto); `{"cancel": true}` ends it early. Refused while a calibration runs. Seconds left are in `/api/state` `dust_left` |
| POST | `/api/calibrate` | `{"id"}` starts measuring a fan in the background (a minute or two): duty → rpm from 100 % down, each step read until the speed settles (3–8 s, the median of the last three readings), where it stops and where it restarts. Pumps are refused and AIO fans stay above their floor. Progress is in the channel's `calibrating`, the result in its `calibration` (`table`, `stops_at`, `starts_at`), an error in `calibration_error` |
| POST | `/api/bands` | `{"id", "bands": [[from, to], …]}` sets up to 4 rpm ranges a fan never sits in (some speeds make a case or radiator hum); `[]` removes them. Each is 20 rpm wide or more and they must not overlap. Needs the fan's calibration, which turns them into duties; bands whose duties touch are skipped as one. On a curve or target a duty inside a band runs just below it until it passes the band's middle by 2 %, then just above it until it falls 2 % under the middle; a Fixed duty runs at the band's nearer edge (the setting keeps the duty you chose). If the fan reads inside a band 8 s after a write (its calibration has drifted), that edge moves 1 % further out, up to 10 %; when its speed shows 1 % closer would be 10 rpm clear, it moves back in. A new calibration starts afresh. Floors, the fan's maximum and 100 % for a missing sensor or overheating win. The channel's `bands` in `/api/state` lists `{"rpm": [from, to], "duty": [first, last]}` |
| POST | `/api/listen` | `{"id", "duty"}` holds a fan at a duty, for finding by ear the speeds that hum (not under its floor); each call starts its 120 s again, after which the fan's own setting comes back. `{"id", "stop": true}` ends it now. Nothing is saved. Refused during a calibration or dust clear. The channel's `listening` in `/api/state` is true meanwhile |
| POST | `/api/game` | Game mode: `{"enabled": true, "preset": "Gaming"}`, any subset. While a game runs the preset is applied; when the last one ends the settings from before come back (kept in the state file across restarts), and schedules wait meanwhile. Steam games are found by their `reaper SteamLaunch AppId=` wrapper, every 5 s. `/api/state` has `game`: `enabled`, `preset`, `running` (e.g. `"Steam game 1245620"`, or null) and `active` |
| POST | `/api/game/hook` | `{"running": true}` / `{"running": false}`: a game outside Steam started or ended, from GameMode's `[custom]` `start=` and `end=` scripts (see the README) |
| POST | `/api/schedule` | `{"rules": [{"at": "22:00", "preset": "Quiet"}, {"profile": "performance", "preset": "Gaming"}]}` replaces the automatic rules (at most 20). Profiles: `power-saver`, `balanced`, `performance` (power-profiles-daemon). A rule fires when its time is reached or its profile becomes active, never at start-up |
| DELETE | `/api/presets/<name>` | — |

## Settings and maintenance

| Method | Path | Body |
|---|---|---|
| POST | `/api/settings` | Partial object of editable keys (see README → Configuration) |
| POST | `/api/settings/reset` | `{}` — remove all dashboard overrides |
| POST | `/api/token/rotate` | `{}` — returns `{"token"}`; the old token stops working |
| POST | `/api/token/read` | `{"enabled": true}` creates a new read-only token and returns `{"read_token"}` (any previous one stops working); `{"enabled": false}` removes it |
| POST | `/api/rescan` | `{}` — re-detect hwmon, NVIDIA, liquidctl and OpenRGB |
| POST | `/api/reconnect` | `{}` — re-initialise liquidctl devices |
