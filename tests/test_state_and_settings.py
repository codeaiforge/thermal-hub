"""Persistence, migration from nzxt-bridge, dashboard settings and presets."""

import time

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


def test_openrgb_shows_current_colours(make_controller):
    ctl = make_controller()
    ctl.orgb.ensure()
    mb = "ASUS ROG STRIX Z490-E@A0202105210B"
    ctl.set_openrgb({"device": mb, "mode": "Direct", "colors": ["#ff0000"], "zones": {"Aura Addressable 1": "#00ff00"}})
    ctl.orgb.refresh()
    live = {d["name"]: d for d in ctl.orgb.describe()["live"]}
    assert [(z["name"], z["colors"]) for z in live["ASUS ROG STRIX Z490-E"]["zones"]] == [
        ("Aura Mainboard", ["#ff0000"] * 12),  # a 30-LED zone is sampled to 12
        ("Aura Addressable 1", ["#00ff00"] * 12),
    ]
    assert live["NZXT Kraken 2023"]["hidden"] and not live["Kingston Fury DDR4"]["hidden"]
    ctl.set_openrgb({"device": "Kingston Fury DDR4@I2C: /dev/i2c-3, address 0x58", "mode": "Breathing", "colors": ["#0000ff"]})
    assert ctl.orgb.describe()["live"][1]["zones"] == [{"name": "Breathing", "colors": ["#0000ff"]}]
    ctl.set_openrgb({"device": "Kingston Fury DDR4@I2C: /dev/i2c-3, address 0x58", "mode": "Rainbow"})
    assert "can't be read back" in ctl.orgb.describe()["live"][1]["note"]


def test_openrgb_devices_found_after_connecting_get_their_settings(make_controller, monkeypatch):
    import openrgb

    from thermalhub import orgb

    ctl = make_controller()
    ctl.orgb.ensure()
    later = ctl.orgb.client.devices
    ctl.orgb.client.devices, ctl.orgb.count = [], 0  # connected while OpenRGB was still detecting
    ctl.state["openrgb"] = {"Kingston Fury DDR4@I2C: /dev/i2c-3, address 0x58": {"mode": "Static", "colors": ["#00ff00"]}}
    clock = [1000.0]
    monkeypatch.setattr(orgb.time, "monotonic", lambda: clock[0])
    ctl.orgb.last_try = 0
    ctl.orgb.client.update = lambda: setattr(ctl.orgb.client, "devices", later)  # detection done
    openrgb.LOG.clear()
    assert ctl.orgb.ensure() is True
    ctl._apply_openrgb()
    assert ("mode", "Kingston Fury DDR4", "Static", [(0, 255, 0)], None) in openrgb.LOG
    clock[0] += 5
    assert ctl.orgb.ensure() is False  # at most every RETRY s


def test_openrgb_crashing_after_each_restore_pauses_automatic_writes(make_controller, monkeypatch):
    from thermalhub import orgb

    ctl = make_controller()
    o = ctl.orgb
    clock = [1000.0]
    monkeypatch.setattr(orgb.time, "monotonic", lambda: clock[0])
    o.last_try = float("-inf")
    o.ensure()  # connected
    for _ in range(2):  # restore, then the server dies 20 s later (as a Genesis Xenon 200 makes it)
        o.restored()
        clock[0] += 20
        o.drop(OSError("SDK server did not respond to previous request"))
        o.last_try = float("-inf")
        assert o.ensure() is True
    assert o.paused
    mobo = next(c for c in ctl.setup_checks() if c["id"] == "openrgb")
    assert mobo["status"] == "warn" and "Hide" in mobo["detail"]

    calls = []
    monkeypatch.setattr(o, "apply", lambda *a: calls.append(a))
    ctl.state["openrgb"] = {"x": {"mode": "temperature", "source": "cpu", "colors": ["#000000", "#ffffff"], "range": [0, 1]}}
    ctl.src_values["cpu"] = 50
    ctl._run_lighting()
    assert calls == []  # no temperature colours either

    o.crashes, o.restored_at = 1, clock[0]  # a restore that survives the window clears the count
    clock[0] += 31
    o.last_try = float("-inf")
    o.ensure()
    assert o.crashes == 0 and not o.paused


