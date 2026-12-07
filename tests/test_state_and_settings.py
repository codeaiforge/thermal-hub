"""Persistence, migration from nzxt-bridge, dashboard settings and presets."""

import pytest

from thermalhub.controller import migrate_v1
from thermalhub.settings import validate
from thermalhub.util import ApiError


def test_migrate_v1():
    st = migrate_v1(
        {
            "speed": {
                "k": {
                    "pump": {"mode": "liquid", "points": [[20, 60], [50, 100]]},
                    "fan": {"mode": "cpu", "points": [[40, 30], [80, 100]]},
                }
            },
            "presets": {"Q": {"speed": {"k": {"fan": {"mode": "fixed", "duty": 40}}}}},
        }
    )
    assert st["channels"]["lc:k:pump"]["mode"] == "hardware"
    assert st["channels"]["lc:k:fan"] == {"mode": "curve", "source": "cpu", "points": [[40, 30], [80, 100]]}
    assert st["presets"]["Q"]["channels"]["lc:k:fan"] == {"mode": "fixed", "duty": 40}


@pytest.mark.parametrize(
    "patch",
    [
        {"pump_min_duty": 10},
        {"bind": "1.2.3.4"},
        {"token": "x"},
        {"openrgb": {"host": "bad host;rm"}},
        {"poll_interval": 0.1},
        {"cpu_sensor": "nope"},
        {"alert_webhook": "file:///etc/passwd"},
        {"alert_webhook": "https://x y"},
    ],
)
def test_settings_rejected(patch, cfg):
    with pytest.raises(ApiError):
        validate(patch, cfg, ["coretemp"])


def test_fallback_curve_clamped_to_floor(cfg):
    clean = validate({"fallback_curves": {"pump": [[20, 30], [50, 100]]}}, cfg, [])
    assert clean["fallback_curves"]["pump"] == [[20, 60], [50, 100]]


def test_floor_change_applies_live(make_controller, hwmon):
    from conftest import read

    ctl = make_controller()
    ctl.set_channel({"id": "hw:nct6798.hwmon1:pwm1", "mode": "fixed", "duty": 22})
    ctl.update_settings({"case_fan_min_duty": 35})
    assert read(f"{hwmon['nct']}/pwm1") == str(round(35 * 2.55))


def test_backend_off_hands_back(make_controller, hwmon):
    from conftest import read

    ctl = make_controller()
    ctl.set_channel({"id": "hw:nct6798.hwmon1:pwm1", "mode": "fixed", "duty": 40})
    ctl.update_settings({"hwmon": False})
    assert read(f"{hwmon['nct']}/pwm1_enable") == "5"
    ctl.update_settings({"hwmon": True})
    assert read(f"{hwmon['nct']}/pwm1_enable") == "1", "saved fixed setting comes back"


def test_token_rotation_and_reset(make_controller, cfg):
    ctl = make_controller()
    old = cfg["token"]
    new = ctl.rotate_token()["token"]
    assert new != old and cfg["token"] == new
    ctl.update_settings({"fan_min_duty": 30})
    ctl.reset_settings()
    assert cfg["fan_min_duty"] == 20 and cfg["token"] == new


def test_presets_roundtrip(make_controller):
    ctl = make_controller()
    ctl.set_channel({"id": "hw:nct6798.hwmon1:pwm2", "mode": "fixed", "duty": 50})
    ctl.save_preset({"name": "Quiet"})
    ctl.set_channel({"id": "hw:nct6798.hwmon1:pwm2", "mode": "auto"})
    res = ctl.apply_preset({"name": "Quiet"})
    assert res["errors"] == [] and ctl.state["channels"]["hw:nct6798.hwmon1:pwm2"]["duty"] == 50


def test_openrgb_hides_nzxt_and_applies(make_controller):
    import openrgb

    ctl = make_controller()
    ctl.orgb.ensure()
    names = [d["name"] for d in ctl.orgb.describe()["devices"]]
    assert names == ["ASUS ROG STRIX Z490-E", "Kingston Fury DDR4", "Genesis Xenon 200", "Genesis Xenon 200"]
    ctl.set_openrgb({"device": "ASUS ROG STRIX Z490-E@A0202105210B", "mode": "Breathing", "colors": ["#ff0000"], "speed": 50})
    assert openrgb.LOG[-1] == ("mode", "ASUS ROG STRIX Z490-E", "Breathing", [(255, 0, 0)], 2)
    with pytest.raises(ApiError):
        ctl.set_openrgb({"device": "2:NZXT Kraken 2023", "mode": "Static", "colors": ["#ff0000"]})


