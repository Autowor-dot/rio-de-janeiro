"""Local Snippe-compatible mock used ONLY by the automated tests.

It implements the documented Snippe mobile-money endpoints and sandbox
behaviours so the ticketing system can be exercised end-to-end without any
real API key, real phone number or real money:

* ``POST /v1/payments`` (Bearer auth, Idempotency-Key rules, amount/phone
  validation, sandbox outcome by the last digit of the phone number)
* ``GET /v1/payments/{reference}``
* ``POST /v1/payments/{reference}/push``
* signed webhook delivery (``X-Webhook-Timestamp`` / ``X-Webhook-Signature``)

It is never imported by the production server.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

API_VERSION = "2026-01-25"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _norm_phone(raw) -> str | None:
    import re
    s = re.sub(r"[\s\-().]", "", str(raw or ""))
    if s.startswith("+"):
        s = s[1:]
    if re.fullmatch(r"0[67]\d{8}", s):
        s = "255" + s[1:]
    if not re.fullmatch(r"255[67]\d{8}", s):
        return None
    return s


def provider_for_phone(phone: str) -> str:
    prefix = phone[3:5]
    if prefix in ("74", "75", "76"):
        return "mpesa"
    if prefix in ("78", "79"):
        return "airtel"
    if prefix in ("71", "65", "67"):
        return "mixx"
    if prefix == "62":
        return "halopesa"
    return "mpesa"


class MockSnippe:
    def __init__(self, api_key="snp_test_mock_key", webhook_secret="whsec_test_mock_secret", host="127.0.0.1", port=0):
        self.api_key = api_key
        self.webhook_secret = webhook_secret
        self.lock = threading.RLock()
        self.payments: dict[str, dict] = {}
        self.idempotency: dict[str, dict] = {}
        self.webhook_log: list[dict] = []
        self.payment_requests: list[dict] = []
        self.push_fails = False
        self.push_fail_code = "PAY_001"
        self.push_calls: list[str] = []
        self.complete_delay = 0.25
        self.delay_digit_3 = 0.8
        self.fail_delay = 0.1
        self.ttl_seconds = 600.0
        self.expire_digit_1 = True
        self.paused_phones: set[str] = set()
        self.enforce_duplicate_window = True
        self.duplicate_window_seconds = 90.0
        self.mode = "sandbox"

        mock = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                pass

            def _json(self, status, payload):
                body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _error(self, status, message, error_code="", code="error"):
                self._json(status, {"status": "error", "code": status, "error_code": error_code or code, "message": message})

            def _auth(self):
                if self.headers.get("Authorization") != f"Bearer {mock.api_key}":
                    self._error(401, "Invalid or missing API key.", "AUTH_007")
                    return False
                return True

            def _body(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                if not raw:
                    return {}
                return json.loads(raw.decode("utf-8"))

            def do_GET(self):
                if not self.path.startswith("/v1/payments/"):
                    self._error(404, "Not found", "NOT_FOUND")
                    return
                if not self._auth():
                    return
                ref = self.path.split("/v1/payments/", 1)[1].split("?")[0]
                with mock.lock:
                    pay = mock.payments.get(ref)
                    if not pay:
                        self._error(404, "Payment not found.", "NOT_FOUND")
                        return
                    data = mock._data(pay, webhook=False)
                self._json(200, {"status": "success", "code": 200, "data": data})

            def do_POST(self):
                path = self.path.split("?")[0]
                if not self._auth():
                    return
                try:
                    body = self._body()
                except Exception:
                    self._error(400, "Invalid JSON body.", "validation_error")
                    return
                if path == "/v1/payments":
                    mock._handle_create(self, body)
                elif path.startswith("/v1/payments/") and path.endswith("/push"):
                    ref = path[len("/v1/payments/"):-len("/push")]
                    mock._handle_push(self, ref, body)
                else:
                    self._error(404, "Not found", "NOT_FOUND")

        self.server = ThreadingHTTPServer((host, port), Handler)
        self.server.daemon_threads = True
        self.host, self.port = self.server.server_address[:2]
        self.base_url = f"http://{self.host}:{self.port}"
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._scheduler: threading.Thread | None = None

    # -- lifecycle ---------------------------------------------------------
    def start(self):
        if self._thread:
            return self
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()
        self._scheduler = threading.Thread(target=self._schedule_loop, daemon=True)
        self._scheduler.start()
        return self

    def stop(self):
        if getattr(self, "_stopped", False):
            return
        self._stopped = True
        self._stop.set()
        self.server.shutdown()
        self.server.server_close()

    # -- helpers -----------------------------------------------------------
    def _data(self, pay, webhook=False, extra=None):
        data = {
            "amount": {"currency": "TZS", "value": pay["amount"]},
            "api_version": API_VERSION,
            "created_at": pay["created_at"],
            "expires_at": pay["expires_at"],
            "object": "payment",
            "payment_type": "mobile",
            "reference": pay["reference"],
            "status": pay["status"],
            "metadata": pay["metadata"],
            "channel": None if not pay["channel_sent"] else {"provider": pay["provider"], "type": "mobile_money"},
        }
        if pay["completed_at"]:
            data["completed_at"] = pay["completed_at"]
        if pay["failure_code"]:
            data["failure_code"] = pay["failure_code"]
        if pay["failure_reason"]:
            data["failure_reason"] = pay["failure_reason"]
        if webhook:
            data["external_reference"] = pay.get("external_reference")
            data["settlement"] = {"gross": pay["amount"], "fees": 0, "net": pay["amount"]}
            data["channel"] = {"type": "mobile_money", "provider": pay["provider"]}
            data["customer"] = {
                "phone": pay["phone"],
                "name": f"{pay['customer'].get('firstname', '')} {pay['customer'].get('lastname', '')}".strip(),
                "email": pay["customer"].get("email", ""),
            }
        if extra:
            data.update(extra)
        return data

    def _handle_create(self, handler, body):
        key = handler.headers.get("Idempotency-Key") or ""
        if not key:
            handler._error(400, "Idempotency-Key header is required.", "validation_error")
            return
        if len(key) > 30:
            handler._error(500, "Idempotency key is too long.", "PAY_001")
            return
        raw_hash = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with self.lock:
            cached = self.idempotency.get(key)
            if cached:
                if cached["hash"] != raw_hash:
                    handler._error(422, "Idempotency key was already used with a different request body.", "idempotency_conflict")
                    return
                handler._json(cached["status"], cached["body"])
                return

            payment_type = body.get("payment_type")
            if payment_type != "mobile":
                handler._error(400, "payment_type must be 'mobile'.", "validation_error")
                return
            details = body.get("details") or {}
            amount = details.get("amount")
            currency = details.get("currency")
            if not isinstance(amount, int) or isinstance(amount, bool) or amount < 500:
                handler._error(400, "details.amount must be an integer of at least 500.", "validation_error")
                return
            if currency != "TZS":
                handler._error(400, "Only TZS is supported.", "validation_error")
                return
            phone = _norm_phone(body.get("phone_number"))
            if not phone:
                handler._error(400, "phone_number must be a valid Tanzanian mobile number.", "validation_error")
                return
            customer = body.get("customer") or {}
            if not customer.get("firstname") or not customer.get("lastname") or not customer.get("email"):
                handler._error(400, "customer.firstname, lastname and email are required.", "validation_error")
                return
            if not body.get("webhook_url") or not str(body.get("webhook_url")).startswith(("http://", "https://")):
                handler._error(400, "webhook_url is required.", "validation_error")
                return
            # The documented API has no provider field. Reject one if a client invents it.
            if "provider" in body or "network" in body:
                handler._error(400, "Unknown field: Snippe routes mobile money by phone number.", "validation_error")
                return
            now = time.time()
            if self.enforce_duplicate_window:
                for other in self.payments.values():
                    if other["phone"] == phone and other["amount"] == amount and now - other["created_ts"] < self.duplicate_window_seconds:
                        handler._error(409, "A payment with the same phone number and amount is already in progress.", "PAY_002")
                        return

            reference = "pay_" + secrets.token_hex(12)
            created = _now()
            expires = created + timedelta(seconds=self.ttl_seconds)
            pay = {
                "reference": reference,
                "amount": amount,
                "currency": currency,
                "phone": phone,
                "customer": dict(customer),
                "metadata": body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
                "webhook_url": body["webhook_url"],
                "status": "pending",
                "created_at": _iso(created),
                "created_ts": now,
                "expires_at": _iso(expires),
                "expires_ts": created.timestamp() + self.ttl_seconds,
                "completed_at": None,
                "failure_code": None,
                "failure_reason": None,
                "provider": provider_for_phone(phone),
                "channel_sent": False,
                "due_at": None,
                "terminal_event": None,
                "terminal_emitted": False,
                "external_reference": None,
                "body_keys": sorted(body.keys()),
            }
            self.payments[reference] = pay
            self.payment_requests.append({"body": body, "headers": dict(handler.headers.items()), "reference": reference})
            self._plan_outcome(pay)
            data = self._data(pay, webhook=False)
            resp = {"status": "success", "code": 201, "data": data}
            self.idempotency[key] = {"hash": raw_hash, "status": 201, "body": resp}
        handler._json(201, resp)

    def _plan_outcome(self, pay):
        """Sandbox outcomes are chosen by the last digit of the phone number."""
        if pay["phone"] in self.paused_phones:
            return
        digit = pay["phone"][-1]
        now = time.time()
        if pay["amount"] > 5_000_000:
            pay.update(due_at=now + self.fail_delay, terminal_event="payment.failed",
                       failure_code="PAY_006", failure_reason="The amount exceeds the mobile-money transaction limit.")
        elif digit == "0":
            pay.update(due_at=now + self.fail_delay, terminal_event="payment.failed",
                       failure_code="PAY_003", failure_reason="Insufficient balance in the mobile money wallet.")
        elif digit == "1":
            if self.expire_digit_1:
                pay.update(due_at=pay["expires_ts"], terminal_event="payment.cancelled",
                           failure_code="PAY_001", failure_reason="No response from the customer — the payment request expired.")
        elif digit == "2":
            pay.update(due_at=now + self.fail_delay, terminal_event="payment.failed",
                       failure_code="PAY_004", failure_reason="The customer cancelled the payment prompt.")
        elif digit == "3":
            pay.update(due_at=now + self.delay_digit_3, terminal_event="payment.completed")
        else:
            pay.update(due_at=now + self.complete_delay, terminal_event="payment.completed")

    def _handle_push(self, handler, ref, body):
        with self.lock:
            self.push_calls.append(ref)
            pay = self.payments.get(ref)
            if not pay:
                handler._error(404, "Payment not found.", "NOT_FOUND")
                return
            if pay["status"] != "pending":
                handler._error(400, "Payment is not pending.", "VAL_002")
                return
            if self.push_fails:
                handler._error(400, "This network does not support pushing a USSD prompt.", self.push_fail_code)
                return
            pay["channel_sent"] = True
            resp = {
                "status": "success", "code": 200, "message": "USSD push sent",
                "data": {"reference": ref, "external_reference": None, "status": "pending", "phone": _norm_phone(body.get("phone")) or pay["phone"]},
            }
        handler._json(200, resp)

    # -- scheduler / webhooks ---------------------------------------------
    def _schedule_loop(self):
        while not self._stop.is_set():
            due = []
            with self.lock:
                now = time.time()
                for pay in self.payments.values():
                    if pay["status"] in ("pending", "processing") and not pay["terminal_emitted"] and pay["due_at"] and now >= pay["due_at"]:
                        due.append((pay["reference"], pay["terminal_event"]))
            for ref, event_type in due:
                try:
                    self.emit_payment_event(ref, event_type)
                except Exception:
                    pass
            self._stop.wait(0.03)

    def emit_payment_event(self, reference: str, event_type: str, *, failure_code=None, failure_reason=None, extra=None):
        """Move a payment to its terminal state and deliver the signed webhook."""
        with self.lock:
            pay = self.payments[reference]
            if pay["terminal_emitted"] and event_type != "payment.reversed":
                return None
            target = {"payment.completed": "completed", "payment.failed": "failed", "payment.cancelled": "cancelled",
                      "payment.reversed": "reversed", "payment.processing": "processing"}.get(event_type)
            if target is None:
                raise ValueError(f"Unsupported event type: {event_type}")
            if target in ("completed", "failed", "cancelled", "reversed"):
                pay["status"] = target
                pay["terminal_emitted"] = target != "reversed" or pay["status"] == "reversed"
                pay["channel_sent"] = True
                if target == "completed":
                    pay["completed_at"] = _iso(_now())
                    pay["failure_code"] = None
                    pay["failure_reason"] = None
                elif target in ("failed", "cancelled"):
                    pay["failure_code"] = failure_code or pay["failure_code"]
                    pay["failure_reason"] = failure_reason or pay["failure_reason"]
                    pay["completed_at"] = None
            envelope = {
                "id": "evt_" + secrets.token_hex(12),
                "type": event_type,
                "livemode": self.mode == "live",
                "api_version": API_VERSION,
                "created_at": _iso(_now()),
                "data": self._data(pay, webhook=True, extra=extra),
            }
        status, body = self.deliver_webhook(envelope, webhook_url=pay["webhook_url"])
        return {"envelope": envelope, "http_status": status, "body": body}

    def deliver_webhook(self, envelope: dict, *, raw: bytes | None = None, timestamp: str | None = None,
                        secret: str | None = None, signature: str | None = None, webhook_url: str | None = None):
        body = raw if raw is not None else json.dumps(envelope, separators=(",", ":")).encode("utf-8")
        ts = str(int(time.time())) if timestamp is None else str(timestamp)
        sec = self.webhook_secret if secret is None else secret
        if signature is None:
            sig = hmac.new(sec.encode("utf-8"), ts.encode("utf-8") + b"." + body, hashlib.sha256).hexdigest()
        else:
            sig = signature
        url = webhook_url
        if url is None:
            # Use the most recent payment's webhook URL when none is supplied.
            with self.lock:
                for pay in reversed(list(self.payments.values())):
                    if pay["metadata"].get("order_id") and envelope.get("data", {}).get("reference") == pay["reference"]:
                        url = pay["webhook_url"]
                        break
            if url is None and self.payment_requests:
                url = self.payment_requests[-1]["body"].get("webhook_url")
        if not url:
            return 0, None
        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("User-Agent", "Snippe-Webhook/1.0")
        req.add_header("X-Webhook-Event", str((envelope or {}).get("type", "")))
        req.add_header("X-Webhook-Timestamp", ts)
        req.add_header("X-Webhook-Signature", sig)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                status = resp.status
                text = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            status = exc.code
            text = exc.read().decode("utf-8", "replace")
        except Exception as exc:
            status = 0
            text = str(exc)
        try:
            parsed = json.loads(text) if text else None
        except ValueError:
            parsed = text
        raw_text = body.decode("utf-8", "replace")
        env_safe = envelope if isinstance(envelope, dict) else {}
        with self.lock:
            self.webhook_log.append({
                "url": url, "status": status, "body": parsed, "event": env_safe.get("type"), "id": env_safe.get("id"),
                "ref": (env_safe.get("data") or {}).get("reference"), "raw": raw_text, "timestamp": ts, "signature": sig,
                "webhook_url": url,
            })
        return status, parsed

    def last_webhook_for(self, reference: str) -> dict | None:
        """Return the most recent signed webhook attempt for a payment reference."""
        with self.lock:
            for entry in reversed(self.webhook_log):
                if entry.get("ref") == reference:
                    return entry
            return None