def test_openrgb_first_try_right_after_boot(monkeypatch):
    import time

    from thermalhub.orgb import OrgbBackend

    monkeypatch.setattr(time, "monotonic", lambda: 5.0)  # 5 s after boot, less than RETRY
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


def test_mqtt_discovery_state_and_preset_select(make_controller, cfg):
    import json

    from paho.mqtt import client as fake

    from thermalhub.settings import editable_view

    cfg["mqtt"] = {
        "enabled": True,
        "host": "broker.lan",
        "port": 1883,
        "username": "ha",
        "password": "s3cret",
        "tls": False,
        "discovery_prefix": "homeassistant",
    }
    ctl = make_controller()
    nct = "hw:nct6798.hwmon1:pwm1"
    ctl.set_channel({"id": nct, "mode": "fixed", "duty": 40})
    ctl.save_preset({"name": "Quiet"})
    ctl.start_mqtt()
    c = fake.LAST[-1]
    assert c.target == ("broker.lan", 1883) and c.auth == ("ha", "s3cret") and c.will[1] == "offline"
    c.fake_connect()
    node = ctl.mqtt.node
    assert f"thermalhub/{node}/preset/set" in c.subscribed
    topics = {t: p for t, p, _ in c.published}
    assert topics[f"thermalhub/{node}/status"] == "online"
    cpu = json.loads(topics[f"homeassistant/sensor/{node}/temp-cpu/config"])
    assert cpu["device_class"] == "temperature" and cpu["state_topic"] == f"thermalhub/{node}/state"
    assert json.loads(topics[f"homeassistant/select/{node}/preset/config"])["options"] == ["Quiet"]
    ctl._check_stalls(now=0)
    ctl._record(now=1000)
    state = json.loads([p for t, p, _ in c.published if t.endswith("/state")][-1])
    assert state["temp:cpu"] == 52.0 and f"rpm:{nct}" in state and state["alerts"] == 0
    ctl.set_channel({"id": nct, "mode": "fixed", "duty": 90})
    c.fake_message(f"thermalhub/{node}/preset/set", "Quiet")  # Home Assistant picks the preset
    assert ctl.state["channels"][nct]["duty"] == 40 and ctl.last_preset == "Quiet"
    ctl.save_preset({"name": "Loud"})
    ctl._record(now=1010)  # the next sample re-announces the select with the new option
    sel = [p for t, p, _ in c.published if t == f"homeassistant/select/{node}/preset/config"][-1]
    assert json.loads(sel)["options"] == ["Loud", "Quiet"]
    assert editable_view(cfg)["mqtt"]["password"] == "********"  # never sent to the dashboard


def test_mqtt_settings_start_the_bridge_and_keep_the_password(make_controller):
    from paho.mqtt import client as fake

    ctl = make_controller()
    assert ctl.mqtt is None
    ctl.update_settings({"mqtt": {"enabled": True, "host": "broker.lan", "username": "ha", "password": "s3cret"}})
    assert ctl.mqtt and fake.LAST[-1].auth == ("ha", "s3cret")
    ctl.update_settings({"mqtt": {"port": 1884, "password": "********"}})  # the dashboard sends the mask back
    assert fake.LAST[-1].target == ("broker.lan", 1884) and fake.LAST[-1].auth == ("ha", "s3cret")
    with pytest.raises(ApiError):
        ctl.update_settings({"mqtt": {"host": "bad host;rm"}})
    ctl.update_settings({"mqtt": {"enabled": False}})
    assert ctl.mqtt is None


