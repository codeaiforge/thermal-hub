"""Shared fixtures: a fake /sys/class/hwmon tree and a Controller wired to fake devices."""

import copy
import os

import pytest


def _w(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(f"{value}\n")


@pytest.fixture
def hwmon(tmp_path, monkeypatch):
    """coretemp (CPU), nct6798 (3 headers, #3 without manual mode), amdgpu, and an NZXT chip."""
    root = tmp_path / "hwmon"
    h0, h1, h2, h3 = (str(root / f"hwmon{i}") for i in range(4))
    _w(f"{h0}/name", "coretemp")
    _w(f"{h0}/temp1_input", 52000)
    _w(f"{h0}/temp1_label", "Package id 0")
    _w(f"{h1}/name", "nct6798")
    for n in (1, 2, 3):
        _w(f"{h1}/pwm{n}", 120)
        _w(f"{h1}/fan{n}_input", 700 + 50 * n)
        if n != 3:
            _w(f"{h1}/pwm{n}_enable", 5)
    _w(f"{h1}/temp1_input", 33000)
    _w(f"{h1}/temp1_label", "SYSTIN")
    _w(f"{h2}/name", "amdgpu")
    _w(f"{h2}/pwm1", 90)
    _w(f"{h2}/pwm1_enable", 2)
    _w(f"{h2}/fan1_input", 1100)
    _w(f"{h2}/temp1_input", 48000)
    _w(f"{h2}/temp1_label", "edge")
    _w(f"{h3}/name", "nzxtkraken3")
    _w(f"{h3}/pwm1", 200)
    _w(f"{h3}/pwm1_enable", 1)
    monkeypatch.setenv("THERMALHUB_HWMON", str(root))
    return {"root": root, "nct": h1, "amd": h2}


def read(path):
    with open(path) as f:
        return f.read().strip()


@pytest.fixture
def cfg(tmp_path):
    from thermalhub.__main__ import DEFAULT_CONFIG

    c = copy.deepcopy(DEFAULT_CONFIG)
    c.update(
        token="test-token-0123456789",
        state_file=str(tmp_path / "state" / "state.json"),
        settings_file=str(tmp_path / "state" / "settings.json"),
        config_file=None,
    )
    c["_base"] = copy.deepcopy(c)
    return c


@pytest.fixture
def make_controller(hwmon, cfg):
    import liquidctl

    from thermalhub.controller import Controller

    def make(with_lc=True):
        ctl = Controller(cfg, liquidctl.find_liquidctl_devices, with_lc=with_lc)
        ctl.grace_until = float("-inf")  # tests start past the startup grace (#32)
        ctl.start_static()
        if with_lc:
            ctl.connect_lc()
        return ctl

    return make
