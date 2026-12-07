# Hardware notes

ThermalHub has been developed with an **NZXT Kraken 2023** and an **NZXT 2023 RGB Controller**
on Linux Mint 22. Everything else is supported through generic interfaces and is tested with
simulated devices; reports of real hardware are very welcome
([Hardware support issue](https://github.com/codeaiforge/thermal-hub/issues/new?template=hardware_support.yml)).

## AIO coolers and controllers (liquidctl)

Any device liquidctl 1.16 supports is detected; speed and lighting channels come from its driver.

| Device | Notes |
|---|---|
| NZXT Kraken 2023 / Elite | Pump 20–100 %, fan header 0–100 %, in-cooler curves, LCD brightness/rotation/liquid screen. No LED channels in liquidctl. Static images and GIFs are not supported on firmware 2.x |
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
