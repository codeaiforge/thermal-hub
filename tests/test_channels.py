"""Channel model, safety floors, curves and hand-back."""

import json

import pytest

from conftest import read
from thermalhub.util import ApiError, Ema

NCT1 = "hw:nct6798.hwmon1:pwm1"
NCT2 = "hw:nct6798.hwmon1:pwm2"
NCT3 = "hw:nct6798.hwmon1:pwm3"


def test_inventory(make_controller):
    ctl = make_controller()
    chans = ctl.channels()
    assert {"lc:nzxt-kraken-2023:pump", "lc:nzxt-kraken-2023:fan", NCT1, NCT2, NCT3, "hw:amdgpu.hwmon2:pwm1"} <= set(chans)
    assert not any(c.startswith("hw:nzxtkraken3") for c in chans), "NZXT kernel hwmon must be left to liquidctl"
    assert chans[NCT3].modes == ["auto"] and not chans[NCT3].writable
    assert "hardware" in chans["lc:nzxt-kraken-2023:pump"].modes


def test_untouched_headers_stay_on_bios(make_controller, hwmon):
    make_controller()
    assert read(f"{hwmon['nct']}/pwm1_enable") == "5"


def test_fixed_respects_floor_and_records_original(make_controller, hwmon):
    ctl = make_controller()
    cfg = ctl.set_channel({"id": NCT1, "mode": "fixed", "duty": 5})
    assert cfg == {"mode": "fixed", "duty": 20}
    assert read(f"{hwmon['nct']}/pwm1_enable") == "1"
    assert read(f"{hwmon['nct']}/pwm1") == str(round(20 * 2.55))
    assert ctl.state["hw_original"][NCT1] == 5


def test_pump_floor(make_controller):
    ctl = make_controller()
    assert ctl.set_channel({"id": "lc:nzxt-kraken-2023:pump", "mode": "fixed", "duty": 30})["duty"] == 60


def test_curves_never_fall_as_temperature_rises(make_controller):
    ctl = make_controller()
    cfg = ctl.set_channel({"id": NCT2, "mode": "curve", "source": "cpu", "points": [[30, 90], [60, 10], [80, 100]]})
    assert cfg["points"] == [[30, 90], [60, 90], [80, 100]]


def test_curve_follows_source(make_controller, hwmon):
    ctl = make_controller()
    ctl.set_channel({"id": NCT2, "mode": "curve", "source": "cpu", "points": [[30, 20], [60, 50], [80, 100]]})
    # CPU 52 °C → 20 + (52-30)/(60-30)*30 = 42 %
    assert read(f"{hwmon['nct']}/pwm2") == str(round(42 * 2.55))


def test_missing_sensor_means_full_speed(make_controller, hwmon):
    ctl = make_controller()
    ctl.state["channels"][NCT2] = {"mode": "curve", "source": "hwt:gone:temp9", "points": [[30, 20], [80, 100]]}
    ctl._run_curve(ctl.channels()[NCT2], ctl.state["channels"][NCT2], force=True)
    assert read(f"{hwmon['nct']}/pwm2") == "255"


def test_unknown_source_rejected(make_controller):
    import pytest

    from thermalhub.util import ApiError

    ctl = make_controller()
    with pytest.raises(ApiError):
        ctl.set_channel({"id": NCT2, "mode": "curve", "source": "nope", "points": [[30, 20], [80, 100]]})


def test_release_hands_back(make_controller, hwmon):
    ctl = make_controller()
    ctl.set_channel({"id": NCT1, "mode": "fixed", "duty": 40})
    ctl.set_channel({"id": "hw:amdgpu.hwmon2:pwm1", "mode": "fixed", "duty": 60})
    ctl.release(clean=True)
    assert read(f"{hwmon['nct']}/pwm1_enable") == "5"
    assert read(f"{hwmon['amd']}/pwm1_enable") == "2"
    assert ctl.state["hw_original"] == {}


def test_crash_recovery(make_controller, hwmon, cfg):
    """After kill -9 the header is still manual; --release restores the recorded original."""
    ctl = make_controller()
    ctl.set_channel({"id": NCT1, "mode": "fixed", "duty": 40})
    assert read(f"{hwmon['nct']}/pwm1_enable") == "1"
    del ctl  # no release: simulated crash
    with open(cfg["state_file"]) as f:
        assert json.load(f)["hw_original"][NCT1] == 5
    import liquidctl

    from thermalhub.controller import Controller

    rel = Controller(cfg, liquidctl.find_liquidctl_devices, with_lc=False)
    rel.release(clean=False)
    assert read(f"{hwmon['nct']}/pwm1_enable") == "5"


def test_aio_curve_gets_hardware_fallback_on_release(make_controller):
    import liquidctl

    ctl = make_controller()
    ctl.set_channel({"id": "lc:nzxt-kraken-2023:fan", "mode": "curve", "source": "cpu", "points": [[30, 30], [80, 100]]})
    liquidctl.CALLS.clear()
    ctl.release(clean=True)
    assert ("profile", "fan", [(20, 25), (30, 40), (35, 60), (40, 80), (45, 100)]) in liquidctl.CALLS


def test_nvidia_read_only_without_root(monkeypatch):
    import os

    from thermalhub import nvidia

    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    nv = nvidia.NvBackend()
    assert [c.modes for c in nv.channels()] == [["auto"], ["auto"]]
    assert "root" in nv.channels()[0].note