def test_lcd_picture_is_fitted_kept_and_resent(make_controller):
    import base64
    import io
    import os

    import liquidctl
    import pytest
    from PIL import Image

    from thermalhub.util import ApiError

    ctl = make_controller()
    dev = next(d for d in ctl.lc.devices.values() if d.lcd)

    def b64(im, fmt="PNG"):
        buf = io.BytesIO()
        im.save(buf, fmt)
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()

    liquidctl.CALLS.clear()
    assert ctl.set_lcd({"device": dev.key, "action": "image", "value": b64(Image.new("RGB", (800, 400), "red"))}) == {
        "screen": "image"
    }
    path = ctl._lcd_image(dev)
    assert Image.open(path).size == (240, 240) and ("screen", "static", ctl._lcd_sent(dev)) in liquidctl.CALLS
    assert ctl.lcd_preview(dev.key) == open(ctl._lcd_sent(dev), "rb").read()
    assert ctl.state["lcd"][dev.key]["screen"] == "image"

    liquidctl.CALLS.clear()
    ctl.set_lcd({"device": dev.key, "action": "orientation", "value": 90})
    assert [c[1] for c in liquidctl.CALLS] == ["orientation", "static"]  # the picture follows the rotation

    liquidctl.CALLS.clear()
    assert not ctl._restore_lcd(dev)  # after a reconnect: rotation before the picture
    assert [c[1] for c in liquidctl.CALLS][-2:] == ["orientation", "static"]

    liquidctl.CALLS.clear()
    ctl.set_lcd({"device": dev.key, "action": "tilt", "value": 20})
    sent = liquidctl.CALLS[-1][2]
    assert liquidctl.CALLS == [("screen", "static", sent)] and sent.endswith("-sent.png")
    assert Image.open(sent).getpixel((2, 2)) == (0, 0, 0)  # corner turned away
    with pytest.raises(ApiError):
        ctl.set_lcd({"device": dev.key, "action": "tilt", "value": 60})

    for bad in ("not base64!", base64.b64encode(b"hello").decode(), b64(Image.new("1", (5000, 5000)))):
        with pytest.raises(ApiError):
            ctl.set_lcd({"device": dev.key, "action": "image", "value": bad})
    ctl.set_lcd({"device": dev.key, "action": "screen", "value": "liquid"})
    assert ctl.state["lcd"][dev.key]["screen"] == "liquid" and os.path.exists(path)


