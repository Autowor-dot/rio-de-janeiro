"""Rio de Janeiro ticketing server — HTTP entry point.

Run from the project root:

    python server/app.py

Serves the existing static site and the ticketing/admin API from one process.
Built on the Python standard library only (http.server + sqlite3).
"""
from __future__ import annotations

if __package__ in (None, ""):  # executed as `python server/app.py`
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from server import db
    from server.config import ConfigError, load_config
    from server.service import ApiError, Service
else:
    from . import db
    from .config import ConfigError, load_config
    from .service import ApiError, Service

import json
import mimetypes
import os
import re
import sys
import threading
import time
import traceback
import urllib.parse
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath

SESSION_COOKIE = "rio_admin"
MAX_JSON_BODY = 8 * 1024 * 1024  # posters are compressed client-side to ~<1.5 MB
MAX_WEBHOOK_BODY = 1024 * 1024
LOGIN_MAX_FAILURES = 8
LOGIN_WINDOW_SECONDS = 600

BLOCKED_DIRS = {"server", "tests", "__pycache__", "node_modules"}
BLOCKED_SUFFIXES = {
    ".py", ".pyc", ".pyo", ".pyd", ".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm", ".db-journal",
    ".md", ".env", ".ini", ".log", ".bak", ".ps1", ".bat", ".cmd", ".sh", ".toml", ".cfg", ".lock",
}
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".txt": "text/plain; charset=utf-8",
    ".xml": "application/xml; charset=utf-8",
    ".webmanifest": "application/manifest+json",
}


class LoginThrottle:
    def __init__(self):
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}

    def blocked(self, key: str) -> bool:
        now = time.time()
        with self._lock:
            recent = [t for t in self._failures.get(key, []) if now - t < LOGIN_WINDOW_SECONDS]
            if recent:
                self._failures[key] = recent
            else:
                self._failures.pop(key, None)
            return len(recent) >= LOGIN_MAX_FAILURES

    def fail(self, key: str) -> None:
        with self._lock:
            self._failures.setdefault(key, []).append(time.time())

    def clear(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


class RioServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, cfg, service):
        super().__init__(address, RioHandler)
        self.cfg = cfg
        self.service = service
        self.throttle = LoginThrottle()
        self._test_checkout_lock = threading.Lock()
        self._test_checkout_hist: dict[str, list[float]] = {}
        self._rio_last_cleanup = 0.0
        self._cleanup_stop = threading.Event()
        self._cleanup_thread: threading.Thread | None = None

    def start_background(self) -> None:
        if self._cleanup_thread:
            return

        def loop():
            while not self._cleanup_stop.is_set():
                try:
                    self.service.cleanup_expired()
                except Exception:  # pragma: no cover - keep the worker alive
                    traceback.print_exc()
                self._cleanup_stop.wait(self.cfg.cleanup_interval_seconds)

        self._cleanup_thread = threading.Thread(target=loop, name="rio-cleanup", daemon=True)
        self._cleanup_thread.start()

    def stop_background(self) -> None:
        self._cleanup_stop.set()