def test_release_after_crash_only_hands_back(make_controller, cfg):
    """--release after kill -9 must hand the AIO over without first re-applying saved settings,
    which on real hardware outlasted TimeoutStopSec."""
    import liquidctl

    from thermalhub.controller import Controller

    ctl = make_controller()
    ctl.set_channel({"id": "lc:nzxt-kraken-2023:fan", "mode": "curve", "source": "cpu", "points": [[30, 30], [80, 100]]})
    del ctl  # no release: simulated crash
    rel = Controller(cfg, liquidctl.find_liquidctl_devices, with_lc=False)
    assert rel.release_needs_lc()
    liquidctl.CALLS.clear()
    rel.lc.connect(liquidctl.find_liquidctl_devices)  # what __main__ --release does
    rel.release(clean=False)
    assert ("profile", "fan", [(20, 25), (30, 40), (35, 60), (40, 80), (45, 100)]) in liquidctl.CALLS
    assert not [c for c in liquidctl.CALLS if c[0] in ("fixed", "color", "screen")]


def test_combined_source_max_avg_and_missing(make_controller):
    ctl = make_controller()
    ctl.emas["a"], ctl.emas["b"] = Ema(), Ema()
    ctl.emas["a"].update(40)
    ctl.emas["b"].update(60)
    assert ctl.source_value("max:a|b") == 60
    assert ctl.source_value("avg:a|b") == 50
    assert ctl.source_value("max:a|gone") is None  # any member without a reading → curve at 100 %
    ctl.set_channel({"id": NCT2, "mode": "curve", "source": "max:cpu|cpu", "points": [[30, 20], [80, 100]]})
    import pytest

    from thermalhub.util import ApiError

    with pytest.raises(ApiError):
        ctl.set_channel({"id": NCT2, "mode": "curve", "source": "max:cpu|nope", "points": [[30, 20], [80, 100]]})


def test_hysteresis_holds_inside_band_but_not_at_the_ends(make_controller):
    ctl = make_controller()
    ch = ctl.channels()[NCT2]
    cfg = {"mode": "curve", "source": "cpu", "points": [[30, 20], [70, 60], [80, 100]], "hysteresis": 3}
    ctl.curve_ref.pop(NCT2, None)
    assert ctl._curve_temp(ch, cfg, 50) == 50
    assert ctl._curve_temp(ch, cfg, 52) == 50  # inside the 3 °C band: duty stays
    assert ctl._curve_temp(ch, cfg, 47.5) == 50
    assert ctl._curve_temp(ch, cfg, 54) == 54  # left the band
    assert ctl._curve_temp(ch, cfg, 80.5) == 80.5  # a 100 % duty applies at once
    ctl.curve_ref[NCT2] = 31
    assert ctl._curve_temp(ch, cfg, 29) == 29  # so does the minimum


def test_response_time_smooths(make_controller):
    ctl = make_controller()
    ch = ctl.channels()[NCT2]
    cfg = {"mode": "curve", "source": "cpu", "points": [[30, 20], [80, 100]], "response": 8}  # poll 2 s → a = 0.25
    assert ctl._curve_temp(ch, cfg, 40) == 40
    assert ctl._curve_temp(ch, cfg, 60) == 45
    assert ctl.set_channel({"id": NCT2, **cfg})["response"] == 8


def test_stall_alert_after_spinning_and_clear(make_controller, hwmon, monkeypatch):
    ctl = make_controller()
    sent = []
    monkeypatch.setattr(ctl, "_notify", sent.append)
    ctl.set_channel({"id": NCT1, "mode": "fixed", "duty": 50})
    ctl._check_stalls(now=0)  # fake fan1 spins: remembered as a real fan
    with open(f"{hwmon['nct']}/fan1_input", "w") as f:
        f.write("0")
    ctl._check_stalls(now=1)
    assert not ctl.alerts  # not yet STALL_SECONDS
    ctl._check_stalls(now=12)
    assert list(ctl.alerts) == [NCT1] and sent[-1]["state"] == "alert"
    assert ctl.snapshot()["alerts"][0]["id"] == NCT1
    with open(f"{hwmon['nct']}/fan1_input", "w") as f:
        f.write("900")
    ctl._check_stalls(now=13)
    assert not ctl.alerts and sent[-1]["state"] == "cleared"


def test_no_stall_alert_for_empty_header_or_low_duty(make_controller, hwmon):
    ctl = make_controller()
    with open(f"{hwmon['nct']}/fan2_input", "w") as f:
        f.write("0")  # never spun: empty header
    ctl.set_channel({"id": NCT2, "mode": "fixed", "duty": 80})
    ctl._check_stalls(now=0)
    ctl._check_stalls(now=60)
    assert NCT2 not in ctl.alerts


def test_fan_driver_watchdog_lease(hwmon, make_controller):
    """The nct6687d driver's lease: renewed while we control a header, ended when we don't, and a
    header the driver took back (the loop was stuck) is taken back again."""
    wd = f"{hwmon['nct']}/fan_control_watchdog"
    with open(wd, "w") as f:
        f.write("0")
    ctl = make_controller()
    ctl._feed_watchdog()
    assert read(wd) == "0"  # nothing controlled yet: no lease
    ctl.set_channel({"id": NCT1, "mode": "fixed", "duty": 40})
    ctl._feed_watchdog()
    assert read(wd) == "30"
    assert next(c for c in ctl.setup_checks() if c["id"] == "safety")["status"] == "ok"

    with open(f"{hwmon['nct']}/pwm1_enable", "w") as f:
        f.write("5")  # the lease ran out while the loop was stuck: the driver gave it to the BIOS
    ctl._feed_watchdog()
    assert read(f"{hwmon['nct']}/pwm1_enable") == "1" and read(f"{hwmon['nct']}/pwm1") == "102"

    ctl.set_channel({"id": NCT1, "mode": "auto"})
    ctl._feed_watchdog()
    assert read(wd) == "0"
    ctl.set_channel({"id": NCT1, "mode": "fixed", "duty": 40})
    ctl._feed_watchdog()
    ctl.release(clean=True)
    assert read(wd) == "0" and read(f"{hwmon['nct']}/pwm1_enable") == "5"


