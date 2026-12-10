"""#43: the cooling benchmark, on a fake clock and with a fake CPU load."""

import pytest

from thermalhub import bench
from thermalhub.util import ApiError

NCT1 = "hw:nct6798.hwmon1:pwm1"
NCT2 = "hw:nct6798.hwmon1:pwm2"
P = {"duration": 300, "fan_duty": 50, "pump_duty": 80, "coolant": "liquid:x", "air": "air", "cpu_limit": 90}


def drive(b, until, temps, start=0.0, busy=5.0, step=2.0):
    """Tick b every `step` s from `start` to `until`; temps(t) -> (cpu, coolant, air). Returns events."""
    out, t = [], start
    while t <= until:
        r = b.tick(t, *temps(t), busy)
        if r:
            out.append((t, r))
            if r == "done" or isinstance(r, tuple):
                break
        t += step
    return out


def test_settles_then_loads_then_reports():
    b = bench.Bench(P, 0.0)
    loaded_at = []

    def temps(t):
        if not loaded_at:
            return 40.0, 30.0, 22.0
        dt = t - loaded_at[0]
        return 75.0, 30.0 + 6.0 * min(1.0, dt / 200), 22.0  # coolant rises 6 °C over 200 s

    ev = drive(b, 200, temps)
    assert ev and ev[0][1] == "load" and ev[0][0] == 120  # calm and idle: the load starts after 2 min
    loaded_at.append(ev[0][0])
    b.load_name = "built-in"
    ev = drive(b, 2000, temps, start=122)
    assert ev[-1][1] == "done" and ev[-1][0] == 420  # 300 s of load
    r = b.result(1_800_000_000)
    assert r["idle"] == {"cpu": 40.0, "coolant": 30.0, "air": 22.0}
    assert r["loaded"] == {"cpu": 75.0, "coolant": 36.0, "air": 22.0}
    assert (r["cpu_over_coolant"], r["coolant_over_air"], r["coolant_rise"]) == (39.0, 14.0, 6.0)
    assert 120 <= r["coolant_63_s"] <= 140  # 63 % of 6 °C is reached at ~126 s
    assert r["note"] is None and r["load"] == "built-in"


def test_waits_for_calm_and_refuses_a_busy_pc():
    b = bench.Bench(P, 0.0)
    ev = drive(b, 590, lambda t: (40.0, 30.0 + t / 100, 22.0))  # coolant still warming up
    assert ev == []  # still waiting
    ev = drive(b, 700, lambda t: (40.0, 30.0 + t / 100, 22.0), start=592)
    assert ev[0][1] == "load" and b.note  # after 10 min it starts anyway, and says so
    busy = bench.Bench(P, 0.0)
    ev = drive(busy, 700, lambda t: (40.0, 30.0, 22.0), busy=60)
    assert ev[0][1][0] == "abort" and "isn't idle" in ev[0][1][1]


def test_a_jumpy_idle_cpu_still_counts_as_settled():
    """Seen on the dev machine: an idle desktop's CPU jumps between ~46 and ~71 °C every few seconds,
    without warming up. Without a cooler, that must still count as settled."""
    import random

    rng = random.Random(4)
    b = bench.Bench({**P, "coolant": None}, 0.0)
    ev = drive(b, 600, lambda t: (rng.choice([46.0, 48.0, 50.0, 65.0, 71.0]), None, 22.0))
    assert ev and ev[0][1] == "load" and ev[0][0] < 300 and b.note is None


def test_idle_spikes_dont_move_the_idle_result():
    """One sample in four a 25 °C spike: the idle result stays at the quiet temperature (a mean would
    read ~6 °C warmer and make every later rise look smaller)."""
    b = bench.Bench({**P, "coolant": None}, 0.0)
    drive(b, 300, lambda t: (75.0 if int(t) % 40 < 10 else 50.0, None, 22.0))
    assert b.idle["cpu"] == 50.0


def test_cpu_limit_from_the_sensor(ctl, tmp_path):
    crit = tmp_path / "temp1_crit"
    ctl.cpu_path = str(tmp_path / "temp1_input")
    assert ctl._cpu_limit() == 90  # no critical temperature: 90 °C
    crit.write_text("100000\n")
    assert ctl._cpu_limit() == 95  # Intel's 100 °C: 95
    crit.write_text("115000\n")
    assert ctl._cpu_limit() == 105  # never above 105


