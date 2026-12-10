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


def test_api_v1_serves_the_same_routes(server):
    """#47: /api/v1/... is the stable path for scripts; the bare /api/... still works."""
    url, cfg, _ = server
    assert json.loads(call(url, "/api/health")[1]) == {"ok": True, "api": 1}
    assert call(url, "/api/v1/state")[0] == 401
    status, body = call(url, "/api/v1/state", token=cfg["token"])
    assert status == 200 and json.loads(body)["ok"] is True
    status, body = call(url, "/api/v1/channel", token=cfg["token"], body={"id": "hw:nct6798.hwmon1:pwm1", "mode": "warp"})
    assert status == 400 and b"not supported" in body  # POSTs are routed too
    assert call(url, "/api/v2/state", token=cfg["token"])[0] == 404
    req = urllib.request.Request(url + "/api/v1/state", headers={"Authorization": "Bearer " + cfg["token"]})
    with urllib.request.urlopen(req) as r:
        assert r.headers["Access-Control-Allow-Origin"] == "*"  # Other PCs may read it like /api/state


def test_every_route_is_documented_and_openapi_is_current():
    """#47: each path the server handles has a row in docs/api.md, and docs/openapi.json matches it."""
    import re
    import subprocess
    import sys
    from pathlib import Path

    from thermalhub.server import DEPRECATED

    root = Path(__file__).resolve().parent.parent
    served = set(re.findall(r'"(/api/[\w/.]*[\w.])"', (root / "src/thermalhub/server.py").read_text())) - set(DEPRECATED)
    documented = {
        re.sub(r"/<\w+>", "", p.split("?")[0])
        for p in re.findall(r"^\| (?:GET|POST|DELETE) \| `([^`]+)`", (root / "docs/api.md").read_text(), re.M)
    }
    assert served - {"/api/v1"} <= documented, served - documented
    r = subprocess.run([sys.executable, str(root / "scripts/openapi.py"), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_deprecated_route_says_so_and_is_not_in_v1(server):
    url, cfg, _ = server
    req = urllib.request.Request(
        url + "/api/speed", data=b"{}", method="POST", headers={"Authorization": "Bearer " + cfg["token"]}
    )
    try:
        headers = urllib.request.urlopen(req).headers
    except urllib.error.HTTPError as e:
        headers = e.headers
    assert headers["Deprecation"] == "true"
    assert call(url, "/api/v1/speed", token=cfg["token"], body={})[0] == 404


def _openapi():
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("openapi", Path(__file__).resolve().parent.parent / "scripts/openapi.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_responses_match_the_openapi_schemas(server):
    """#47: /api/state, /api/settings, /api/history and /api/health against docs/openapi.json's schemas,
    with fans on a curve, a target and fixed, a calibration, a virtual sensor, an alert, presets, a
    schedule, game mode and OpenRGB, so a field the service adds without documenting it fails here."""
    url, cfg, ctl = server
    o = _openapi()
    nct = [c for c in ctl.channels() if c.startswith("hw:nct")]
    liq = next(s["id"] for s in ctl.sources() if s["kind"] == "liquid")
    ctl.orgb.ensure()
    ctl.set_virtual(
        {
            "sensors": [
                {"name": "Delta", "kind": "diff", "a": liq, "b": "cpu"},
                {"name": "Hot", "kind": "offset", "a": "cpu", "n": 2},
            ]
        }
    )
    ctl.state["calibration"][nct[0]] = {"table": [[100, 1500], [50, 750], [20, 300]], "stops_at": 10, "starts_at": 15, "at": 1}
    ctl.set_bands({"id": nct[0], "bands": [[900, 1000]]})
    ctl.set_channel(
        {"id": nct[0], "mode": "curve", "source": "cpu", "points": [[30, 20], [80, 100]], "hysteresis": 2, "step_up": 5}
    )
    ctl._run_curve(ctl.channels()[nct[0]], ctl.state["channels"][nct[0]], force=True)
    ctl.set_channel({"id": nct[1], "mode": "fixed", "duty": 40})
    lc_fan = next(c for c, ch in ctl.channels().items() if ch.backend == "liquidctl" and ch.kind == "fan")
    ctl.set_channel({"id": lc_fan, "mode": "target", "source": liq, "target": 34})
    ctl._run_target(ctl.channels()[lc_fan], ctl.state["channels"][lc_fan], force=True)
    ctl.save_preset({"name": "Quiet"})
    ctl.set_schedule({"rules": [{"at": "22:00", "preset": "Quiet"}, {"profile": "performance", "preset": "Quiet"}]})
    ctl.set_game({"enabled": True, "preset": "Quiet"})
    ctl.alerts["write:x"] = {"id": "write:x", "kind": "write", "message": "Can't set a fan", "since": 1.0}
    ctl._record()
    for path, key in (
        ("/api/v1/state", "/api/v1/state"),
        ("/api/v1/settings", "/api/v1/settings"),
        ("/api/v1/history?minutes=5", "/api/v1/history"),
        ("/api/v1/health", "/api/v1/health"),
    ):
        status, body = call(url, path, token=cfg["token"])
        assert status == 200, path
        data = json.loads(body)
        problems = o.check(data, o.RESPONSES[("get", key)])
        assert not problems, path + ":\n" + "\n".join(problems)
    state = json.loads(call(url, "/api/v1/state", token=cfg["token"])[1])
    why = next(c["why"] for c in state["channels"] if c["id"] == nct[0])
    assert {"curve", "stepped", "want"} <= set(why)  # the curve's own fields were really checked
    assert state["openrgb"]["devices"] and state["devices"] and any(s["kind"] == "virtual" for s in state["sources"])


def test_request_schemas_list_only_fields_the_code_reads():
    """Each request field in openapi.json is a key the service's code names somewhere."""
    import re
    from pathlib import Path

    o = _openapi()
    src = "".join(p.read_text() for p in (Path(__file__).resolve().parent.parent / "src/thermalhub").glob("*.py"))
    named = set(re.findall(r'"(\w+)"', src))

    def fields(s):
        for k, v in s.get("properties", {}).items():
            yield k
            yield from fields(v)
        if isinstance(s.get("items"), dict):
            yield from fields(s["items"])

    for path, schema in o.REQUESTS.items():
        assert set(fields(schema)) <= named, (path, set(fields(schema)) - named)


def test_redactor_takes_out_what_identifies_the_pc(monkeypatch):
    """#46: secrets anywhere in the text; look-alikes (versions, times, loopback) stay."""
    import socket

    from thermalhub.diag import Redactor

    monkeypatch.setattr(socket, "gethostname", lambda: "dev-workstation")
    monkeypatch.setattr(socket, "getfqdn", lambda: "dev-workstation.lan")
    import pwd

    person = pwd.struct_passwd(("carol", "x", 1000, 1000, "", "/home/carol", "/bin/bash"))
    monkeypatch.setattr(pwd, "getpwall", lambda: [person])
    cfg = {
        "token": "tok-0123456789abcdef",
        "read_token": "ro-9876543210fedcba",
        "alert_webhook": "https://hooks.example.com/T00/abc",
        "mqtt": {"password": "hunter22", "username": "bob", "host": "broker.lan"},
    }
    r = Redactor(cfg)
    text = r.text(
        "open http://192.168.1.20:8420/#token=tok-0123456789abcdef and Bearer ro-9876543210fedcba\n"
        "posted to https://hooks.example.com/T00/abc; mqtt bob@broker.lan with hunter22, mqtt://bob:pw@10.0.0.5\n"
        "node thermalhub_dev-workstation on dev-workstation.lan, fe80::1c2b:3a4d:5e6f:7a8b%eth0 and 2001:db8::7\n"
        "nic 00:1a:2b:3c:4d:5e, Serial number: ABC12345XYZ, /home/alice/.config\n"
        "user: carol  groups: ['sudo'], disk /media/carol/80208afc-c3cd/Projects\n"
        "short user names stay out of words: mqtt user pi in pipeline, pid\n"
        "kept: kernel 6.8.0-155, 2026-12-10T12:34:56+0200, Dec 10 12:34:56, 127.0.0.1, 0.0.0.0, ::1, pch_cometlake\n"
    )
    for secret in ("tok-0123", "ro-9876", "hooks.example", "hunter22", "broker.lan", "192.168", "10.0.0.5",
                   "dev-workstation", "fe80", "2001:db8", "00:1a:2b", "ABC12345", "alice", "bob", ":pw@", "carol"):  # fmt: skip
        assert secret not in text, (secret, text)
    for kept in ("6.8.0-155", "2026-12-10T12:34:56+0200", "Dec 10 12:34:56", "127.0.0.1", "0.0.0.0", "::1", "pch_cometlake"):
        assert kept in text, (kept, text)
    j = r.obj({"read_token": "anything-else", "nested": {"password": "pw2"}, "mqtt": {"password": "********"}})
    assert "anything-else" not in j and "pw2" not in j and "********" in j  # the mask says nothing
    short = Redactor({"mqtt": {"username": "pi", "password": "pw"}}).text("pipeline pid, login pi with pw, mqtt://pi:pw@h/")
    assert short == "pipeline pid, login pi with <password>, mqtt://<login>@h/"  # "pi" says nothing; pw always goes
    summary = r.summary()
    assert "token" in summary and "hostname" in summary and "IP address" in summary and "tok-" not in summary


def test_diag_archive_from_the_dashboard(server, monkeypatch):
    """GET /api/v1/diag: a gzip with the expected files, nothing secret in any of them, full token only."""
    import io
    import socket
    import tarfile

    url, cfg, ctl = server
    host = socket.gethostname()
    cfg["read_token"] = "read-only-token-0123456789"
    cfg["alert_webhook"] = "https://hooks.example.com/secret-path"
    import logging
    import os

    from thermalhub.diag import log_to

    os.makedirs(os.path.dirname(cfg["state_file"]), exist_ok=True)
    handler = log_to(os.path.dirname(cfg["state_file"]))  # as main() does for the service
    logging.getLogger("thermalhub").warning("a client at 192.168.7.7 used %s", cfg["token"])
    ctl.save_preset({"name": "Carol's quiet night"})
    ctl.set_virtual({"sensors": [{"name": "Rad delta", "kind": "offset", "a": "cpu", "n": 1}]})
    logging.getLogger("thermalhub").warning("applied preset “Carol's quiet night”")
    assert call(url, "/api/v1/diag", token=cfg["read_token"])[0] == 403
    req = urllib.request.Request(url + "/api/v1/diag", headers={"Authorization": "Bearer " + cfg["token"]})
    with urllib.request.urlopen(req) as r:
        assert r.headers["Content-Type"] == "application/gzip"
        assert "thermalhub-diag-" in r.headers["Content-Disposition"]
        data = r.read()
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        files = {m.name.split("/", 1)[1]: tar.extractfile(m).read().decode() for m in tar.getmembers()}
    assert {"report.md", "doctor.json", "config.json", "state.json", "state-live.json", "setup.json", "hwmon.txt",
            "log.txt", "system.txt", "REDACTED.txt", "README.txt"} <= set(files)  # fmt: skip
    everything = "".join(files.values())
    for secret in (cfg["token"], cfg["read_token"], "hooks.example.com", "192.168.7.7") + ((host,) if len(host) >= 3 else ()):
        assert secret not in everything, secret
    assert "<token>" in files["log.txt"] and "token" in files["REDACTED.txt"]
    assert json.loads(files["state-live.json"])["channels"]  # the live state is there, readable
    assert "Carol" not in everything and "Rad delta" not in everything  # names typed in the dashboard
    state = json.loads(files["state.json"])
    assert sorted(state["presets"]) == ["<name 1>"] and state["virtual"][0]["name"] == "<name 2>"
    assert "applied preset “<name 1>”" in files["log.txt"]  # the same stand-in everywhere
    logging.getLogger().removeHandler(handler)
    handler.close()


def test_diag_from_sudo_hands_the_file_back_and_reads_the_journal(tmp_path, monkeypatch, cfg):
    """The root-only parts of `sudo thermalhub --diag`, without root: the archive goes to the user who
    ran sudo, and the journal is read for the service's unit."""
    import os

    from thermalhub import diag

    ran, owned = [], []
    monkeypatch.setattr(diag, "_run", lambda cmd: ran.append(cmd) or "journal line from 10.1.2.3\n")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "chown", lambda p, u, g: owned.append((p, u, g)))
    monkeypatch.setenv("SUDO_UID", "1000")
    monkeypatch.setenv("SUDO_GID", "1001")
    out = tmp_path / "a.tar.gz"
    diag.write(cfg, lambda: [], str(out))
    assert owned == [(str(out), 1000, 1001)]
    assert ran == [["journalctl", "-u", "thermalhub", "-b", "--no-pager", "-n", "2000", "-o", "short-iso"]]
    import tarfile

    with tarfile.open(out) as tar:
        log = tar.extractfile("thermalhub-diag/log.txt").read().decode()
    assert log == "journal line from <ip>\n"