def _fake_fan(ch, stop_below=20, start_at=30):
    """A fan that stops below `stop_below` % and, once stopped, needs `start_at` % to start again."""
    st = {"duty": 50, "spinning": True}

    def set_fixed(duty, remember=None):
        st["duty"] = duty
        st["spinning"] = duty >= (stop_below if st["spinning"] else start_at)

    ch.set_fixed = set_fixed
    ch.read = lambda: {"rpm": round(st["duty"] * 15) if st["spinning"] else 0, "duty": st["duty"]}
    return st


def test_calibration_waits_for_the_speed_to_settle_and_ignores_jitter(make_controller):
    ctl = make_controller()
    ch = ctl.channels()[NCT1]
    st = _fake_fan(ch)
    set_fixed, n = ch.set_fixed, {"reads": 0}

    def settle(duty, remember=None):  # each new duty: readings swing 10 % before they settle
        set_fixed(duty, remember)
        n["reads"] = 0

    def read():
        noise = [0.10, -0.10, 0.0, 0.01][min(n["reads"], 3)]
        n["reads"] += 1
        return {"rpm": round(st["duty"] * 15 * (1 + noise)) if st["spinning"] else 0, "duty": st["duty"]}

    ch.set_fixed, ch.read = settle, read
    _run_calibration(ctl, NCT1)
    table = ctl.state["calibration"][NCT1]["table"]
    assert [r for _d, r in table] == [d * 15 for d, _r in table[:-1]] + [0]  # true speeds, then the stop


def _run_calibration(ctl, cid):
    import threading

    ctl.sleep = lambda s: None
    before = set(threading.enumerate())
    ctl.calibrate({"id": cid})
    for t in set(threading.enumerate()) - before:
        t.join(5)


def test_calibration_finds_stop_and_start(make_controller):
    ctl = make_controller()
    ch = ctl.channels()[NCT1]
    _fake_fan(ch)
    ctl.state["channels"][NCT1] = {"mode": "fixed", "duty": 60}
    _run_calibration(ctl, NCT1)
    cal = ctl.state["calibration"][NCT1]
    assert cal["table"][0] == [100, 1500] and cal["stops_at"] == 10 and cal["starts_at"] == 30
    assert ch.read()["duty"] == 60 and not ctl.calibrating  # previous setting restored


def test_calibration_keeps_aio_floor_refuses_pumps_and_aborts_when_hot(make_controller):
    import threading

    import pytest

    from thermalhub.util import ApiError

    ctl = make_controller()
    with pytest.raises(ApiError):
        ctl.calibrate({"id": "lc:nzxt-kraken-2023:pump"})
    fan = ctl.channels()["lc:nzxt-kraken-2023:fan"]
    st = _fake_fan(fan, stop_below=5)
    seen = []
    orig = fan.set_fixed
    fan.set_fixed = lambda d, remember=None: (seen.append(d), orig(d))
    _run_calibration(ctl, "lc:nzxt-kraken-2023:fan")
    assert min(seen) >= ctl.floor(fan) and ctl.state["calibration"]["lc:nzxt-kraken-2023:fan"]["stops_at"] is None
    ch = ctl.channels()[NCT2]
    _fake_fan(ch)
    ctl.src_values["cpu"] = 80
    with pytest.raises(ApiError, match="idle"):
        ctl.calibrate({"id": NCT2})  # already hot: refused up front
    ctl.src_values["cpu"] = 50
    ctl.sleep = lambda s: ctl.src_values.update(cpu=90)  # heats up part-way
    before = set(threading.enumerate())
    ctl.calibrate({"id": NCT2})
    for t in set(threading.enumerate()) - before:
        t.join(5)
    assert NCT2 not in ctl.state["calibration"] and "CPU" in ctl.last_calibration_error["error"]
    assert st  # fake fan state kept for the AIO channel


def test_why_explains_each_speed(make_controller):
    ctl = make_controller()
    why = lambda cid: next(c["why"] for c in ctl.snapshot()["channels"] if c["id"] == cid)  # noqa: E731
    assert why(NCT1)["text"].startswith("The BIOS controls it")
    ctl.set_channel({"id": NCT1, "mode": "fixed", "duty": 40})
    assert why(NCT1)["text"].startswith("ThermalHub holds it at 40 % · set by hand")
    ctl.set_channel({"id": NCT2, "mode": "curve", "source": "cpu", "points": [[30, 20], [60, 50], [80, 100]]})
    w = why(NCT2)
    assert (w["temp"], w["curve"], w["duty"]) == (52.0, 42, 42)  # see test_curve_follows_source
    assert "is 52.0 °C → 42 % on the curve" in w["text"]
    ctl.save_preset({"name": "Quiet"})
    ctl.apply_preset({"name": "Quiet"}, "preset “Quiet”, scheduled at 22:00")
    assert "scheduled at 22:00" in why(NCT2)["text"]
    ctl.state["channels"][NCT2]["source"] = "hwt:gone:temp9"
    ctl._run_curve(ctl.channels()[NCT2], ctl.state["channels"][NCT2])
    assert "has no reading, so it runs at 100 %" in why(NCT2)["text"]