def test_aborts_on_heat_or_a_lost_sensor():
    hot = bench.Bench(P, 0.0)
    assert hot.tick(0, 91.0, 30.0, 22.0, 5) is None  # a one-second spike over the 90 °C limit: fine
    assert hot.tick(5, 80.0, 30.0, 22.0, 5) is None
    assert hot.tick(10, 91.0, 30.0, 22.0, 5) is None  # over again: the 15 s start again
    assert hot.tick(20, 92.0, 30.0, 22.0, 5) is None
    assert "15 s" in hot.tick(25, 91.0, 30.0, 22.0, 5)[1]  # 15 s over: stop
    assert "95" in bench.Bench(P, 0.0).tick(0, 95.0, 30.0, 22.0, 5)[1]  # the critical temperature: at once
    lost = bench.Bench(P, 0.0)
    assert "coolant" in lost.tick(0, 40.0, None, 22.0, 5)[1]
    assert "CPU" in bench.Bench(P, 0.0).tick(0, None, 30.0, 22.0, 5)[1]
    air_only = bench.Bench({**P, "coolant": None}, 0.0)
    assert air_only.tick(0, 40.0, None, 22.0, 5) is None  # no cooler: fine


def test_compare_only_with_runs_made_the_same_way():
    def run(at, cpu, coolant, air=22.0, **kw):
        r = {"at": at, "load": "built-in", "duration": 300, "fan_duty": 50, "pump_duty": 80, "coolant_source": "liquid:x",
             "air_source": "air", "loaded": {"cpu": cpu, "coolant": coolant, "air": air},
             "cpu_over_coolant": round(cpu - coolant, 1), "coolant_over_air": round(coolant - air, 1), "cpu_over_air": round(cpu - air, 1)}  # fmt: skip
        return {**r, **kw}

    first, other, aborted, prev = run(1, 70, 35), run(2, 60, 30, fan_duty=70), run(3, 99, 50, aborted="x"), run(4, 71, 35.5)
    now = run(5, 74, 36, air=23)
    c = bench.compare(now, [first, other, aborted, prev, now])
    assert c["first"]["at"] == 1 and c["previous"]["at"] == 4  # not the 70 % run, not the aborted one
    assert c["first"]["cpu_over_coolant"] == 3.0 and c["first"]["coolant_over_air"] == 0.0  # warmer air, same cooling
    assert bench.compare(run(6, 70, 35, load="stress-ng matrixprod"), [first]) is None


class FakeLoad:
    def __init__(self):
        self.returncode, self.killed = None, False

    def poll(self):
        return self.returncode


@pytest.fixture
def ctl(make_controller, monkeypatch):
    c = make_controller(with_lc=False)
    loads = []

    def start(seconds, half=False):
        loads.append(FakeLoad())
        return loads[-1], "built-in"

    monkeypatch.setattr(bench, "start_load", start)
    monkeypatch.setattr(bench, "stop_load", lambda p: p and setattr(p, "killed", True))
    c.loads = loads
    c.src_values["cpu"] = 40.0
    c.sysmon.data = {"cpu_total": 5.0}
    return c


def test_holds_the_fans_then_puts_them_back(ctl, hwmon):
    def pwm(n):
        return int(open(f"{hwmon['nct']}/pwm{n}").read())

    ctl.set_channel({"id": NCT1, "mode": "fixed", "duty": 30})
    ctl.set_channel({"id": NCT2, "mode": "curve", "source": "cpu", "points": [[30, 20], [80, 100]]})
    ctl.benchmark({"minutes": 2, "fan_duty": 60})
    assert pwm(1) == pwm(2) == round(60 * 255 / 100) and ctl.bench_chans[NCT1] == 60
    assert "Cooling benchmark: held at 60 %" in ctl.why(ctl.channels()[NCT2], ctl.state["channels"][NCT2])["text"]
    for refused in (
        lambda: ctl.set_channel({"id": NCT1, "mode": "fixed", "duty": 80}),
        lambda: ctl.benchmark({}),
        lambda: ctl.dust_clear({}),
        lambda: ctl.calibrate({"id": NCT1}),
    ):
        with pytest.raises(ApiError) as e:
            refused()
        assert e.value.code == 409
    t0 = ctl.bench.t0 = ctl.bench.next_sample = ctl.bench.last = 1000.0  # round: (t0 + 120) - t0 must be 120
    for t in range(0, 121, 2):
        ctl._bench_tick(t0 + t)
    assert ctl.bench.phase == "load" and len(ctl.loads) == 1
    ctl.src_values["cpu"] = 70.0
    for t in range(122, 241, 2):
        ctl._bench_tick(t0 + t)
    assert ctl.bench is None and ctl.loads[0].killed and ctl.bench_chans == {}
    assert pwm(1) == round(30 * 255 / 100)  # back to its Fixed 30 %
    run = ctl.state["benchmarks"][-1]
    assert "aborted" not in run and run["idle"]["cpu"] == 40.0 and run["loaded"]["cpu"] == 70.0 and run["cpu_rise"] == 30.0
    assert run["compare"] is None  # the first of its kind
    snap = ctl.snapshot()["benchmark"]
    assert snap["running"] is None and snap["runs"][-1]["samples"]