def test_openrgb_first_try_right_after_boot(monkeypatch):
    import time

    from thermalhub.orgb import OrgbBackend

    monkeypatch.setattr(time, "monotonic", lambda: 12.0)  # 12 s after boot, less than RETRY
    b = OrgbBackend({"enabled": True})
    assert b.ensure() and b.client is not None


def test_hardware_report_is_paste_ready_and_has_no_token(hwmon, cfg, capsys):
    import liquidctl

    from thermalhub.diagnose import report

    report(liquidctl.find_liquidctl_devices, cfg)
    out = capsys.readouterr().out
    assert out.startswith("**ThermalHub ") and "| liquidctl |" in out
    assert "```text" in out and "NZXT Kraken 2023" in out
    assert cfg["token"] not in out


def test_openrgb_ids_survive_reorder_and_old_ids_are_rekeyed(make_controller):
    ctl = make_controller()
    ctl.orgb.ensure()
    assert [d["id"] for d in ctl.orgb.describe()["devices"]] == [
        "ASUS ROG STRIX Z490-E@A0202105210B",  # serial
        "Kingston Fury DDR4@I2C: /dev/i2c-3, address 0x58",  # stable location
        "Genesis Xenon 200",  # /dev/hidrawN changes between boots: name only, numbered when repeated
        "Genesis Xenon 200#2",
    ]
    # 0.1.x saved list positions; they are re-keyed to stable ids on connect, presets included
    ctl.state["openrgb"] = {"1:Kingston Fury DDR4": {"mode": "Static", "colors": ["#00ff00"], "speed": None}}
    ctl.state["presets"]["p"] = {"openrgb": {"0:ASUS ROG STRIX Z490-E": {"mode": "Rainbow", "colors": [], "speed": 0}}}
    ctl._apply_openrgb()
    assert list(ctl.state["openrgb"]) == ["Kingston Fury DDR4@I2C: /dev/i2c-3, address 0x58"]
    assert list(ctl.state["presets"]["p"]["openrgb"]) == ["ASUS ROG STRIX Z490-E@A0202105210B"]
    # a hotplug that reorders the list no longer moves settings to another device
    ctl.orgb.client.devices.reverse()
    assert ctl.orgb.find("Kingston Fury DDR4@I2C: /dev/i2c-3, address 0x58").name == "Kingston Fury DDR4"


def test_schedule_applies_presets_on_time_and_power_profile(make_controller, monkeypatch):
    import time

    ctl = make_controller()
    nct = "hw:nct6798.hwmon1:pwm1"
    ctl.set_channel({"id": nct, "mode": "fixed", "duty": 30})
    ctl.save_preset({"name": "Quiet"})
    ctl.set_channel({"id": nct, "mode": "fixed", "duty": 90})
    ctl.save_preset({"name": "Loud"})
    with pytest.raises(ApiError):
        ctl.set_schedule({"rules": [{"at": "25:00", "preset": "Quiet"}]})
    with pytest.raises(ApiError):
        ctl.set_schedule({"rules": [{"at": "22:00", "preset": "nope"}]})
    ctl.set_schedule({"rules": [{"at": "22:00", "preset": "Quiet"}, {"profile": "performance", "preset": "Loud"}]})

    profile = ["balanced"]
    monkeypatch.setattr(ctl, "_read_power_profile", lambda: profile[0])
    at = lambda hm: time.strptime(f"2026-12-07 {hm}", "%Y-%m-%d %H:%M")  # noqa: E731
    ctl._run_schedule(at("22:00"))  # first look after start: nothing fires, not even the 22:00 rule
    assert ctl.state["channels"][nct]["duty"] == 90
    ctl._run_schedule(at("21:59"))
    ctl._run_schedule(at("22:00"))  # the time is reached
    assert ctl.state["channels"][nct]["duty"] == 30
    profile[0] = "performance"
    ctl.power_checked = float("-inf")
    ctl._run_schedule(at("22:01"))  # the profile changes
    assert ctl.state["channels"][nct]["duty"] == 90
    ctl.delete_preset("Loud")
    assert ctl.state["schedule"] == [{"at": "22:00", "preset": "Quiet"}]