def test_failing_writes_hand_the_fan_back_then_retry(make_controller, hwmon):
    ctl = make_controller(with_lc=False)
    ctl.set_channel({"id": NCT2, "mode": "curve", "source": "cpu", "points": [[30, 20], [80, 100]]})
    ch, cfg = ctl.channels()[NCT2], ctl.state["channels"][NCT2]
    good, ch.pwm = ch.pwm, "/nonexistent/pwm2"  # the driver went away
    ctl.sw_last.pop(NCT2)
    ctl._drive(ch, cfg, now=100)
    ctl._drive(ch, cfg, now=105)
    assert f"write:{NCT2}" not in ctl.alerts  # not yet 10 s
    ctl._drive(ch, cfg, now=110)
    assert ctl.alerts[f"write:{NCT2}"]["kind"] == "write"
    assert read(f"{hwmon['nct']}/pwm2_enable") == "5"  # handed back to the BIOS's own mode
    assert "Writes to it fail" in ctl.why(ch, cfg)["text"]
    ch.pwm = good
    ctl._drive(ch, cfg, now=150)
    assert f"write:{NCT2}" in ctl.alerts  # waits a minute between tries
    ctl._drive(ch, cfg, now=171)
    assert f"write:{NCT2}" not in ctl.alerts
    assert read(f"{hwmon['nct']}/pwm2_enable") == "1"  # taken again


def test_failed_change_goes_back_to_the_previous_setting(make_controller, hwmon):
    import pytest

    ctl = make_controller(with_lc=False)
    ch = ctl.channels()[NCT2]
    good, ch.pwm = ch.pwm, "/nonexistent/pwm2"
    with pytest.raises(OSError):
        ctl.set_channel({"id": NCT2, "mode": "fixed", "duty": 40})
    assert read(f"{hwmon['nct']}/pwm2_enable") == "5"  # still with the BIOS, not stranded in manual
    assert NCT2 not in ctl.state["channels"] or ctl.state["channels"][NCT2]["mode"] == "auto"
    ch.pwm = good
    ctl.set_channel({"id": NCT2, "mode": "fixed", "duty": 50})
    ch.pwm = "/nonexistent/pwm2"  # the previous setting (Fixed) fails too: hand it back
    with pytest.raises(OSError):
        ctl.set_channel({"id": NCT2, "mode": "fixed", "duty": 40})
    assert read(f"{hwmon['nct']}/pwm2_enable") == "5"
    ch.pwm = good


def test_bios_reclaim_taken_back_then_alert(make_controller, hwmon):
    """#32: a header the BIOS takes back (no driver watchdog on this chip) is taken back; the third
    time in 5 minutes raises an alert and leaves it to the BIOS until a new setting."""
    ctl = make_controller(with_lc=False)
    ctl.set_channel({"id": NCT1, "mode": "fixed", "duty": 40})
    en = f"{hwmon['nct']}/pwm1_enable"

    def bios():
        with open(en, "w") as f:
            f.write("5")

    bios()
    ctl._feed_watchdog(now=0)
    assert read(en) == "1" and f"reclaim:{NCT1}" not in ctl.alerts
    bios()
    ctl._feed_watchdog(now=60)
    assert read(en) == "1"
    bios()
    ctl._feed_watchdog(now=120)
    assert read(en) == "5"  # third time: stop fighting
    assert ctl.alerts[f"reclaim:{NCT1}"]["kind"] == "reclaim"
    assert "keeps taking it back" in ctl.why(ctl.channels()[NCT1], ctl.state["channels"][NCT1])["text"]
    ctl._feed_watchdog(now=130)
    assert read(en) == "5"
    ctl.set_channel({"id": NCT1, "mode": "fixed", "duty": 40})  # a new setting tries again
    assert read(en) == "1" and f"reclaim:{NCT1}" not in ctl.alerts


def test_resume_grace_holds_curves(make_controller, hwmon):
    import thermalhub.controller as c

    ctl = make_controller(with_lc=False)
    ctl.set_channel({"id": NCT2, "mode": "curve", "source": "cpu", "points": [[30, 20], [80, 100]]})
    duty = read(f"{hwmon['nct']}/pwm2")
    ctl.state["channels"][NCT2]["source"] = "hwt:gone:temp9"  # its sensor isn't back yet
    ch, cfg = ctl.channels()[NCT2], ctl.state["channels"][NCT2]
    ctl.grace_until = c.time.monotonic() + 15  # as the loop sets it after a resume
    ctl._run_curve(ch, cfg)
    assert read(f"{hwmon['nct']}/pwm2") == duty  # held, not 100 %
    ctl.grace_until = float("-inf")
    ctl._run_curve(ch, cfg)
    assert read(f"{hwmon['nct']}/pwm2") == "255"


def test_stall_alert_after_the_grace(make_controller, hwmon):
    ctl = make_controller(with_lc=False)
    ctl.set_channel({"id": NCT2, "mode": "fixed", "duty": 80})
    ctl.grace_until = 15
    ctl._check_stalls(now=1)  # spinning, seen during the grace
    with open(f"{hwmon['nct']}/fan2_input", "w") as f:
        f.write("0")
    ctl._check_stalls(now=5)
    ctl._check_stalls(now=14)
    assert NCT2 not in ctl.alerts  # still in the grace
    ctl._check_stalls(now=16)
    ctl._check_stalls(now=26)
    assert ctl.alerts[NCT2]["kind"] == "stall"


