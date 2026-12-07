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
| NZXT 2023 RGB Controller | liquidctl | 0.1.0 | Detected, lighting channels `led1`–`led3` and `sync` listed |
| MSI MPG Z490 Gaming Plus (Nuvoton NCT6687D) | hwmon, `nct6683` | 0.1.1 | Detected, fan speeds read; headers correctly read-only (needs the out-of-tree `nct6687d` driver for control) |
| MSI Mystic Light (same board) | OpenRGB 1.1 Flatpak | 0.1.0 | Detected through the SDK server |
| GeForce GTX 1060 6GB (driver 580) | NVML, `--nvidia-control` | 0.1.1 | Floor (25 %), Fixed duty reached, handed back to the driver on clean stop and after `kill -9` |

All on Linux Mint 22.3, kernel 6.8. The 13 checks are in the 0.1.1 release notes. 0.3.0 also
checked HTTPS through the installer and power-profile preset rules inside the service on this PC.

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
* **Newer ITE chips** may need the out-of-tree `it87` driver.
* **Nuvoton NCT6687D** (many MSI boards, e.g. MPG Z490 Gaming Plus): the kernel's `nct6683` driver
  loads and shows fan speeds, but its `pwmN` files are read-only and have no `pwmN_enable`, so the
  headers appear read-only. Fan control needs the out-of-tree `nct6687d` driver, which ThermalHub
  does not install.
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
