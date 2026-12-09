"""Cooling health: baselines per duty step, drift alerts, coolant at idle."""

from thermalhub import health

NCT1 = "hw:nct6798.hwmon1:pwm1"


def run(h, key, duty, rpm, minutes, t0):
    """Feed `minutes` of steady readings every 2 s; returns the time after them."""
    t = t0
    for _ in range(minutes * 30):
        h.add(key, duty, rpm, t)
        t += 2
    return t + 2


def test_baseline_then_drift():
    h = health.Health({})
    assert h.status(NCT1) is None
    t = run(h, NCT1, 50, 1000, 10, 0)
    assert h.status(NCT1) == {"learning": 9, "of": 40}  # a sample per full steady minute
    t = run(h, NCT1, 50.4, 1000, 15, t)  # duty noise within 1 % stays steady
    t = run(h, NCT1, 50, 1000, 20, t)
    assert h.status(NCT1)["change"] == 0
    t = run(h, NCT1, 50, 800, 60, t)  # 20 % slower for an hour
    st = h.status(NCT1)
    assert st["step"] == "50" and st["base"] == 1000 and st["change"] < -0.15
    run(h, NCT1, 47.5, 900, 5, t)  # more than 2 % from any step: never counted
    assert set(h.store[NCT1]) == {"50"}


def test_coolant_idle_and_seed():
    h = health.Health({})
    t = 0
    for _ in range(60 * 30):  # an hour idle at 30 °C, then a busy minute resets the wait
        h.add_idle("coolant:x", 30, 3, t)
        t += 2
    assert h.status("coolant:x") == {"step": "idle", "base": 30, "recent": 30, "change": 0}  # 5 min wait, then 55 samples
    h.add_idle("coolant:x", 30, 80, t)
    assert "coolant:x" not in h.steady
    h.seed("fan", [[100, 2000], [90, 1800], [33, 700], [20, 0]], 0)
    assert {s: e["base"] for s, e in h.store["fan"].items()} == {"100": 2000.0, "90": 1800.0}


def test_controller_alerts_and_clears(make_controller, monkeypatch):
    ctl = make_controller()
    sent = []
    monkeypatch.setattr(ctl, "_notify", sent.append)
    ctl.set_channel({"id": NCT1, "mode": "fixed", "duty": 50})
    ch = ctl.channels()[NCT1]
    rpm = [1000]
    monkeypatch.setattr(type(ch), "read", lambda self: {"rpm": rpm[0], "duty": 50.0})

    def minutes(n, t):
        for _ in range(n * 30):
            ctl._check_stalls()
            ctl._check_health(now=t)
            t += 2
        return t

    ctl._check_stalls()
    assert "Learning what's normal: 0 of 40" in ctl._health_of(ch)["text"]
    t = minutes(45, 0)
    assert ctl._health_of(ch) == {"status": "ok", "text": "1000 rpm at 50 % duty, baseline 1000 rpm (as when it was new)."}
    rpm[0] = 700
    t = minutes(60, t)
    a = ctl.alerts[f"health:{NCT1}"]
    assert a["kind"] == "health" and "Fan 15% slower than its baseline" in a["message"] and "dust filter" in a["message"]
    assert sent[-1]["state"] == "alert" and ctl._health_of(ch)["status"] == "drift"
    assert ctl._signal_reason() is None  # alert lighting's "stopped" is for stalls only
    rpm[0] = 1000  # cleaned
    minutes(60, t)
    assert f"health:{NCT1}" not in ctl.alerts and sent[-1]["state"] == "cleared"
    assert ctl.state["health"][NCT1]["50"]["base"] == 1000  # kept in the state file
    ctl.reset_health({"id": NCT1})
    assert NCT1 not in ctl.state["health"]