def test_step_up_and_down_rates(make_controller, hwmon):
    """#39: separate limits on how fast a curve may raise and lower the duty."""
    ctl = make_controller(with_lc=False)
    cfg = ctl.set_channel(
        {"id": NCT2, "mode": "curve", "source": "cpu", "points": [[30, 20], [80, 100]], "step_up": 10, "step_down": 0.5}
    )
    assert (cfg["step_up"], cfg["step_down"]) == (10, 0.5)
    ch = ctl.channels()[NCT2]
    ctl.step_at[NCT2] = (30, 0)
    assert ctl._step(ch, cfg, 80, False, now=2) == 50  # 10 %/s for 2 s
    assert ctl._step(ch, cfg, 80, False, now=10) == 80  # reached, not overshot
    steps = [ctl._step(ch, cfg, 30, False, now=10 + 2 * i) for i in range(1, 4)]
    assert steps == [79, 78, 77]  # 0.5 %/s adds up across 2 s passes, below the 2 % write rule
    assert ctl._step(ch, cfg, 100, True, now=17) == 100  # missing sensor / new setting: at once
    with pytest.raises(ApiError):
        ctl.set_channel({"id": NCT2, "mode": "curve", "source": "cpu", "points": [[30, 20], [80, 100]], "step_up": 101})


def test_step_limit_shows_in_why(make_controller, hwmon):
    import thermalhub.controller as c

    ctl = make_controller(with_lc=False)
    ctl.set_channel({"id": NCT2, "mode": "curve", "source": "cpu", "points": [[30, 20], [80, 20]], "step_up": 1})
    ch, cfg = ctl.channels()[NCT2], ctl.state["channels"][NCT2]
    cfg["points"] = [[30, 90], [80, 90]]  # the curve now asks for 90 %
    ctl.step_at[NCT2] = (20, c.time.monotonic() - 4)
    ctl._run_curve(ch, cfg)
    w = ctl.why(ch, cfg)["text"]
    assert "rising to it at 1 % a second, now 24 %" in w, w


def test_dust_clear_runs_everything_at_100_then_restores(make_controller, hwmon):
    """#42: every controllable fan and pump at 100 %, curves held, then each back to its setting."""
    import thermalhub.controller as c

    ctl = make_controller(with_lc=False)
    ctl.set_channel({"id": NCT1, "mode": "fixed", "duty": 40})
    ctl.set_channel({"id": NCT2, "mode": "curve", "source": "cpu", "points": [[30, 20], [80, 20]]})
    nct = hwmon["nct"]
    assert read(f"{nct}/pwm1") == "102" and read(f"{nct}/pwm2") == "51"
    amd_before = read(f"{hwmon['amd']}/pwm1_enable")  # never set: auto

    assert ctl.dust_clear({})["dust_left"] == c.DUST_SECONDS
    assert read(f"{nct}/pwm1") == read(f"{nct}/pwm2") == "255"
    assert read(f"{hwmon['amd']}/pwm1") == "255"
    ch2 = ctl.channels()[NCT2]
    assert "Dust clear" in ctl.why(ch2, ctl.state["channels"][NCT2])["text"]
    with pytest.raises(ApiError):
        ctl.calibrate({"id": NCT1})

    ctl.dust_until = c.time.monotonic() - 1  # time's up: the loop ends it
    ctl._dust_end()
    assert read(f"{nct}/pwm1") == "102"  # Fixed 40 again
    assert read(f"{nct}/pwm2") == "51"  # its curve again
    assert read(f"{hwmon['amd']}/pwm1_enable") == amd_before  # auto: back to the driver
    assert ctl.snapshot()["dust_left"] == 0


def test_dust_clear_cancel(make_controller, hwmon):
    ctl = make_controller(with_lc=False)
    ctl.set_channel({"id": NCT1, "mode": "fixed", "duty": 40})
    ctl.dust_clear({})
    assert ctl.dust_clear({"cancel": True}) == {"dust_left": 0}
    assert read(f"{hwmon['nct']}/pwm1") == "102"


LIQ = "liquid:nzxt-kraken-2023"


@pytest.mark.parametrize("feel", ["gentle", "normal", "firm"])
def test_target_holds_coolant_without_hunting(make_controller, hwmon, feel):
    """#38: a simulated loop (250 W into 6000 J/K, the radiator 5-45 W/K with fan duty, the sensor
    60 s behind the coolant, a game adding 100 W at 20 min): the coolant settles at the target and
    the fan doesn't hunt. Over-eager gains (e.g. kp 60, ki 2) swing 20-100 % here and fail."""
    ctl = make_controller(with_lc=False)
    ch = ctl.channels()[NCT2]
    cfg = ctl.validate(ch, {"mode": "target", "source": LIQ, "target": 34, "feel": feel}, strict=False)
    T, seen, log = 30.0, 30.0, []
    ctl.source_value = lambda s: round(seen, 1)
    for i in range(1200):  # 40 min of 2 s passes
        ctl._run_target(ch, cfg, now=i * 2.0)
        duty = int(read(f"{hwmon['nct']}/pwm2")) / 2.55
        T += ((250 if i < 600 else 350) - (5 + 40 * duty / 100) * (T - 25)) / 6000 * 2
        seen += (T - seen) * 2 / 60
        log.append((T, duty))
    for part in (log[360:600], log[960:]):  # 12-20 min, and 32-40 min after the step
        assert abs(sum(t for t, _ in part) / len(part) - 34) < 0.6
        assert max(d for _, d in part) - min(d for _, d in part) <= 8  # no pulsing


def test_target_rules(make_controller, hwmon):
    ctl = make_controller()
    ch = ctl.channels()[NCT2]
    for bad in (
        {"source": "cpu", "target": 60},  # CPU temperature moves too fast for it
        {"source": LIQ, "target": 70},
        {"source": LIQ, "target": 34, "feel": "wild"},
    ):
        with pytest.raises(ApiError):
            ctl.validate(ch, {"mode": "target", **bad})
    cfg = ctl.set_channel({"id": NCT2, "mode": "target", "source": LIQ, "target": 34})
    assert cfg == {"mode": "target", "source": LIQ, "target": 34.0, "feel": "normal"}
    ctl.source_value = lambda s: 43.0  # 9 °C over: 100 % at once
    ctl._run_target(ch, cfg, now=100)
    assert read(f"{hwmon['nct']}/pwm2") == "255"
    assert "over its target 34.0 °C, so it runs at 100 %" in ctl.why(ch, cfg)["text"]
    ctl.source_value = lambda s: None
    ctl._run_target(ch, cfg, now=102)
    assert "has no reading, so it runs at 100 %" in ctl.why(ch, cfg)["text"]


