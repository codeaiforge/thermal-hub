"""Minimal stand-in for openrgb-python: a motherboard, a RAM kit and an NZXT device."""

from . import utils
from .utils import DeviceType, ModeData
from .utils import ModeFlags as F

LOG = []


class _Meta:
    def __init__(self, vendor, location, serial):
        self.vendor, self.location, self.serial = vendor, location, serial


class Zone:
    def __init__(self, dev, name):
        self.dev, self.name = dev, name
        self.colors = [utils.RGBColor(0, 0, 0)] * 30

    def set_color(self, color):
        LOG.append(("zone", self.dev, self.name, (color.red, color.green, color.blue)))
        self.colors = [color] * len(self.colors)


class Device:
    def __init__(self, name, typ, vendor, location="", serial=""):
        self.name, self.type, self.metadata, self.active_mode = name, typ, _Meta(vendor, location, serial), 0
        self.modes = [
            ModeData("Direct", F.HAS_PER_LED_COLOR),
            ModeData("Static", F.HAS_MODE_SPECIFIC_COLOR, 1, 1),
            ModeData("Breathing", F.HAS_SPEED | F.HAS_MODE_SPECIFIC_COLOR, 1, 2, 0, 4, 0),
            ModeData("Rainbow", F.HAS_SPEED, speed_min=0, speed_max=4, speed=0),
            ModeData("Off", F(0)),
        ]
        self.zones = [
            Zone(name, z) for z in (("Aura Mainboard", "Aura Addressable 1") if typ == DeviceType.MOTHERBOARD else ("DRAM",))
        ]

    def set_mode(self, mode):
        LOG.append(("mode", self.name, mode.name, [(c.red, c.green, c.blue) for c in mode.colors or []], mode.speed))
        self.modes[[m.name for m in self.modes].index(mode.name)].colors = list(mode.colors or [])
        self.active_mode = [m.name for m in self.modes].index(mode.name)

    def set_color(self, color):
        LOG.append(("color", self.name, (color.red, color.green, color.blue)))
        for z in self.zones:
            z.colors = [color] * len(z.colors)


class OpenRGBClient:
    def __init__(self, host, port, name):
        self.devices = [
            Device("ASUS ROG STRIX Z490-E", DeviceType.MOTHERBOARD, "ASUS", "HID: /dev/hidraw3", "A0202105210B"),
            Device("Kingston Fury DDR4", DeviceType.DRAM, "Kingston", "I2C: /dev/i2c-3, address 0x58"),
            Device("Genesis Xenon 200", DeviceType.DRAM, "Genesis", "HID: /dev/hidraw5"),
            Device("Genesis Xenon 200", DeviceType.DRAM, "Genesis", "HID: /dev/hidraw6"),
            Device("NZXT Kraken 2023", DeviceType.MOTHERBOARD, "NZXT"),
        ]

    def update(self):  # re-reads the server's device list; tests swap in what it should return
        pass

    def disconnect(self):
        pass


__all__ = ["OpenRGBClient", "utils"]