def test_lcd_sensor_screens_carousel_and_release(make_controller):
    import liquidctl
    import pytest

    from thermalhub.util import ApiError

    ctl = make_controller()
    dev = next(d for d in ctl.lc.devices.values() if d.lcd)
    liquid = f"liquid:{dev.key}"
    with pytest.raises(ApiError, match="unknown sensor"):
        ctl.set_lcd({"device": dev.key, "action": "sensors", "value": {"pages": [["nope"]]}})
    with pytest.raises(ApiError, match="picture first"):
        ctl.set_lcd({"device": dev.key, "action": "sensors", "value": {"pages": [["image"]]}})

    liquidctl.CALLS.clear()
    pages = {"pages": [[liquid], ["cpu", liquid]], "seconds": 10}
    ctl.set_lcd({"device": dev.key, "action": "sensors", "value": pages})
    assert [c[1] for c in liquidctl.CALLS] == ["static"] and ctl.lcd_preview(dev.key)  # drawn at once

    liquidctl.CALLS.clear()
    page = int(time.time() // 10) % 2
    ctl._run_lcd(dev, now=page * 10 + 1)  # same page, same values: nothing sent
    assert liquidctl.CALLS == []
    ctl._run_lcd(dev, now=(1 - page) * 10 + 1)  # next page of the carousel
    assert [c[1] for c in liquidctl.CALLS] == ["static"]

    liquidctl.CALLS.clear()
    ctl.release(clean=True)  # numbers that stop updating would mislead
    assert ("screen", "liquid", None) in liquidctl.CALLS


def test_lcd_gauge_load_and_history_pages(make_controller):
    import liquidctl

    ctl = make_controller()
    dev = next(d for d in ctl.lc.devices.values() if d.lcd)
    for bad in (["gauge"], ["gauge", "nope"], ["history", "cpu", 5], ["history", "cpu"]):
        with pytest.raises(ApiError):
            ctl.set_lcd({"device": dev.key, "action": "sensors", "value": {"pages": [bad]}})
    for t in range(0, 600, 10):  # ten minutes of CPU history
        ctl.history.add(t, {"temp:cpu": 40 + t / 30})
    ctl.sysmon.data["cpu_total"] = 37.4
    ctl.set_lcd({"device": dev.key, "action": "screen", "value": "liquid"})  # sensors after it used to fail
    for page in (["gauge", "cpu"], ["load"], ["history", "cpu", 10]):
        liquidctl.CALLS.clear()
        ctl.set_lcd({"device": dev.key, "action": "sensors", "value": {"pages": [page], "seconds": 10}})
        assert [c[1] for c in liquidctl.CALLS] == ["static"]  # drawn and sent
        ctl._run_lcd(dev)
        assert len(liquidctl.CALLS) == 1  # nothing changed: not sent again
    draw, shown = ctl._lcd_page(["load"], (240, 240))
    assert shown[1][0] == ("CPU", 37, round(ctl.src_values["cpu"]))
    draw, shown = ctl._lcd_page(["history", "cpu", 10], (240, 240))
    assert shown[3][0] == 40.0 and len(shown[3]) <= 60 and draw().size == (240, 240)


def test_temperature_colours_sync_all_and_zones(make_controller):
    import liquidctl
    import openrgb

    ctl = make_controller()
    ctl.orgb.ensure()
    rgb = next(d for d in ctl.lc.devices.values() if "sync" in d.color_channels)
    temp = {"source": "cpu", "colors": ["#0000ff", "#ff0000"], "range": [40, 80]}
    with pytest.raises(ApiError, match="unknown sensor"):
        ctl.set_color({"device": rgb.key, "channel": "sync", "mode": "temperature", **temp, "source": "nope"})
    with pytest.raises(ApiError, match="range"):
        ctl.set_color({"device": rgb.key, "channel": "sync", "mode": "temperature", **temp, "range": [80, 40]})

    liquidctl.CALLS.clear()
    ctl.src_values["cpu"] = 60
    ctl.set_color({"device": rgb.key, "channel": "sync", "mode": "temperature", **temp})
    assert liquidctl.CALLS == [("color", "sync", "fixed", [[128, 0, 128]], "normal", "forward")]  # sent at once
    ctl._run_lighting()
    ctl.src_values["cpu"] = 60.3  # same whole degree: nothing sent
    ctl._run_lighting()
    assert len(liquidctl.CALLS) == 1
    ctl.src_values["cpu"] = 90
    ctl._run_lighting()
    assert liquidctl.CALLS[-1][3] == [[255, 0, 0]]

    # Sync all: every NZXT channel and every OpenRGB device, each keeping it as its own setting.
    openrgb.LOG.clear()
    r = ctl.sync_lighting({"mode": "static", "colors": ["#00ff00"]})
    assert r == {"devices": 5, "errors": []}
    assert ctl.state["color"][rgb.key] == {
        "sync": {"mode": "fixed", "colors": ["#00ff00"], "speed": "normal", "direction": "forward"}
    }
    assert ("mode", "Kingston Fury DDR4", "Direct", [], None) in openrgb.LOG
    ctl.sync_lighting({"mode": "off"})
    assert openrgb.LOG[-1][2] == "Off"
    openrgb.LOG.clear()
    ctl.sync_lighting({"mode": "temperature", **temp})
    assert {c["mode"] for c in ctl.state["openrgb"].values()} == {"temperature"}
    assert ("color", "Kingston Fury DDR4", (255, 0, 0)) in openrgb.LOG  # the CPU is at 90 °C
    ctl._apply_openrgb()  # a reconnect leaves temperature colours to the loop, which sends again
    assert ctl.orgb.connected

    # Zones: a colour each, on a per-LED mode.
    mb = "ASUS ROG STRIX Z490-E@A0202105210B"
    assert ctl.orgb.describe()["devices"][0]["zones"] == ["Aura Mainboard", "Aura Addressable 1"]
    openrgb.LOG.clear()
    ctl.set_openrgb({"device": mb, "mode": "Direct", "colors": ["#ffffff"], "zones": {"Aura Addressable 1": "#ff8000"}})
    assert ("zone", "ASUS ROG STRIX Z490-E", "Aura Addressable 1", (255, 128, 0)) in openrgb.LOG
    with pytest.raises(ApiError, match="zones"):
        ctl.set_openrgb({"device": mb, "mode": "Direct", "colors": [], "zones": {"x": "red"}})


def test_setup_points_a_read_only_nct6687_at_the_out_of_tree_driver(hwmon, make_controller, monkeypatch):
    import glob
    import os

    isdir = os.path.isdir
    monkeypatch.setattr(os.path, "isdir", lambda p: False if p == "/sys/module/nct6687" else isdir(p))  # not this PC's

    nct = hwmon["nct"]  # the in-kernel nct6683 shows an NCT6687D as "nct6687", with no pwmN_enable
    with open(f"{nct}/name", "w") as f:
        f.write("nct6687\n")
    for p in glob.glob(f"{nct}/pwm*_enable"):
        os.remove(p)
    ctl = make_controller()
    mobo = next(c for c in ctl.setup_checks() if c["id"] == "mobo")
    assert mobo["fix"] == "sudo thermalhub-setup --fan-driver=nct6687d"
    assert [c.label for c in ctl.channels().values() if getattr(c, "chip", "") == "nct6687"] == [
        "CPU Fan",
        "Pump Fan",
        "System Fan 1",
    ]


def test_alert_lighting_shows_a_problem_and_restores(make_controller, monkeypatch):
    import liquidctl
    import openrgb

    ctl = make_controller()
    ctl.orgb.ensure()
    rgb = next(d for d in ctl.lc.devices.values() if "sync" in d.color_channels)
    ctl.set_color({"device": rgb.key, "channel": "sync", "mode": "fixed", "colors": ["#00ff00"]})
    ctl.set_openrgb({"device": "Kingston Fury DDR4@I2C: /dev/i2c-3, address 0x58", "mode": "Static", "colors": ["#00ff00"]})
    ctl.alerts["x"] = {"kind": "stall", "message": "Fan stopped: test"}
    liquidctl.CALLS.clear()
    ctl._run_lighting()
    assert ctl.signal is None and liquidctl.CALLS == []  # off by default

    ctl.set_signal({"enabled": True, "flash": False})
    assert ctl.signal == "Fan stopped: test"
    assert liquidctl.CALLS[-1][:4] == ("color", "sync", "fixed", [[255, 45, 45]])
    assert openrgb.LOG[-1][-1] == (255, 45, 45)  # Kingston too
    n = len(liquidctl.CALLS)
    ctl._run_lighting()
    assert len(liquidctl.CALLS) == n  # steady colour: not re-sent

    ctl.set_signal({"flash": True})
    ctl._run_lighting()
    ctl._run_lighting()
    assert {c[3][0][0] for c in liquidctl.CALLS[n:]} == {255, 0}  # on, off

    del ctl.alerts["x"]
    ctl._run_lighting()
    assert ctl.signal is None
    assert liquidctl.CALLS[-1][:4] == ("color", "sync", "fixed", [[0, 255, 0]])  # its own lighting again
    assert openrgb.LOG[-1][2:4] == ("Static", [(0, 255, 0)])

    ctl.set_signal({"stall": False, "temp": {"source": "cpu", "above": 80}})
    ctl.src_values["cpu"] = 81
    ctl._run_lighting()
    assert "over 80 °C" in ctl.signal
    ctl.src_values["cpu"] = 78.5  # within 3 °C: still hot
    ctl._run_lighting()
    assert ctl.signal
    ctl.src_values["cpu"] = 76
    ctl._run_lighting()
    assert ctl.signal is None
    ctl.set_signal({"enabled": False, "test": True})
    assert ctl.signal == "Test"
    with pytest.raises(ApiError):
        ctl.set_signal({"color": "red"})


def test_broken_config_exits_78_not_a_restart_loop(tmp_path):
    import os
    import subprocess
    import sys

    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}  # CI doesn't install the package

    def check(text):
        p = tmp_path / "config.json"
        p.write_text(text)
        run = [sys.executable, "-m", "thermalhub", "--config", str(p), "--check-config"]
        return subprocess.run(run, capture_output=True, text=True, env=env)

    ok = check('{"token": "0123456789abcdef", "state_file": "%s"}' % (tmp_path / "state.json"))
    assert ok.returncode == 0, ok.stderr
    for bad in ('{"token": "0123456789abcdef",}', "[]", '{"token": "short"}', '{"token": "0123456789abcdef", "port": "x"}'):
        r = check(bad)
        assert r.returncode == 78, (bad, r.stderr)
        assert "config.json" in r.stderr
    ok = check('{"config_version": 1, "token": "0123456789abcdef", "state_file": "%s"}' % (tmp_path / "state.json"))
    assert ok.returncode == 0, ok.stderr
    for bad in ('{"config_version": 2, "token": "0123456789abcdef"}', '{"config_version": "1", "token": "0123456789abcdef"}'):
        r = check(bad)
        assert r.returncode == 78, (bad, r.stderr)
    assert "newer ThermalHub" in check('{"config_version": 2, "token": "0123456789abcdef"}').stderr