def test_target_starts_with_a_push_for_the_error(make_controller, hwmon):
    """Taking over 3 °C above target must raise the duty at once, not creep up from where it was."""
    ctl = make_controller()
    ctl.set_channel({"id": NCT2, "mode": "fixed", "duty": 50})
    ctl.source_value = lambda s: 37.0
    ctl.set_channel({"id": NCT2, "mode": "target", "source": LIQ, "target": 34})
    assert int(read(f"{hwmon['nct']}/pwm2")) >= round(70 * 2.55)  # 50 % + 8 x 3 °C


def test_keep_matched_fans_apart(make_controller, hwmon):
    """#40: two identical calibrated fans on the same curve are spread by keep_apart_rpm."""
    ctl = make_controller(with_lc=False)
    ctl.cfg["keep_apart_rpm"] = 50
    table = [[100, 1500], [50, 750], [20, 300]]  # 15 rpm per %
    ctl.state["calibration"] = {NCT1: {"table": table}, NCT2: {"table": table}}
    curve = {"mode": "curve", "source": "cpu", "points": [[0, 50], [100, 50]]}
    ctl.set_channel({"id": NCT1, **curve})
    ctl.set_channel({"id": NCT2, **curve})
    nct, chans = hwmon["nct"], ctl.channels()
    for cid in (NCT1, NCT2):
        ctl._run_curve(chans[cid], ctl.state["channels"][cid], force=True)
    assert read(f"{nct}/pwm1") == str(round(50 * 2.55))  # the slowest keeps the curve
    assert read(f"{nct}/pwm2") == str(round(54 * 2.55))  # 750 + 50 rpm needs 53.3 %: 54 %
    w = ctl.why(chans[NCT2], ctl.state["channels"][NCT2])["text"]
    assert "raised to 54 % to turn 50 rpm away from" in w, w

    ctl.cfg["keep_apart_rpm"] = 300  # 20 % away: more than the 5 % allowed
    assert ctl._apart(chans[NCT2], 50)["duty"] == 55
    del ctl.state["calibration"][NCT2]  # uncalibrated: left alone, with a note
    assert ctl._apart(chans[NCT2], 50) is None
    ctl._run_curve(chans[NCT2], ctl.state["channels"][NCT2])
    assert "until it is calibrated" in ctl.why(chans[NCT2], ctl.state["channels"][NCT2])["text"]
    ctl.cfg["keep_apart_rpm"] = 0
    ctl.state["calibration"][NCT2] = {"table": table}
    assert ctl._apart(chans[NCT2], 50) is None  # off


def test_keep_apart_uses_each_fans_own_duty_and_writes_small_raises(make_controller, hwmon):
    ctl = make_controller(with_lc=False)
    table = [[100, 1500], [50, 750], [20, 300]]  # 15 rpm per %
    ctl.state["calibration"] = {NCT1: {"table": table}, NCT2: {"table": table}}
    curve = {"mode": "curve", "source": "cpu", "points": [[0, 50], [100, 50]]}
    ctl.set_channel({"id": NCT1, **curve})
    ctl.set_channel({"id": NCT2, **curve})
    chans = ctl.channels()
    ctl.cfg["keep_apart_rpm"] = 50
    ctl.sw_base[NCT1], ctl.sw_base[NCT2] = 52, 50  # NCT1 is still ramping at 52 %: it is the faster one, so it moves
    assert ctl._apart(chans[NCT1], 52)["duty"] == 54  # 780 -> 800 rpm needs 53.3 %
    assert ctl._apart(chans[NCT2], 50) is None  # the slower keeps its curve

    ctl.sw_base[NCT1] = 50  # both settled
    ctl.cfg["keep_apart_rpm"] = 10  # a 1 % raise (760 rpm needs 50.7 %) is still written
    for cid in (NCT1, NCT2):
        ctl._run_curve(chans[cid], ctl.state["channels"][cid])
    assert read(f"{hwmon['nct']}/pwm2") == str(round(51 * 2.55))
    ctl.cfg["keep_apart_rpm"] = 0  # and taken away again
    ctl._run_curve(chans[NCT2], ctl.state["channels"][NCT2])
    assert read(f"{hwmon['nct']}/pwm2") == str(round(50 * 2.55))


def test_keep_apart_in_target_mode(make_controller, hwmon):
    ctl = make_controller(with_lc=False)
    table = [[100, 1500], [50, 750], [20, 300]]
    ctl.state["calibration"] = {NCT1: {"table": table}, NCT2: {"table": table}}
    ctl.cfg["keep_apart_rpm"] = 50
    chans = ctl.channels()
    ctl.source_value = lambda s: 34.0  # on target: the PI holds where it starts
    for cid in (NCT1, NCT2):
        ctl.state["channels"][cid] = cfg = ctl.validate(chans[cid], {"mode": "target", "source": LIQ, "target": 34}, strict=False)
        ctl.sw_last[cid] = 50
        ctl._run_target(chans[cid], cfg, force=True, now=0)
    assert read(f"{hwmon['nct']}/pwm1") == str(round(50 * 2.55))
    assert read(f"{hwmon['nct']}/pwm2") == str(round(54 * 2.55))
    assert ctl.pi[NCT2][0] == 50  # the PI keeps its own duty; the raise sits on top
    w = ctl.why(chans[NCT2], ctl.state["channels"][NCT2])["text"]
    assert "→ 50 %; raised to 54 % to turn 50 rpm away from" in w, w


