# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""HTTP API + static dashboard. Every /api route except /api/health needs the bearer token."""

import hmac
import ipaddress
import json
import logging
import mimetypes
import os
import threading
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, unquote, urlparse

from .util import ApiError

log = logging.getLogger("thermalhub.http")


def wrap_tls(httpd, cert, key):
    """Serve HTTPS. The handshake runs on first read, in the request's own thread, so a client that
    connects and never speaks cannot block accept() for everyone else."""
    import ssl

    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert, key)
    httpd.socket = tls.wrap_socket(httpd.socket, server_side=True, do_handshake_on_connect=False)


# Routes another PC's dashboard may read from the browser (Other PCs card). The token still decides
# access; no cookies are used, so "*" lets no page read anything without one. Controls stay same-origin.
SHARED = ("/api/health", "/api/state")

# The API version /api/v1/... serves (#47). Scripts use it: those paths and the fields docs/api.md
# lists keep working until a v2. The bare /api/... paths are the dashboard's own and serve the same.
API = 1

# Still served, on the way out: never under /api/v1, and answered with a Deprecation header.
DEPRECATED = {"/api/speed": "nzxt-bridge's speed call; use /api/v1/channel. Removed in 1.0"}


def canonical(path):
    """/api/v1/x -> /api/x, the name every route is handled under."""
    if not path.startswith("/api/v1/"):
        return path
    bare = "/api/" + path[8:]
    return path if bare in DEPRECATED else bare  # left as is, so it is a 404


class Throttle:
    """Wrong tokens (#33): after LIMIT from one address within WINDOW s, it gets 429 without its
    token being checked, for 60 s, doubling each time up to 15 min. A right token resets it.
    In memory only. Keyed by client(), so clients behind a proxy on this PC are told apart."""

    LIMIT, WINDOW, FIRST, MAX = 5, 60, 60, 900

    def __init__(self):
        self.lock = threading.Lock()
        self.by_ip = {}  # address -> {"fails": [times], "until": time, "next": seconds}

    def wait(self, ip, now=None):
        now = time.monotonic() if now is None else now
        with self.lock:
            e = self.by_ip.get(ip)
            return max(0, round(e["until"] - now)) if e else 0

    def failed(self, ip, now=None):
        """Count a wrong token; returns the lockout in seconds if this one started it, else 0."""
        now = time.monotonic() if now is None else now
        with self.lock:
            if len(self.by_ip) > 4096:  # ponytail: drop the quiet ones; a smarter LRU if ever needed
                self.by_ip = {k: v for k, v in self.by_ip.items() if v["until"] > now or v["fails"]}
            e = self.by_ip.setdefault(ip, {"fails": [], "until": 0, "next": self.FIRST})
            e["fails"] = [t for t in e["fails"] if now - t < self.WINDOW] + [now]
            if len(e["fails"]) < self.LIMIT:
                return 0
            lock, e["fails"] = e["next"], []
            e["until"], e["next"] = now + lock, min(self.MAX, lock * 2)
            return lock

    def ok(self, ip):
        with self.lock:
            self.by_ip.pop(ip, None)


