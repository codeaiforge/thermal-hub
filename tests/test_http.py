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


def test_read_only_token_can_view_but_not_change(server):
    url, cfg, ctl = server
    tok = ctl.set_read_token({"enabled": True})["read_token"]
    status, body = call(url, "/api/state", token=tok)
    assert status == 200 and json.loads(body)["access"] == "read"
    assert call(url, "/metrics", token=tok)[0] == 200
    status, body = call(url, "/api/channel", token=tok, body={"id": "hw:nct6798.hwmon1:pwm1", "mode": "fixed", "duty": 50})
    assert status == 403 and b"read-only" in body
    assert json.loads(call(url, "/api/state", token=cfg["token"])[1])["access"] == "full"
    ctl.set_read_token({"enabled": False})
    assert call(url, "/api/state", token=tok)[0] == 401


def test_https(make_controller, cfg, tmp_path):
    import shutil
    import ssl
    import subprocess

    from thermalhub.server import make_handler, wrap_tls

    if not shutil.which("openssl"):
        pytest.skip("openssl not installed")
    crt, key = tmp_path / "c.pem", tmp_path / "k.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "1",
         "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(crt)],
        check=True, capture_output=True,
    )  # fmt: skip
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(make_controller(), cfg))
    wrap_tls(httpd, str(crt), str(key))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        import socket

        idle = socket.create_connection(httpd.server_address)  # connects, never handshakes
        ctx = ssl.create_default_context(cafile=str(crt))
        ctx.check_hostname = False
        with urllib.request.urlopen(f"https://127.0.0.1:{httpd.server_address[1]}/api/health", context=ctx, timeout=5) as r:
            assert json.loads(r.read())["ok"] is True  # served although another client is stalled
        idle.close()
    finally:
        httpd.shutdown()


def test_other_pcs_read_state_cross_origin_but_never_control(server):
    url, cfg, _ = server

    def req(path, method="GET", token=None):
        r = urllib.request.Request(url + path, method=method, headers={"Origin": "http://desktop:8420"})
        if token:
            r.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, resp.headers
        except urllib.error.HTTPError as e:
            return e.code, e.headers

    status, h = req("/api/state", "OPTIONS")
    assert status == 204 and h["Access-Control-Allow-Headers"] == "Authorization" and h["Access-Control-Allow-Methods"] == "GET"
    assert req("/api/state", token=cfg["token"])[1]["Access-Control-Allow-Origin"] == "*"
    assert req("/api/state")[0] == 401  # still needs the token
    assert req("/api/channel", "OPTIONS")[0] == 404  # no cross-origin controls
    assert "Access-Control-Allow-Origin" not in req("/api/settings", token=cfg["token"])[1]


def test_wrong_tokens_are_throttled(server):
    """#33: 5 wrong tokens in a minute from one address: 429 with Retry-After, the token not even
    checked; another address with the right token still gets in."""
    import http.client

    url, cfg, _ = server
    for _ in range(5):
        assert call(url, "/api/state", token="wrong")[0] == 401
    req = urllib.request.Request(url + "/api/state", headers={"Authorization": "Bearer " + cfg["token"]})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 429 and 0 < int(e.value.headers["Retry-After"]) <= 60
    assert call(url, "/api/health")[0] == 200  # still public

    host, port = url[7:].split(":")
    other = http.client.HTTPConnection(host, int(port), source_address=("127.0.0.2", 0))
    other.request("GET", "/api/state", headers={"Authorization": "Bearer " + cfg["token"]})
    assert other.getresponse().status == 200


def test_throttle_doubles_and_resets():
    from thermalhub.server import Throttle

    t = Throttle()
    assert [t.failed("a", now=i) for i in range(5)] == [0, 0, 0, 0, 60]
    assert t.wait("a", now=10) == 54 and t.wait("b", now=10) == 0
    assert [t.failed("a", now=70 + i) for i in range(5)][-1] == 120  # second lockout: twice as long
    t.ok("a")
    assert t.wait("a", now=80) == 0
    assert [t.failed("a", now=100 + i) for i in range(5)][-1] == 60  # reset after a right token


def test_throttle_tells_clients_behind_a_local_proxy_apart(server):
    """tailscale serve connects from loopback and sets X-Forwarded-For to the real client: a guesser
    behind it must not lock out the owner behind the same proxy."""
    url, cfg, _ = server

    def get(token, fwd):
        req = urllib.request.Request(url + "/api/state", headers={"Authorization": "Bearer " + token, "X-Forwarded-For": fwd})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    for _ in range(5):
        assert get("wrong", "100.64.0.9") == 401
    assert get(cfg["token"], "100.64.0.9") == 429  # the guesser is locked out
    assert get(cfg["token"], "100.64.0.2") == 200  # the owner, through the same proxy, is not


def test_plain_http_to_https_port_is_one_line(make_controller, cfg, tmp_path, caplog, capsys):
    import logging
    import shutil
    import socket
    import subprocess

    from thermalhub.__main__ import Server
    from thermalhub.server import make_handler, wrap_tls

    if not shutil.which("openssl"):
        pytest.skip("openssl not installed")
    crt, key = tmp_path / "c.pem", tmp_path / "k.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "1",
         "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(crt)],
        check=True, capture_output=True,
    )  # fmt: skip
    httpd = Server(("127.0.0.1", 0), make_handler(make_controller(), cfg))
    wrap_tls(httpd, str(crt), str(key))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with caplog.at_level(logging.INFO, logger="thermalhub"), socket.create_connection(httpd.server_address) as s:
            s.sendall(b"GET /api/health HTTP/1.1\r\nHost: x\r\n\r\n")  # an old http:// bookmark
            s.settimeout(3)
            try:
                s.recv(100)
            except OSError:
                pass
        import time

        time.sleep(0.3)
    finally:
        httpd.shutdown()
    assert "Traceback" not in capsys.readouterr().err
    assert any("http request" in r.getMessage().lower() for r in caplog.records)