def test_keep_apart_across_different_settings(make_controller, hwmon):
    """Fans needn't share a setting: different curves that land on the same speed are spread, and a
    Fixed fan keeps the duty you chose while a curve fan steers around it."""
    ctl = make_controller(with_lc=False)
    table = [[100, 1500], [50, 750], [20, 300]]
    ctl.state["calibration"] = {NCT1: {"table": table}, NCT2: {"table": table}}
    ctl.cfg["keep_apart_rpm"] = 50
    chans = ctl.channels()
    ctl.set_channel({"id": NCT1, "mode": "curve", "source": "cpu", "points": [[0, 50], [100, 50]]})
    ctl.set_channel({"id": NCT2, "mode": "curve", "source": "cpu", "points": [[0, 50], [60, 50], [100, 90]]})  # 50 % at 52 °C
    assert ctl._apart(chans[NCT2], 50)["duty"] == 54

    ctl.set_channel({"id": NCT1, "mode": "fixed", "duty": 51})  # 765 rpm, a little above the curve fan's 750
    a = ctl._apart(chans[NCT2], 50)
    assert a["duty"] == 55 and a["from"] == chans[NCT1].label  # over it: 825 rpm, 60 rpm clear
    assert read(f"{hwmon['nct']}/pwm1") == str(round(51 * 2.55))  # the Fixed fan is never moved


def test_skip_band_jumps_with_hysteresis(make_controller, hwmon):
    """#41: 900-1050 rpm is 60-70 % on this fan (15 rpm per %); its middle is 65 %."""
    ctl = make_controller(with_lc=False)
    ch = ctl.channels()[NCT2]
    with pytest.raises(ApiError):  # needs the duty -> rpm table
        ctl.set_bands({"id": NCT2, "bands": [[900, 1050]]})
    ctl.state["calibration"][NCT2] = {"table": [[100, 1500], [50, 750], [20, 300]]}
    for bad in ([[900, 910]], [[900, 1050], [1000, 1200]], [[0, 100]], [[1, 2, 3]], "x"):
        with pytest.raises(ApiError):
            ctl.set_bands({"id": NCT2, "bands": bad})
    assert ctl.set_bands({"id": NCT2, "bands": [[1050, 900]]}) == [[900, 1050]]
    seen = [ctl._skip_band(ch, d)[0] for d in (55, 62, 66, 67, 64, 63, 75, 64)]
    assert seen == [55, 59, 59, 71, 71, 59, 75, 71]  # below until 67 % (middle + 2), above until 63 %

    ctl.set_bands({"id": NCT2, "bands": [[300, 400]]})  # 20-26 %: below it is under the 20 % floor
    assert ctl._skip_band(ch, 21)[0] == 27
    assert ctl.set_bands({"id": NCT2, "bands": []}) == [] and ctl._skip_band(ch, 21) == (21, None)


def test_skip_band_on_a_curve(make_controller, hwmon):
    ctl = make_controller(with_lc=False)
    ctl.state["calibration"][NCT2] = {"table": [[100, 1500], [50, 750], [20, 300]]}
    ctl.set_bands({"id": NCT2, "bands": [[900, 1050]]})
    ctl.set_channel({"id": NCT2, "mode": "curve", "source": "cpu", "points": [[0, 62], [100, 62]]})
    ch, cfg = ctl.channels()[NCT2], ctl.state["channels"][NCT2]
    assert read(f"{hwmon['nct']}/pwm2") == str(round(59 * 2.55))
    w = ctl.why(ch, cfg)["text"]
    assert "62 % is in the 900–1050 rpm band it skips, so it runs below it at 59 %" in w, w
    assert ctl.snapshot()["channels"][[c["id"] for c in ctl.snapshot()["channels"]].index(NCT2)]["bands"] == [
        {"rpm": [900, 1050], "duty": [60, 70]}
    ]
    ctl.source_value = lambda s: None  # no reading: 100 % wins over the band
    ctl._run_curve(ch, cfg)
    assert read(f"{hwmon['nct']}/pwm2") == "255"


def test_skip_band_writes_a_small_step_out_of_the_band(make_controller, hwmon):
    """The 2 % rule must not leave a fan sitting on a band's edge: 60 % is 900 rpm, inside."""
    ctl = make_controller(with_lc=False)
    ctl.state["calibration"][NCT2] = {"table": [[100, 1500], [50, 750], [20, 300]]}
    ctl.set_channel({"id": NCT2, "mode": "curve", "source": "cpu", "points": [[0, 60], [100, 60]]})
    ctl.set_bands({"id": NCT2, "bands": [[900, 1050]]})
    ch, cfg = ctl.channels()[NCT2], ctl.state["channels"][NCT2]
    ctl._run_curve(ch, cfg)
    assert read(f"{hwmon['nct']}/pwm2") == str(round(59 * 2.55))


TABLE15 = [[100, 1500], [50, 750], [20, 300]]  # 15 rpm per %: 900-1050 rpm is 60-70 %


def test_fixed_duty_in_a_band_runs_at_its_nearer_edge(make_controller, hwmon):
    ctl = make_controller(with_lc=False)
    ctl.state["calibration"][NCT2] = {"table": TABLE15}
    ctl.set_channel({"id": NCT2, "mode": "fixed", "duty": 68})
    ctl.set_bands({"id": NCT2, "bands": [[900, 1050]]})  # applies to the Fixed fan at once
    assert read(f"{hwmon['nct']}/pwm2") == str(round(71 * 2.55))
    ch, cfg = ctl.channels()[NCT2], ctl.state["channels"][NCT2]
    assert "68 % is in the 900–1050 rpm band it skips, so it runs above it at 71 %" in ctl.why(ch, cfg)["text"]
    ctl.set_channel({"id": NCT2, "mode": "fixed", "duty": 62})
    assert read(f"{hwmon['nct']}/pwm2") == str(round(59 * 2.55))
    assert ctl.state["channels"][NCT2]["duty"] == 62  # what you chose is kept