def test_state_file_version_keeps_the_old_file(make_controller, cfg):
    """#47: a state file from before versions is read, marked, and kept beside the new one once."""
    import json
    import os

    path = cfg["state_file"]
    os.makedirs(os.path.dirname(path))
    with open(path, "w") as f:
        json.dump({"speed": {"k": {"fan": {"mode": "fixed", "duty": 40}}}}, f)
    ctl = make_controller(with_lc=False)
    assert ctl.state["version"] == 2 and "lc:k:fan" in ctl.state["channels"]
    assert json.load(open(path + ".v1")) == {"speed": {"k": {"fan": {"mode": "fixed", "duty": 40}}}}
    ctl.save()
    os.remove(path + ".v1")
    make_controller(with_lc=False)
    assert not os.path.exists(path + ".v1")  # same version: nothing copied


def test_sd_notify_pings_systemd(tmp_path, monkeypatch):
    import socket

    from thermalhub.util import sd_notify

    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    sd_notify("WATCHDOG=1")  # not under systemd: nothing happens
    path = str(tmp_path / "notify")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.bind(path)
        monkeypatch.setenv("NOTIFY_SOCKET", path)
        sd_notify("WATCHDOG=1")
        assert s.recv(64) == b"WATCHDOG=1"


def test_setup_says_who_can_open_the_dashboard(make_controller, cfg):
    """#34: plain HTTP on the network is a warning with the fix; this PC only and HTTPS are fine."""
    ctl = make_controller(with_lc=False)

    def access():
        return next(c for c in ctl.setup_checks() if c["id"] == "access")

    cfg.update(bind="0.0.0.0", tls_cert="", tls_key="")
    a = access()
    assert a["status"] == "warn" and a["fix"].endswith("--network")
    cfg.update(tls_cert="/etc/thermalhub/tls.crt", tls_key="/etc/thermalhub/tls.key")
    assert access()["status"] == "info" and "HTTPS" in access()["title"]
    cfg.update(bind="127.0.0.1", tls_cert="", tls_key="")
    assert access()["title"] == "Dashboard on this PC only"


