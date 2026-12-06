"""The parts of openrgb.utils that ThermalHub uses."""

from dataclasses import dataclass, field
from enum import IntEnum, IntFlag


class ModeFlags(IntFlag):
    HAS_SPEED = 1 << 0
    HAS_BRIGHTNESS = 1 << 4
    HAS_PER_LED_COLOR = 1 << 5
    HAS_MODE_SPECIFIC_COLOR = 1 << 6


class ModeColors(IntEnum):
    NONE = 0
    PER_LED = 1
    MODE_SPECIFIC = 2


class DeviceType(IntEnum):
    MOTHERBOARD = 0
    DRAM = 1


@dataclass
class RGBColor:
    red: int
    green: int
    blue: int


@dataclass
class ModeData:
    name: str
    flags: ModeFlags
    colors_min: int | None = None
    colors_max: int | None = None
    speed_min: int | None = None
    speed_max: int | None = None
    speed: int | None = None
    colors: list = field(default_factory=list)