class RioHandler(BaseHTTPRequestHandler):
    server_version = "RioTicketing/1.0"
    protocol_version = "HTTP/1.1"

    # -- logging -----------------------------------------------------------
    def log_message(self, fmt, *args):  # noqa: D401 - quiet by default
        if os.environ.get("RIO_ACCESS_LOG") == "1":
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # -- helpers -----------------------------------------------------------
    @property
    def svc(self) -> Service:
        return self.server.service

    @property
    def cfg(self):
        return self.server.cfg

    def _send(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None, cache: str = "no-store") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cache-Control", cache)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    def _json(self, status: int, payload, extra_headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", extra_headers)

    def _error(self, status: int, message: str, code: str = "error", details=None) -> None:
        payload = {"error": message, "code": code}
        if details is not None:
            payload["details"] = details
        self._json(status, payload)

    def _read_body(self, limit: int) -> bytes:
        length_raw = self.headers.get("Content-Length")
        if length_raw is None:
            return b""
        try:
            length = int(length_raw)
        except ValueError:
            raise ApiError(400, "Invalid Content-Length.", "bad_request")
        if length < 0 or length > limit:
            raise ApiError(413, "Request body is too large.", "payload_too_large")
        data = self.rfile.read(length) if length else b""
        return data

    def _read_json(self, limit: int = MAX_JSON_BODY) -> dict:
        raw = self._read_body(limit)
        if not raw:
            return {}
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "Request body must be valid JSON.", "invalid_json")
        if not isinstance(payload, dict):
            raise ApiError(400, "Request body must be a JSON object.", "invalid_json")
        return payload

    def _base_url(self) -> str:
        if self.cfg.public_base_url:
            return self.cfg.public_base_url
        scheme = "http"
        if self.cfg.trust_proxy:
            proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
            if proto in ("http", "https"):
                scheme = proto
        host = (self.headers.get("Host") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]{1,255}", host):
            host = f"{self.cfg.host}:{self.cfg.port}"
        return f"{scheme}://{host}"

    def _client_ip(self) -> str:
        if self.cfg.trust_proxy:
            fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            if fwd:
                return fwd
        return self.client_address[0] if self.client_address else "unknown"

    def _cookie_token(self) -> str:
        raw = self.headers.get("Cookie")
        if not raw:
            return ""
        jar = cookies.SimpleCookie()
        try:
            jar.load(raw)
        except cookies.CookieError:
            return ""
        morsel = jar.get(SESSION_COOKIE)
        return morsel.value if morsel else ""

    def _session_cookie(self, token: str, max_age: int, secure: bool) -> str:
        parts = [f"{SESSION_COOKIE}={token}", "Path=/", "HttpOnly", "SameSite=Lax", f"Max-Age={max_age}"]
        if secure:
            parts.append("Secure")
        return "; ".join(parts)

    def _is_secure(self) -> bool:
        return self._base_url().lower().startswith("https://")

    def _check_origin(self) -> None:
        origin = self.headers.get("Origin")
        if not origin:
            return
        try:
            parsed = urllib.parse.urlsplit(origin)
        except ValueError:
            raise ApiError(403, "Invalid request origin.", "forbidden")
        host = (self.headers.get("Host") or "").strip().lower()
        if not parsed.netloc or parsed.netloc.lower() != host:
            raise ApiError(403, "Cross-origin admin requests are not allowed.", "forbidden")

    def _require_admin(self) -> dict:
        session = self.svc.get_session(self._cookie_token())
        if not session:
            raise ApiError(401, "Authentication required. Please sign in again.", "unauthorized")
        return session

    def _require_admin_csrf(self) -> dict:
        session = self._require_admin()
        self._check_origin()
        if (self.headers.get("X-Requested-With") or "").strip() != "rio-admin":
            raise ApiError(403, "Missing admin request header.", "csrf_failed")
        return session

    # -- HTTP verbs --------------------------------------------------------
    def do_GET(self):
        self._handle("GET")

    def do_HEAD(self):
        self._handle("HEAD")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_PATCH(self):
        self._handle("PATCH")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_OPTIONS(self):
        self._send(204, b"", "text/plain")

    def _handle(self, method: str) -> None:
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = urllib.parse.unquote(parsed.path)
            query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            if path.startswith("/api/") or path == "/healthz" or path.startswith("/webhooks/"):
                self._handle_api(method, path, query)
            elif method in ("GET", "HEAD"):
                self._handle_static(path)
            else:
                self._error(405, "Method not allowed.", "method_not_allowed")
        except ApiError as exc:
            self._error(exc.status, exc.message, exc.code, exc.details)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception:
            traceback.print_exc()
            try:
                self._error(500, "Internal server error. Please try again.", "server_error")
            except Exception:
                pass

    def _maybe_cleanup(self, path: str) -> None:
        """Opportunistic hold expiry for serverless hosting.

        The long-running server has a background cleanup thread, but Vercel
        Functions do not — without this, expired reservations would linger
        in `reserved` until that order's own confirmation page polls.
        Throttled to once per 30s per server/instance and only on public
        availability/checkout traffic; failures are ignored (next request
        retries) and cleanup itself is idempotent and lock-protected.
        """
        if not (path.startswith("/api/events") or path in ("/api/checkout", "/api/test-checkout")):
            return
        now = time.monotonic()
        if now - getattr(self.server, "_rio_last_cleanup", 0.0) < 30:
            return
        try:
            self.server._rio_last_cleanup = now
        except Exception:
            return
        try:
            self.svc.cleanup_expired()
        except Exception:
            pass

    # -- simulated-checkout abuse throttle (test-checkout route only) -------
    _TEST_CHECKOUT_LIMIT = 10
    _TEST_CHECKOUT_WINDOW = 600.0

    def _test_checkout_state(self):
        lock = getattr(self.server, "_test_checkout_lock", None)
        hist = getattr(self.server, "_test_checkout_hist", None)
        if lock is None or hist is None:
            lock = threading.Lock()
            hist = {}
            try:
                self.server._test_checkout_lock = lock
                self.server._test_checkout_hist = hist
            except Exception:
                pass
        return lock, hist

    def _test_checkout_rate_limited(self, ip: str) -> bool:
        lock, hist = self._test_checkout_state()
        now = time.monotonic()
        with lock:
            recent = [t for t in hist.get(ip, []) if now - t < self._TEST_CHECKOUT_WINDOW]
            if recent:
                hist[ip] = recent
            else:
                hist.pop(ip, None)
            return len(recent) >= self._TEST_CHECKOUT_LIMIT

    def _test_checkout_record(self, ip: str) -> None:
        lock, hist = self._test_checkout_state()
        with lock:
            hist.setdefault(ip, []).append(time.monotonic())

    # -- API routing -------------------------------------------------------
    def _handle_api(self, method: str, path: str, query: dict) -> None:
        svc = self.svc
        base = self._base_url()
        self._maybe_cleanup(path)

        if path == "/healthz" and method == "GET":
            self._json(200, {"ok": True, "time": db.now_iso()})
            return

        # ---- public API ---------------------------------------------------
        if path == "/api/config" and method == "GET":
            self._json(200, svc.public_config())
            return
        if path == "/api/events" and method == "GET":
            self._json(200, {"events": svc.list_public_events()})
            return
        m = re.fullmatch(r"/api/events/([^/]+)", path)
        if m and method == "GET":
            self._json(200, {"event": svc.get_public_event(m.group(1))})
            return
        if path == "/api/checkout" and method == "POST":
            # Everything that changes state must come from our own pages.
            self._check_origin()
            payload = self._read_json()
            key = self.headers.get("X-Idempotency-Key") or payload.get("checkoutKey") or ""
            order, replayed = svc.checkout(payload, key, base)
            self._json(200 if replayed else 201, {"order": order, "replayed": replayed})
            return
        if path == "/api/test-checkout" and method == "POST":
            # Simulated checkout: only available while real payments are
            # off; creates a flagged simulated order + tickets, charges nothing.
            # Lightweight per-connection throttle on NEW orders only, so
            # idempotent retries (replays) are never blocked by their own
            # earlier attempt. The real Snippe checkout is unaffected.
            self._check_origin()
            ip = self._client_ip()
            if self._test_checkout_rate_limited(ip):
                raise ApiError(429, "Too many booking attempts from this connection. Please wait a few minutes and try again.", "rate_limited")
            payload = self._read_json()
            key = self.headers.get("X-Idempotency-Key") or payload.get("checkoutKey") or ""
            order, replayed = svc.test_checkout(payload, key, base)
            if not replayed:
                self._test_checkout_record(ip)
            self._json(200 if replayed else 201, {"order": order, "replayed": replayed})
            return
        m = re.fullmatch(r"/api/orders/([^/]+)", path)
        if m and method == "GET":
            token = (query.get("t") or [""])[0]
            order = svc.get_public_order(m.group(1), token, base, reconcile=True)
            self._json(200, {"order": order})
            return
        m = re.fullmatch(r"/api/orders/([^/]+)/push", path)
        if m and method == "POST":
            self._check_origin()
            payload = self._read_json()
            order = svc.push_public_order(m.group(1), str(payload.get("t") or ""), base)
            self._json(200, {"order": order})
            return

        # ---- Snippe webhook ----------------------------------------------
        if path == "/webhooks/snippe" and method == "POST":
            raw = self._read_body(MAX_WEBHOOK_BODY)
            result = svc.handle_webhook(dict(self.headers.items()), raw)
            self._json(200, result)
            return

        # ---- admin auth ---------------------------------------------------
        if path == "/api/admin/login" and method == "POST":
            self._check_origin()
            ip = self._client_ip()
            if svc.login_throttle_blocked(ip):
                raise ApiError(429, "Too many failed sign-in attempts. Please wait a few minutes and try again.", "rate_limited")
            payload = self._read_json(64 * 1024)
            try:
                result = svc.login(payload.get("email"), payload.get("password"))
            except ApiError:
                svc.login_throttle_fail(ip)
                raise
            svc.login_throttle_clear(ip)
            self._json(
                200,
                {"ok": True, "email": result["email"], "expiresAt": result["expiresAt"]},
                {"Set-Cookie": self._session_cookie(result["token"], 8 * 60 * 60, self._is_secure())},
            )
            return
        if path == "/api/admin/logout" and method == "POST":
            self._check_origin()
            svc.logout(self._cookie_token())
            self._json(200, {"ok": True}, {"Set-Cookie": self._session_cookie("", 0, self._is_secure())})
            return
        if path == "/api/admin/me" and method == "GET":
            session = svc.get_session(self._cookie_token())
            if session:
                self._json(200, {"authenticated": True, "email": session["email"], "expiresAt": session["expiresAt"]})
            else:
                self._json(200, {"authenticated": False})
            return

        # ---- admin API (session required) ---------------------------------
        if not path.startswith("/api/admin/"):
            raise ApiError(404, "Not found.", "not_found")

        if method in ("POST", "PUT", "PATCH", "DELETE"):
            session = self._require_admin_csrf()
        else:
            session = self._require_admin()

        if path == "/api/admin/overview" and method == "GET":
            overview = svc.admin_overview()
            overview["adminEmail"] = session["email"]
            self._json(200, overview)
            return

        # events
        if path == "/api/admin/events" and method == "GET":
            self._json(200, {"events": svc.list_events()})
            return
        if path == "/api/admin/events" and method == "POST":
            payload = self._read_json()
            event = svc.create_event(payload)
            self._json(201, {"event": event})
            return
        m = re.fullmatch(r"/api/admin/events/([^/]+)", path)
        if m and method == "PUT":
            payload = self._read_json()
            self._json(200, {"event": svc.update_event(m.group(1), payload)})
            return
        if m and method == "DELETE":
            self._json(200, svc.delete_event(m.group(1)))
            return
        m = re.fullmatch(r"/api/admin/events/([^/]+)/status", path)
        if m and method == "POST":
            payload = self._read_json()
            self._json(200, {"event": svc.set_event_status(m.group(1), payload.get("status"))})
            return

        # inventory / categories
        if path == "/api/admin/categories" and method == "GET":
            event_id = (query.get("eventId") or [""])[0]
            self._json(200, {"categories": svc.list_categories(event_id)})
            return
        if path == "/api/admin/categories" and method == "POST":
            payload = self._read_json()
            event_id = str(payload.get("eventId") or "")
            if not event_id:
                raise ApiError(400, "eventId is required.", "validation_error")
            self._json(201, {"category": svc.add_category(event_id, payload)})
            return
        m = re.fullmatch(r"/api/admin/categories/([^/]+)", path)
        if m and method == "PUT":
            payload = self._read_json()
            self._json(200, {"category": svc.update_category(m.group(1), payload)})
            return
        if m and method == "DELETE":
            self._json(200, svc.delete_category(m.group(1)))
            return

        # orders
        if path == "/api/admin/orders" and method == "GET":
            orders = svc.list_admin_orders(
                (query.get("q") or [""])[0],
                (query.get("status") or [""])[0],
                (query.get("kind") or [""])[0],
                base,
            )
            self._json(200, {"orders": orders})
            return
        if path == "/api/admin/orders/manual" and method == "POST":
            payload = self._read_json()
            order = svc.admin_create_order(payload, base)
            self._json(201, {"order": order})
            return
        m = re.fullmatch(r"/api/admin/orders/([^/]+)", path)
        if m and method == "GET":
            self._json(200, {"order": svc.get_admin_order(m.group(1), base)})
            return
        m = re.fullmatch(r"/api/admin/orders/([^/]+)/push", path)
        if m and method == "POST":
            self._json(200, {"order": svc.admin_push_order(m.group(1), base)})
            return

        # settings
        if path == "/api/admin/settings" and method == "GET":
            self._json(200, {"settings": svc.get_settings(), "defaults": svc.official_defaults()})
            return
        if path == "/api/admin/settings" and method == "PUT":
            payload = self._read_json()
            values = payload.get("values") if isinstance(payload.get("values"), dict) else payload
            self._json(200, {"settings": svc.save_settings(values, bool(payload.get("confirmOfficialOverride")))})
            return
        if path == "/api/admin/settings/reset" and method == "POST":
            self._json(200, {"settings": svc.reset_settings()})
            return

        # ticket verification / check-in
        if path == "/api/admin/tickets/lookup" and method == "GET":
            token = (query.get("token") or [""])[0]
            self._json(200, svc.staff_lookup_ticket(token, base))
            return
        if path == "/api/admin/tickets/check-in" and method == "POST":
            payload = self._read_json()
            result = svc.staff_check_in(payload.get("token"), session.get("email", "staff"), base)
            self._json(200, result)
            return

        raise ApiError(404, "Not found.", "not_found")

    # -- static files ------------------------------------------------------
    def _handle_static(self, path: str) -> None:
        if "\x00" in path or "\\" in path:
            self._error(404, "Not found.", "not_found")
            return
        if path == "/":
            rel_parts: list[str] = []
        else:
            rel_parts = [p for p in path.split("/") if p != ""]
        for part in rel_parts:
            if part in (".", "..") or part.startswith(".") or part.lower() in BLOCKED_DIRS:
                self._error(404, "Not found.", "not_found")
                return
        root = Path(self.cfg.root_dir).resolve()
        target = (root.joinpath(*rel_parts)).resolve() if rel_parts else root
        if target != root and root not in target.parents:
            self._error(404, "Not found.", "not_found")
            return
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            self._error(404, "Not found.", "not_found")
            return
        suffix = target.suffix.lower()
        if suffix in BLOCKED_SUFFIXES or target.name.startswith(".") or target.name.lower().startswith("server"):
            self._error(404, "Not found.", "not_found")
            return
        # The server's own directory and docs/package files never leave the disk.
        try:
            rel = target.relative_to(root).as_posix().lower()
        except ValueError:
            self._error(404, "Not found.", "not_found")
            return
        if rel.startswith("server/") or "/.git" in ("/" + rel) or rel.endswith(".md"):
            self._error(404, "Not found.", "not_found")
            return
        try:
            data = target.read_bytes()
        except OSError:
            self._error(404, "Not found.", "not_found")
            return
        ctype = CONTENT_TYPES.get(suffix) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        cache = "no-cache" if suffix in (".html", ".js", ".css", ".json", ".webmanifest") else "public, max-age=3600"
        self._send(200, data, ctype, cache=cache)