def test_virtual_sensors(make_controller, hwmon):
    """#37: difference and offset sensors, usable like any sensor, kept, and not removable in use."""
    import pytest

    from thermalhub.util import ApiError

    ctl = make_controller(with_lc=False)
    real = {s["id"]: s["value"] for s in ctl.sources()}
    sys_t = next(i for i in real if i.startswith("hwt:nct"))  # SYSTIN 33 °C
    out = ctl.set_virtual(
        {"sensors": [
            {"name": "CPU over case", "kind": "diff", "a": "cpu", "b": sys_t},
            {"name": "CPU reads high", "kind": "offset", "a": "cpu", "n": -3},
        ]}
    )  # fmt: skip
    assert [v["id"] for v in out] == ["virt:1", "virt:2"]
    vals = {s["id"]: s for s in ctl.sources()}
    assert vals["virt:1"]["value"] == pytest.approx(real["cpu"] - real[sys_t])
    assert vals["virt:2"]["value"] == pytest.approx(real["cpu"] - 3)
    assert vals["virt:1"]["kind"] == "virtual" and vals["virt:1"]["label"] == "CPU over case"

    # a curve can follow it; then it can't be removed
    ctl.set_channel({"id": "hw:nct6798.hwmon1:pwm1", "mode": "curve", "source": "max:virt:2|cpu", "points": [[5, 30], [80, 100]]})
    with pytest.raises(ApiError) as e:
        ctl.set_virtual({"sensors": [out[0]]})
    assert e.value.code == 409
    ctl.set_virtual({"sensors": out})  # unchanged list is fine; ids kept
    assert [v["id"] for v in ctl.state["virtual"]] == ["virt:1", "virt:2"]

    for bad in (
        {"name": "x", "kind": "diff", "a": "cpu", "b": "cpu"},
        {"name": "x", "kind": "diff", "a": "cpu", "b": "virt:2"},  # only real sensors
        {"name": "x", "kind": "offset", "a": "cpu", "n": 40},
        {"name": "", "kind": "offset", "a": "cpu", "n": 1},
    ):
        with pytest.raises(ApiError):
            ctl.set_virtual({"sensors": [*out, bad]})