def test_bands_that_touch_are_skipped_as_one(make_controller, hwmon):
    ctl = make_controller(with_lc=False)
    ctl.state["calibration"][NCT2] = {"table": TABLE15}
    ctl.set_bands({"id": NCT2, "bands": [[900, 1050], [1060, 1200]]})  # 60-70 % and 71-80 %
    ch = ctl.channels()[NCT2]
    assert ctl._skip_band(ch, 65)[0] == 59  # below both: 70 + 1 % would be in the upper one
    assert ctl._skip_band(ch, 71)[0] == 59  # still below: the middle of 60-80 % is 70 %, + 2
    assert ctl._skip_band(ch, 72)[0] == 81  # above both, not into 71-80 %


def test_band_drift_moves_the_edge_until_the_fan_reads_clear(make_controller, hwmon):
    ctl = make_controller(with_lc=False)
    ctl.state["calibration"][NCT2] = {"table": TABLE15}
    ctl.set_bands({"id": NCT2, "bands": [[900, 1050]]})
    ctl.set_channel({"id": NCT2, "mode": "fixed", "duty": 62})  # runs at 59 %
    ch = ctl.channels()[NCT2]
    ctl.readings[NCT2] = {"rpm": 905}  # the fan has sped up since its calibration: 59 % is inside
    ctl._check_band_drift(now=ctl.written_at[NCT2] + 2)  # too soon after the write: no judgement
    assert read(f"{hwmon['nct']}/pwm2") == str(round(59 * 2.55))
    ctl._check_band_drift(now=ctl.written_at[NCT2] + 10)
    assert read(f"{hwmon['nct']}/pwm2") == str(round(58 * 2.55))
    ctl.readings[NCT2] = {"rpm": 880}  # clear now: stays
    ctl._check_band_drift(now=ctl.written_at[NCT2] + 10)
    assert read(f"{hwmon['nct']}/pwm2") == str(round(58 * 2.55))
    assert ctl._skip_band(ch, 61)[0] == 58  # curves keep out of the wider band too

    ctl.set_channel({"id": NCT2, "mode": "curve", "source": "cpu", "points": [[0, 62], [100, 62]]})
    ctl.readings[NCT2] = {"rpm": 900}
    ctl._check_band_drift(now=ctl.written_at[NCT2] + 10)
    ctl._run_curve(ch, ctl.state["channels"][NCT2])
    assert read(f"{hwmon['nct']}/pwm2") == str(round(57 * 2.55))  # a 1 % step, written anyway


def test_listen_holds_a_fan_then_gives_its_setting_back(make_controller, hwmon):
    ctl = make_controller(with_lc=False)
    ctl.set_channel({"id": NCT2, "mode": "fixed", "duty": 40})
    ch = ctl.channels()[NCT2]
    assert ctl.listen({"id": NCT2, "duty": 5})["duty"] == 20  # never under the floor
    assert ctl.listen({"id": NCT2, "duty": 66})["duty"] == 66
    assert read(f"{hwmon['nct']}/pwm2") == str(round(66 * 2.55))
    assert "Finding speeds by ear: held at 66 %" in ctl.why(ch, ctl.state["channels"][NCT2])["text"]
    with pytest.raises(ApiError):
        ctl.calibrate({"id": NCT1})
    ctl.listen({"id": NCT2, "stop": True})
    assert read(f"{hwmon['nct']}/pwm2") == str(round(40 * 2.55))
    assert ctl.state["channels"][NCT2] == {"mode": "fixed", "duty": 40}  # nothing was saved
    ctl.listen({"id": NCT2, "duty": 66})
    ctl.listening[NCT2] = 0  # time's up: the loop gives it back
    for cid, until in list(ctl.listening.items()):
        if until <= 0:
            ctl._end_listen(ctl.channels()[cid])
    assert read(f"{hwmon['nct']}/pwm2") == str(round(40 * 2.55))


def test_band_drift_margin_moves_back_when_the_fan_slows_again(make_controller, hwmon):
    ctl = make_controller(with_lc=False)
    ctl.state["calibration"][NCT2] = {"table": TABLE15}
    ctl.set_bands({"id": NCT2, "bands": [[900, 1050]]})
    ctl.set_channel({"id": NCT2, "mode": "fixed", "duty": 62})  # 59 %
    ctl.band_trim[NCT2] = {(900, 1050, "below"): 3}  # learned while the fan ran fast
    ctl._apply(ch := ctl.channels()[NCT2], ctl.state["channels"][NCT2])
    assert read(f"{hwmon['nct']}/pwm2") == str(round(56 * 2.55))
    ctl.readings[NCT2] = {"rpm": 840}  # cleaned: 56 % reads as calibrated; 57 % would be 855, clear
    ctl._check_band_drift(now=ctl.written_at[NCT2] + 10)
    assert read(f"{hwmon['nct']}/pwm2") == str(round(57 * 2.55))
    ctl.readings[NCT2] = {"rpm": 880}  # 58 % would read 895: within 10 rpm of the band, so it stays
    ctl._check_band_drift(now=ctl.written_at[NCT2] + 10)
    assert read(f"{hwmon['nct']}/pwm2") == str(round(57 * 2.55))
    assert "so it runs below it at 57 %" in ctl.why(ch, ctl.state["channels"][NCT2])["text"]