def test_stops_safely(ctl, hwmon):
    ctl.benchmark({"minutes": 2})
    ctl.benchmark({"cancel": True})
    assert ctl.bench is None and ctl.state["benchmarks"][-1]["aborted"] == "stopped by hand"
    ctl.benchmark({"minutes": 2})
    t0 = ctl.bench.t0 = ctl.bench.next_sample = ctl.bench.last = 1000.0  # round: (t0 + 120) - t0 must be 120
    for t in range(0, 122, 2):
        ctl._bench_tick(t0 + t)
    ctl.loads[-1].returncode = 1  # the load died
    ctl._bench_tick(t0 + 124)
    assert "stopped by itself" in ctl.state["benchmarks"][-1]["aborted"]
    ctl.benchmark({"minutes": 2})
    ctl.src_values["cpu"] = 95.0
    ctl._bench_tick(ctl.bench.t0 + 2)
    assert "95 °C" in ctl.state["benchmarks"][-1]["aborted"]
    ctl.src_values["cpu"] = 40.0
    ctl.benchmark({"minutes": 2})
    ctl.game_hook = True
    ctl.game_checked = float("-inf")
    ctl._check_game()
    assert ctl.bench is None and "GameMode game started" in ctl.state["benchmarks"][-1]["aborted"]
    ctl.game_hook, ctl.game_now = False, None
    ctl.benchmark({"minutes": 2})
    ctl.release(clean=True)
    assert ctl.bench is None and ctl.state["benchmarks"][-1]["aborted"] == "ThermalHub stopped"
    at = ctl.state["benchmarks"][-1]["at"]
    ctl.benchmark({"delete": at})
    assert all(r["at"] != at for r in ctl.state["benchmarks"])


def test_half_the_threads(monkeypatch):
    monkeypatch.setattr(bench.os, "cpu_count", lambda: 20)
    monkeypatch.setattr(bench, "cores", lambda: 10)  # two threads per core: half the cores is 5 workers
    for which in ("/usr/bin/stress-ng", None):
        monkeypatch.setattr(bench.shutil, "which", lambda _, w=which: w)
        (full, a), (half, b) = bench.load_command(60), bench.load_command(60, half=True)
        assert "20" in full and "5" in half and "5" not in full
        assert b == a + ", half the cores"  # a different load: never compared with the full one


@pytest.mark.parametrize("load", ["built-in", "stress-ng matrixprod"])
def test_load_really_runs_and_stops(load, monkeypatch):
    """Each load in its own process group: busy, then gone after one kill."""
    import os
    import time

    if load == "built-in":
        monkeypatch.setattr(bench.shutil, "which", lambda _: None)
    elif not bench.shutil.which("stress-ng"):
        pytest.skip("stress-ng isn't installed")
    proc, name = bench.start_load(30)
    try:
        time.sleep(1.5)
        assert name == load and proc.poll() is None
        pids = [int(p) for p in os.listdir("/proc") if p.isdigit() and _pgid(int(p)) == proc.pid]
        assert len(pids) >= min(2, os.cpu_count() or 1)  # one per CPU thread, in its own group
    finally:
        bench.stop_load(proc)
    time.sleep(0.5)
    assert proc.poll() is not None and not [p for p in os.listdir("/proc") if p.isdigit() and _pgid(int(p)) == proc.pid]


def _pgid(pid):
    import os

    try:
        return os.getpgid(pid)
    except ProcessLookupError:
        return None