def test_difference_sensor_reads_signed_in_why(make_controller, hwmon):
    """A difference is written with a sign, so the dashboard converts it to °F as a difference."""
    ctl = make_controller(with_lc=False)
    sys_t = next(s["id"] for s in ctl.sources() if s["id"].startswith("hwt:nct"))
    ctl.set_virtual({"sensors": [{"name": "CPU over case", "kind": "diff", "a": "cpu", "b": sys_t}]})
    ch = ctl.channels()["hw:nct6798.hwmon1:pwm1"]
    cfg = ctl.set_channel({"id": ch.id, "mode": "curve", "source": "virt:1", "points": [[5, 30], [30, 100]]})
    assert "CPU over case is +19.0 °C" in ctl.why(ch, cfg)["text"]  # 52 - 33


def test_alert_limit_on_a_difference_sensor(make_controller, hwmon):
    """A difference sensor's alert limit is a few degrees (1-50), a reading's 30-110."""
    import pytest

    from thermalhub.util import ApiError

    ctl = make_controller(with_lc=False)
    sys_t = next(s["id"] for s in ctl.sources() if s["id"].startswith("hwt:nct"))
    ctl.set_virtual({"sensors": [{"name": "CPU over case", "kind": "diff", "a": "cpu", "b": sys_t}]})
    ctl.set_signal({"enabled": True, "temp": {"source": "virt:1", "above": 15}})
    assert ctl.state["signal"]["temp"] == {"source": "virt:1", "above": 15}
    with pytest.raises(ApiError):
        ctl.set_signal({"temp": {"source": "cpu", "above": 15}})
    ctl.signal = ctl._signal_reason()
    assert ctl.signal == "CPU over case is over +15 °C"  # 52 - 33 = 19: signed, as a difference


