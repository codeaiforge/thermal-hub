"""HTTP API: authentication, static files, error handling."""

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest


@pytest.fixture
def server(make_controller, cfg):
    from thermalhub.server import make_handler

    ctl = make_controller()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(ctl, cfg))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", cfg, ctl
    httpd.shutdown()


def call(url, path, token=None, body=None):
    req = urllib.request.Request(
        url + path, data=json.dumps(body).encode() if body is not None else None, method="POST" if body is not None else "GET"
    )
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_health_is_public(server):
    url, *_ = server
    assert call(url, "/api/health")[0] == 200


def test_state_needs_token(server):
    url, cfg, _ = server
    assert call(url, "/api/state")[0] == 401
    assert call(url, "/api/state", token="wrong")[0] == 401
    status, body = call(url, "/api/state", token=cfg["token"])
    assert status == 200 and json.loads(body)["ok"] is True


def test_dashboard_served_and_no_traversal(server):
    url, *_ = server
    status, body = call(url, "/")
    assert status == 200 and b"<title>ThermalHub</title>" in body
    assert call(url, "/../__main__.py")[0] == 404


def test_bad_input_is_400(server):
    url, cfg, _ = server
    status, body = call(url, "/api/channel", token=cfg["token"], body={"id": "hw:nct6798.hwmon1:pwm1", "mode": "warp"})
    assert status == 400 and b"not supported" in body


def test_history_csv_and_metrics(server):
    url, cfg, ctl = server
    ctl._check_stalls(now=0)
    for t in (1000, 1005, 1010):  # 1005 is under STEP after 1000: skipped
        ctl._record(now=t)
    assert call(url, "/api/history")[0] == 401
    assert call(url, "/metrics")[0] == 401
    status, body = call(url, "/api/history?minutes=10&cols=temp:cpu", token=cfg["token"])
    h = json.loads(body)
    assert status == 200 and h["columns"] == ["t", "temp:cpu"] and [r[0] for r in h["rows"]] == [1000, 1010]
    status, body = call(url, "/api/history.csv?minutes=10", token=cfg["token"])
    assert status == 200 and body.decode().splitlines()[0].startswith("t,") and len(body.decode().splitlines()) == 3
    status, body = call(url, "/metrics", token=cfg["token"])
    text = body.decode()
    assert status == 200 and 'thermalhub_temperature_celsius{source="cpu"' in text
    assert 'thermalhub_fan_rpm{channel="hw:nct6798.hwmon1:pwm1"' in text and "thermalhub_alerts_active 0" in text
    assert call(url, "/api/history?minutes=99999", token=cfg["token"])[0] == 400
