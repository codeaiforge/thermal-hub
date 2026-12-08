# Hardware notes

Hardware not in the table below is supported through generic interfaces and tested with simulated
devices only. Reports of real hardware are very welcome: run
`sudo -u thermalhub thermalhub --report` and paste its output into a
[Hardware support issue](https://github.com/codeaiforge/thermal-hub/issues/new?template=hardware_support.yml).

## Verified on real hardware

| Device | Interface | Version | What was checked |
|---|---|---|---|
| NZXT Kraken 2023 (firmware 2.0.0) | liquidctl | 0.1.1 | Floors (pump 60 %, fan 20 %), Fixed duties reached, curve monotonicity, in-cooler fallback curve on clean stop and after `kill -9` |
| NZXT Kraken 2023 (firmware 2.0.0) | liquidctl | 0.3.0 | Calibration stops when the CPU passes 85 °C and restores the fan's curve; pump calibration refused |
| NZXT Kraken 2023 LCD (firmware 2.0.0) | liquidctl | 0.4.0 | Your picture, rotation and tilt; sensor screens with a two-page carousel and no flicker; preview matches; coolant screen back when ThermalHub stops |
| NZXT 2023 RGB Controller | liquidctl | 0.1.0 | Detected, lighting channels `led1`–`led3` and `sync` listed |
| NZXT 2023 RGB Controller | liquidctl | 0.4.0 | All lighting (colour, temperature colours, off) and temperature colours following the CPU |
| MSI MPG Z490 Gaming Plus (Nuvoton NCT6687D) | hwmon, `nct6683` | 0.1.1 | Detected, fan speeds read; headers correctly read-only (needs the out-of-tree `nct6687d` driver for control) |
| MSI MPG Z490 Gaming Plus (Nuvoton NCT6687D) | hwmon, `nct6687d` via `--fan-driver` | 0.4.0 | Driver built with DKMS and loaded; System Fan #1 at Fixed 30 % → 466 rpm and 90 % → 1242 rpm; curve; handed back to the BIOS on Auto, on stop and after `kill -9` |
| MSI MPG Z490 Gaming Plus (Nuvoton NCT6687D) | hwmon, `nct6687d` | 0.4.0 | `--remove-fan-driver` brings back `nct6683` (read-only) and removes the module, source and blacklist; `--fan-driver` again restores control. Full calibration of System Fan #1: stops at 10 %, restarts at 30 %, back on Auto afterwards |
| MSI Mystic Light (same board) | OpenRGB 1.1 Flatpak | 0.1.0 | Detected through the SDK server |
| GeForce GTX 1060 6GB (driver 580) | NVML, `--nvidia-control` | 0.1.1 | Floor (25 %), Fixed duty reached, handed back to the driver on clean stop and after `kill -9` |

All on Linux Mint 22.3, kernel 6.8. The 13 checks are in the 0.1.1 release notes. 0.3.0 also
checked HTTPS through the installer and power-profile preset rules inside the service on this PC;
0.4.0 the pump screen, lighting and the `nct6687d` driver.

## AIO coolers and controllers (liquidctl)

Any device liquidctl 1.16 supports is detected; speed and lighting channels come from its driver.

| Device | Notes |
|---|---|
| NZXT Kraken 2023 / Elite | Pump 20–100 %, fan header 0–100 %, in-cooler curves, LCD brightness/rotation/liquid screen and static pictures (verified on firmware 2.0.0). No LED channels in liquidctl. Animated GIFs are not supported on firmware 2.x |
| NZXT Kraken X53/X63/X73, Z53/Z63/Z73 | Pump (and fan on Z), in-cooler curves, `external` lighting |
| NZXT 2023 RGB Controller | Lighting only (`led1`–`led3`, `sync`); it has no fan control |
| NZXT Smart Device V2 / RGB & Fan Controller | Fixed fan duties (ThermalHub runs the curves), lighting |
| Corsair Commander Pro | Fixed duties; its rpm-based device curves are not used |

liquidctl and the kernel's `nzxt-kraken3` driver can both be present; ThermalHub talks to the
device directly and leaves the kernel's hwmon entries alone.

## Motherboard fans (hwmon)

Needs the board's Super I/O driver. `thermalhub-setup` tries `nct6775`, `nct6683`, `it87`,
`f71882fg` and `w83627ehf`, then `sensors-detect --auto`.

* **ACPI conflict** (common on Gigabyte/ITE): the firmware reserves the chip. Setup detects it;
  `sudo thermalhub-setup --acpi-lax` adds `acpi_enforce_resources=lax` (reboot required).
  Understand the trade-off before enabling it.
* **Newer ITE chips** may need the out-of-tree `it87` driver
  ([frankcrawford/it87](https://github.com/frankcrawford/it87)).
* **Nuvoton NCT6687D** (many MSI boards, e.g. MPG Z490 Gaming Plus): the kernel's `nct6683` driver
  loads and shows fan speeds, but its `pwmN` files are read-only and have no `pwmN_enable`, so the
  headers appear read-only. Fan control needs the out-of-tree `nct6687d` driver
  ([Fred78290/nct6687d](https://github.com/Fred78290/nct6687d)).

### Out-of-tree drivers

`sudo thermalhub-setup --fan-driver=nct6687d` (or `=it87`) builds the driver with DKMS. It:

1. prints what it is about to do and asks first (`--yes` skips the question);
2. installs `dkms`, `git` and the kernel headers;
3. downloads one pinned upstream commit, checked by its hash, never the latest code;
4. builds and installs it with DKMS, which rebuilds it after kernel updates;
5. for nct6687d, blacklists the kernel's `nct6683` (only one of the two can own the chip);
6. loads the new driver and loads it at every boot.

If the build fails nothing is changed. With **Secure Boot** on, the kernel refuses the module until
the DKMS signing key is enrolled once: `sudo mokutil --import /var/lib/shim-signed/mok/MOK.der`,
reboot, choose *Enroll MOK* and enter the password you chose.

With nct6687d, ThermalHub also uses the driver's **fan-control watchdog**: while it controls a
header it renews a lease from its main loop (30 s, or four poll intervals if longer). If ThermalHub
stops responding without exiting, the driver hands those fans back to the BIOS by itself; the
systemd stop hook only covers a process that exits. When ThermalHub responds again it takes them
back. The Setup list shows **Kernel safety net** when it is active.

These drivers run inside the kernel and write to the fan controller directly: a bug can freeze the
PC, and a wrong board match can set wrong fan speeds until the next reboot. Undo at any time with
`sudo thermalhub-setup --remove-fan-driver`, which removes the module and the blacklist and goes
back to the kernel's driver. Removing ThermalHub (package or `uninstall.sh`) removes it too.
* Headers without `pwmN_enable` are shown read-only.
* `pwmN` ↔ `fanN` pairing is assumed, which is true for nct67xx and amdgpu.

## GPUs

* **AMD** (amdgpu): `pwm1` via hwmon. Newer generations (RDNA3 and later) expose fan control
  through a different driver interface and may appear read-only.
* **NVIDIA**: readings always; fan control only with `sudo thermalhub-setup --nvidia-control`,
  which runs the service as root because NVML requires it.

## Lighting (OpenRGB)

OpenRGB 0.9 or newer with the SDK server. Setup switches off OpenRGB's NZXT detectors and
ThermalHub hides devices matching `openrgb.exclude`, so liquidctl and OpenRGB never drive the same
controller.

* **OpenRGB 1.1 crashes when a Genesis Xenon 200 mouse is written to** (Flathub build, seen on
  Linux Mint 22.3). Its server restarts by itself, but every restore of the mouse's lighting crashed
  it again. Add `Genesis` under **Settings → OpenRGB → Hide**. Should any device do this,
  ThermalHub notices after two crashes in a row and pauses its automatic OpenRGB writes (restoring
  lighting, temperature colours), says so in the Setup list, and resumes when the OpenRGB settings
  change.

### Music- and screen-reactive lighting

ThermalHub sets lighting to colours, effects the device stores, and temperature colours. For
lighting that follows music or the screen, use the
[OpenRGB Effects plugin](https://openrgb.org/plugin_effects.html) next to it. Its audio effects
are AudioParty, AudioSine, AudioStar, AudioSync, AudioVisualizer and SwirlCirclesAudio, and
Ambient follows the screen. They work on devices that have a *Direct* mode.

1. **Install the plugin** for the same OpenRGB build. With OpenRGB from Flathub (what
   `thermalhub-setup` installs): `flatpak install flathub org.openrgb.OpenRGB.Plugin.Effects`.
   With another OpenRGB, use that build's package from the plugin page; its `.so` files are made
   for the AppImage.
2. **Let OpenRGB hear your audio** (Flathub build only; it has no audio access by default):
   `flatpak override --user --socket=pulseaudio org.openrgb.OpenRGB`. This works on PipeWire
   systems too.
3. **Give the devices to the plugin.** In ThermalHub, **Settings → OpenRGB → Hide**, add the
   device's name as the Other RGB card shows it, for example `MS-7C75` for an MSI MPG Z490
   Gaming Plus. ThermalHub then never writes to it: not on reconnect, not from **All
   lighting**, not for temperature colours. The match is part of the name or vendor, so
   `Kingston` hides every Kingston device. Leave a device visible in one program only.
4. **Run the effect.** Open OpenRGB normally (`flatpak run org.openrgb.OpenRGB`). It connects to
   the server ThermalHub uses, so the Effects tab sees the same devices. Add an effect, tick the
   hidden devices (and their zones) in its device list, and start it. Effects run while that
   OpenRGB window or its tray icon is open; `--startminimized` starts it in the tray.
5. **Pick the audio device.** In the effect's settings choose *Monitor of* your speakers or
   headphones, which is a copy of what is playing. A microphone hears the room, not the music.

Which effect: **AudioSync** colours a whole device with the music and works on any of them.
**AudioVisualizer** draws a spectrum picture and gives each LED the colour at its place in it;
on a motherboard whose LEDs are single spots with nothing on its strip headers, they all landed
in the dark background and stayed off. The effect's preview moving does not mean the LEDs are.

Checked on an MSI MPG Z490 Gaming Plus with OpenRGB 1.1 and the Effects plugin 1.1 from Flathub,
on PipeWire: AudioSync follows music from Spotify; AudioVisualizer left the board dark. Don't tick
a Genesis Xenon 200 mouse: OpenRGB 1.1 crashes when it is written to.

To give a device back to ThermalHub, stop the effect, remove the name from **Hide** and apply a
setting from the **Other RGB** card.