def test_game_mode(make_controller, hwmon, monkeypatch):
    """#36: a game starts → the game preset; the last one ends → the settings from before it."""
    import thermalhub.controller as c
    from conftest import read

    fan = "hw:nct6798.hwmon1:pwm1"
    games = set()
    monkeypatch.setattr(c, "steam_games", lambda: games)
    ctl = make_controller(with_lc=False)
    ctl.set_channel({"id": fan, "mode": "fixed", "duty": 100})
    ctl.save_preset({"name": "Gaming"})
    ctl.set_channel({"id": fan, "mode": "fixed", "duty": 40})  # what runs before the game
    ctl.set_game({"preset": "Gaming", "enabled": True})
    pwm = f"{hwmon['nct']}/pwm1"

    ctl._check_game(now=0)
    assert read(pwm) == "102" and ctl.snapshot()["game"]["running"] is None
    games.add("1245620")  # Elden Ring starts
    ctl._check_game(now=5)
    snap = ctl.snapshot()
    assert read(pwm) == "255" and snap["game"]["running"] == "Steam game 1245620" and snap["game"]["active"]
    assert "game mode" in next(ch for ch in snap["channels"] if ch["id"] == fan)["why"]["text"]
    ctl.state["schedule"] = [{"at": "12:00", "preset": "Gaming"}]
    ctl.clock = "11:59"
    ctl.set_channel({"id": fan, "mode": "fixed", "duty": 60})
    ctl._run_schedule(c.time.strptime("12:00", "%H:%M"))  # paused while a game runs
    assert read(pwm) == "153"
    games.clear()
    ctl._check_game(now=10)
    assert read(pwm) == "102" and not ctl.snapshot()["game"]["active"]  # Fixed 40 again

    # GameMode's hook, and a restart while the game runs
    ctl.game_hook_call({"running": True})
    ctl._check_game(now=15)
    assert read(pwm) == "255" and ctl.state["game"]["before"]
    ctl.save()
    again = make_controller(with_lc=False)  # the service restarts mid-game
    assert again.state["game"]["before"]
    again._check_game(now=0)  # no game seen by the new process → back to before
    assert read(pwm) == "102"

    with pytest.raises(ApiError):
        ctl.set_game({"preset": "nope"})
    with pytest.raises(ApiError):
        ctl.game_hook_call({"running": "yes"})


def test_steam_games_reads_the_reaper_wrapper(tmp_path, monkeypatch):
    import glob

    import thermalhub.controller as c

    for pid, args in ((10, [b"/home/u/.steam/root/ubuntu12_32/reaper", b"SteamLaunch", b"AppId=1245620", b"--", b"game"]),
                      (11, [b"/usr/bin/bash", b"-c", b"AppId=99"]), (12, [b"reaper"])):  # fmt: skip
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / "cmdline").write_bytes(b"\0".join(args) + b"\0")
    real = glob.glob
    monkeypatch.setattr(glob, "glob", lambda p: real(str(tmp_path / "*" / "cmdline")) if p.startswith("/proc") else real(p))
    assert c.steam_games() == {"1245620"}


def test_state_file_from_a_newer_thermalhub_is_kept_and_read(make_controller, cfg):
    import json
    import os

    path = cfg["state_file"]
    os.makedirs(os.path.dirname(path))
    with open(path, "w") as f:
        json.dump({"version": 9, "channels": {"lc:k:fan": {"mode": "fixed", "duty": 40}}, "future": 1}, f)
    ctl = make_controller(with_lc=False)
    assert ctl.state["version"] == 2 and ctl.state["channels"]["lc:k:fan"]["duty"] == 40
    assert json.load(open(path + ".v9"))["version"] == 9  # a downgrade can go back to it


def test_config_steps_run_from_the_file_version(tmp_path, monkeypatch):
    import json

    import thermalhub.__main__ as m

    monkeypatch.setattr(m, "CONFIG_VERSION", 2)
    monkeypatch.setitem(m.CONFIG_STEPS, 1, lambda c: {**{k: v for k, v in c.items() if k != "speed"}, "port": c["speed"]})
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"token": "0123456789abcdef", "speed": 8500, "state_file": str(tmp_path / "s.json")}))
    assert m.load_config(str(p))["port"] == 8500  # version 1 file: step 1 ran
    p.write_text(
        json.dumps({"config_version": 2, "token": "0123456789abcdef", "port": 8600, "state_file": str(tmp_path / "s.json")})
    )
    assert m.load_config(str(p))["port"] == 8600  # already 2: no step
