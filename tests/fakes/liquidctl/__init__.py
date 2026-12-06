"""Minimal stand-in for liquidctl used by the test suite (no USB access)."""

CALLS = []


class KrakenZ3:
    description = "NZXT Kraken 2023"
    lcd_resolution = (240, 240)

    def __init__(self):
        self._speed_channels = {"pump": ([1, 1, 0], 20, 100), "fan": ([2, 1, 1], 0, 100)}
        self._color_channels = {}

    def connect(self, **_):
        pass

    def disconnect(self, **_):
        pass

    def initialize(self, **_):
        return [("Firmware version", "2.1.0", "")]

    def get_status(self, **_):
        return [
            ("Liquid temperature", 31.5, "°C"),
            ("Pump speed", 2100, "rpm"),
            ("Pump duty", 75, "%"),
            ("Fan speed", 900, "rpm"),
            ("Fan duty", 45, "%"),
        ]

    def set_fixed_speed(self, channel, duty, **_):
        CALLS.append(("fixed", channel, duty))

    def set_speed_profile(self, channel, profile, **_):
        CALLS.append(("profile", channel, list(profile)))

    def set_screen(self, channel, mode, value, **_):
        CALLS.append(("screen", mode, value))


class Nzxt2023RgbController:
    description = "NZXT 2023 RGB Controller"
    _COLOR_MODES = {
        "off": (0, 0, 0, 0, 0),
        "fixed": (0, 0, 0, 1, 1),
        "super-fixed": (0, 0, 0, 1, 40),
        "covering-marquee": (4, 0, 0, 1, 8),
        "spectrum-wave": (2, 0, 0, 0, 0),
        "alternating": (5, 1, 0, 2, 2),
    }
    _SPEED_VALUES = {"off": 1, "fixed": 1, "super-fixed": 1, "spectrum-wave": 1, "alternating": 1}

    def __init__(self):
        self._speed_channels = {}
        self._color_channels = {"led1": 1, "led2": 2, "led3": 4, "sync": 7}

    def connect(self, **_):
        pass

    def disconnect(self, **_):
        pass

    def initialize(self, **_):
        return [("Firmware version", "1.5.0", "")]

    def get_status(self, **_):
        return [("ARGB Channels: 3", "", "")]

    def set_color(self, channel, mode, colors, speed="normal", direction="forward", **_):
        CALLS.append(("color", channel, mode, colors, speed, direction))


def find_liquidctl_devices(**_):
    return [KrakenZ3(), Nzxt2023RgbController()]