def make_handler(ctl, cfg):
    throttle = Throttle()
    warned = set()  # deprecated paths already logged

    web_dir = os.path.realpath(cfg["web_dir"])

    class Handler(BaseHTTPRequestHandler):
        server_version = "thermalhub"

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.address_string(), fmt % args)

        def _send(self, code, obj=None, body=None, ctype="application/json", headers=()):
            if body is None:
                body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in headers:
                self.send_header(k, v)
            if urlparse(self.path).path in DEPRECATED:
                self.send_header("Deprecation", "true")
            if self.command == "GET" and canonical(urlparse(self.path).path) in SHARED:
                self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def _client(self):
            """The address wrong tokens are counted by. From a proxy on this PC (tailscale serve,
            Caddy, nginx) it's the last X-Forwarded-For entry, the one that proxy added: otherwise
            one guesser behind it would lock everyone out. Only loopback is trusted with it; a
            remote client sending the header is still counted by its own address."""
            ip = self.client_address[0]
            fwd = self.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
            try:
                return fwd if fwd and ipaddress.ip_address(ip).is_loopback else ip
            except ValueError:
                return ip

        def _access(self):
            """ "full", "read" (the optional read-only token: GET routes only) or None."""
            hdr = self.headers.get("Authorization", "")
            given = hdr[7:].encode() if hdr.startswith("Bearer ") else b""
            # read per request: both tokens can be changed at runtime
            for level, token in (("full", cfg["token"]), ("read", cfg.get("read_token"))):
                if token and hmac.compare_digest(given, token.encode()):
                    return level
            return None

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > (4 << 20 if canonical(self.path).startswith("/api/lcd") else 64 << 10):  # pictures for the LCD
                raise ApiError("body too large", 413)
            try:
                return json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError:
                raise ApiError("invalid JSON") from None

        def _minutes(self, q):
            m = int(float((q.get("minutes") or ["60"])[0]))
            if not 1 <= m <= 24 * 60:
                raise ApiError("minutes must be 1-1440")
            return m

        def _api(self, method, path, query=""):
            if path == "/api/health":
                return self._send(200, {"ok": True, "api": API})
            ip = self._client()
            wait = throttle.wait(ip)
            if wait:
                return self._send(
                    429, {"error": f"too many wrong tokens: try again in {wait} s"}, headers=[("Retry-After", str(wait))]
                )
            access = self._access()
            if not access:
                lock = throttle.failed(ip)
                if lock:
                    log.warning("%s: %d wrong tokens; refused for %d s", ip, Throttle.LIMIT, lock)
                return self._send(401, {"error": "invalid or missing token"})
            throttle.ok(ip)
            if access == "read" and method != "GET":
                return self._send(403, {"error": "this is a read-only token: it can view but not change anything"})
            try:
                if method == "GET" and path == "/api/state":
                    return self._send(200, {**ctl.snapshot(), "access": access})
                if method == "GET" and path == "/api/settings":
                    return self._send(200, ctl.get_settings())
                q = parse_qs(query)
                if method == "GET" and path == "/api/history":
                    cols = [c for c in ",".join(q.get("cols", [])).split(",") if c]
                    return self._send(200, ctl.get_history(self._minutes(q), cols or None))
                if method == "GET" and path == "/api/history.csv":
                    return self._send(200, body=ctl.history_csv(self._minutes(q)).encode(), ctype="text/csv; charset=utf-8")
                if method == "GET" and path == "/api/lcd/preview":
                    png = ctl.lcd_preview((q.get("device") or [""])[0])
                    if png is None:
                        return self._send(404, {"error": "no picture on this screen"})
                    return self._send(200, body=png, ctype="image/png")
                if method == "GET" and path == "/api/diag":
                    if access != "full":
                        return self._send(403, {"error": "the diagnostics archive needs the full token: it holds the config"})
                    from .diag import build, filename

                    data = build(cfg, ctl=ctl)
                    disp = f'attachment; filename="{filename()}"'
                    return self._send(200, body=data, ctype="application/gzip", headers=[("Content-Disposition", disp)])
                if method == "GET" and path == "/metrics":
                    return self._send(200, body=ctl.metrics().encode(), ctype="text/plain; version=0.0.4; charset=utf-8")
                if method == "POST":
                    body = self._body()
                    routes = {
                        "/api/channel": ctl.set_channel,
                        "/api/speed": ctl.set_speed_v1,
                        "/api/color": ctl.set_color,
                        "/api/lcd": ctl.set_lcd,
                        "/api/openrgb": ctl.set_openrgb,
                        "/api/lighting/sync": ctl.sync_lighting,
                        "/api/signal": ctl.set_signal,
                        "/api/presets": ctl.save_preset,
                        "/api/presets/apply": ctl.apply_preset,
                        "/api/schedule": ctl.set_schedule,
                        "/api/calibrate": ctl.calibrate,
                        "/api/bands": ctl.set_bands,
                        "/api/listen": ctl.listen,
                        "/api/dustclear": ctl.dust_clear,
                        "/api/benchmark": ctl.benchmark,
                        "/api/virtual": ctl.set_virtual,
                        "/api/game": ctl.set_game,
                        "/api/game/hook": ctl.game_hook_call,
                        "/api/health/reset": ctl.reset_health,
                        "/api/settings": ctl.update_settings,
                        "/api/settings/reset": ctl.reset_settings,
                        "/api/token/rotate": ctl.rotate_token,
                        "/api/token/read": ctl.set_read_token,
                        "/api/rescan": ctl.rescan,
                    }
                    if path in DEPRECATED and path not in warned:
                        warned.add(path)
                        log.warning("%s is deprecated: %s", path, DEPRECATED[path])
                    if path in routes:
                        return self._send(200, {"ok": True, "result": routes[path](body)})
                    if path == "/api/reconnect":
                        ctl.need_reconnect = True
                        ctl.orgb.last_try = 0
                        return self._send(200, {"ok": True})
                if method == "DELETE" and path.startswith("/api/presets/"):
                    return self._send(200, {"ok": True, "result": ctl.delete_preset(unquote(path[13:]))})
                return self._send(404, {"error": "not found"})
            except ApiError as e:
                return self._send(e.code, {"error": str(e)})
            except (ValueError, TypeError, KeyError, AssertionError) as e:
                return self._send(400, {"error": f"rejected: {e}"})
            except Exception as e:
                log.exception("device error")
                return self._send(502, {"error": f"device error: {e}"})

        def _static(self, path):
            if path in ("", "/"):
                path = "/index.html"
            full = os.path.realpath(os.path.join(web_dir, path.lstrip("/")))
            if not full.startswith(web_dir + os.sep) or not os.path.isfile(full):
                return self._send(404, {"error": "not found"})
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            if full.endswith(".webmanifest"):
                ctype = "application/manifest+json"
            with open(full, "rb") as f:
                self._send(200, body=f.read(), ctype=ctype)

        def do_GET(self):
            u = urlparse(self.path)
            if u.path.startswith("/api/") or u.path == "/metrics":
                return self._api("GET", canonical(u.path), u.query)
            return self._static(u.path)

        def do_OPTIONS(self):
            """CORS preflight for the routes another PC's dashboard reads (GET only, with a token)."""
            if canonical(urlparse(self.path).path) not in SHARED:
                return self._send(404, {"error": "not found"})
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET")
            self.send_header("Access-Control-Allow-Headers", "Authorization")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):
            return self._api("POST", canonical(urlparse(self.path).path))

        def do_DELETE(self):
            return self._api("DELETE", canonical(urlparse(self.path).path))

    return Handler
