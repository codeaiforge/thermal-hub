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
    yield f"http://127.0.0.1:{httpd.server_address[1]}", cfg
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
    url, _ = server
    assert call(url, "/api/health")[0] == 200


def test_state_needs_token(server):
    url, cfg = server
    assert call(url, "/api/state")[0] == 401
    assert call(url, "/api/state", token="wrong")[0] == 401
    status, body = call(url, "/api/state", token=cfg["token"])
    assert status == 200 and json.loads(body)["ok"] is True


def test_dashboard_served_and_no_traversal(server):
    url, _ = server
    status, body = call(url, "/")
    assert status == 200 and b"<title>ThermalHub</title>" in body
    assert call(url, "/../__main__.py")[0] == 404


def test_bad_input_is_400(server):
    url, cfg = server
    status, body = call(url, "/api/channel", token=cfg["token"], body={"id": "hw:nct6798.hwmon1:pwm1", "mode": "warp"})
    assert status == 400 and b"not supported" in body