def build_server(cfg=None) -> RioServer:
    cfg = cfg or load_config()
    db.init_database(cfg)
    service = Service(cfg)
    message = service.bootstrap_admin()
    server = RioServer((cfg.host, cfg.port), cfg, service)
    server.admin_bootstrap_message = message  # type: ignore[attr-defined]
    return server


def main() -> int:
    try:
        cfg = load_config()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    try:
        server = build_server(cfg)
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    msg = getattr(server, "admin_bootstrap_message", "")
    if msg.startswith("DISABLED"):
        print("WARNING: admin login is disabled. " + msg, file=sys.stderr)
        print("Set ADMIN_EMAIL and ADMIN_PASSWORD environment variables, then restart.", file=sys.stderr)
    else:
        print(f"[rio] {msg}")
    if not cfg.public_base_url:
        print("[rio] PUBLIC_BASE_URL is not set. Using the request Host header for links; set a public HTTPS URL in production.", file=sys.stderr)
    if cfg.payments_enabled and not cfg.webhook_enabled:
        print("[rio] WARNING: SNIPPE_WEBHOOK_SECRET is not set. Online payments are enabled but webhooks will be rejected until it is configured.", file=sys.stderr)
    server.start_background()
    host, port = server.server_address[:2]
    print(f"[rio] Rio de Janeiro ticketing server listening on http://{host}:{port}")
    print(f"[rio] Snippe mode: {cfg.snippe_mode}; online payments {'ENABLED' if cfg.payments_enabled else 'disabled'}; "
          f"webhook {'verified' if cfg.webhook_enabled else 'not configured'}")
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\n[rio] Shutting down…")
    finally:
        server.stop_background()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
