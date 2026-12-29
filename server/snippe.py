"""Snippe API client and webhook signature verification.

Follows the official Snippe documentation (API version 2026-01-25):

* Auth: ``Authorization: Bearer snp_...`` against ``https://api.snippe.sh``.
* Mobile money: ``POST /v1/payments`` with ``payment_type: "mobile"``,
  ``details: {amount: <int TZS>, currency: "TZS"}``, ``phone_number``:
  ``255XXXXXXXXX``, ``customer: {firstname, lastname, email}``,
  ``webhook_url`` and optional ``metadata``. There is NO provider/network
  field in the documented request: Snippe routes the USSD push using the
  phone number itself.
* ``Idempotency-Key`` header (max 30 characters, valid 24 h).
* ``GET /v1/payments/{reference}`` for the authoritative status.
* ``POST /v1/payments/{reference}/push`` to re-send the USSD prompt.
* Webhooks: signature = hex(HMAC-SHA256(signing_key, "{timestamp}.{raw_body}")),
  compared in constant time; timestamps older than 5 minutes are rejected.

No API key or signing secret lives in this file. They are passed in from the
environment by ``config.py``.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

WEBHOOK_TOLERANCE_SECONDS = 300


class SnippeError(Exception):
    """A definitive error response from Snippe (HTTP 4xx)."""

    def __init__(self, status: int, message: str, error_code: str = "", payload: Any = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.error_code = error_code or ""
        self.payload = payload


class SnippeUnavailable(Exception):
    """Network failure, timeout or 5xx/429 after retries — outcome unknown."""


def verify_webhook_signature(secret: str, timestamp: str | None, signature: str | None, raw_body: bytes):
    """Verify Snippe's X-Webhook-Timestamp / X-Webhook-Signature headers.

    Returns ``(ok, reason)``. ``raw_body`` must be the exact bytes received.
    """
    if not secret:
        return False, "signing secret is not configured"
    if not timestamp or not signature:
        return False, "missing signature headers"
    ts = str(timestamp).strip()
    try:
        ts_int = int(ts)
    except ValueError:
        return False, "invalid timestamp"
    now = int(time.time())
    if abs(now - ts_int) > WEBHOOK_TOLERANCE_SECONDS:
        return False, "timestamp outside the allowed window"
    message = ts.encode("utf-8") + b"." + raw_body
    expected = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    provided = str(signature).strip().lower()
    if not hmac.compare_digest(expected, provided):
        return False, "signature mismatch"
    return True, "ok"


def sign_webhook_payload(secret: str, timestamp: str, raw_body: bytes) -> str:
    """Compute the signature Snippe would send (used by tests and the mock)."""
    message = str(timestamp).encode("utf-8") + b"." + raw_body
    return hmac.new(str(secret).encode("utf-8"), message, hashlib.sha256).hexdigest()


class SnippeClient:
    def __init__(self, api_key: str, base_url: str = "https://api.snippe.sh", timeout: float = 20.0):
        self.api_key = api_key or ""
        self.base_url = (base_url or "https://api.snippe.sh").rstrip("/")
        self.timeout = float(timeout)

    # -- low level ---------------------------------------------------------
    def _raw_request(self, method: str, path: str, body=None, idempotency_key: str | None = None):
        url = self.base_url + path
        data = None
        if body is not None:
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.api_key}")
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "RioDeJaneiroTicketing/1.0")
        if method in ("POST", "PUT", "PATCH"):
            req.add_header("Content-Type", "application/json")
        if idempotency_key:
            req.add_header("Idempotency-Key", idempotency_key)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
                status = resp.status
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read()
            except Exception:  # pragma: no cover - defensive
                raw = b""
            status = exc.code
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SnippeUnavailable(str(getattr(exc, "reason", exc))) from exc
        payload = None
        if raw:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                payload = {"raw": raw[:500].decode("utf-8", "replace")}
        return status, payload

    @staticmethod
    def _error_from(status: int, payload) -> SnippeError:
        payload = payload if isinstance(payload, dict) else {}
        message = str(payload.get("message") or f"Snippe returned HTTP {status}")
        code = str(payload.get("error_code") or "")
        return SnippeError(status, message, code, payload)

    @staticmethod
    def _validate_bearer_header(key: str) -> None:
        if not key:
            raise SnippeError(401, "Snippe API key is not configured.", "AUTH_007")

    # -- public API --------------------------------------------------------
    def create_payment(self, body: dict, idempotency_key: str) -> dict:
        """Create a mobile-money payment. Returns the ``data`` object.

        Retries with the SAME idempotency key on network errors, 429 and 5xx
        (Snippe caches the response per key for 24 h, so a retry after an
        ambiguous failure cannot create a duplicate payment).
        """
        self._validate_bearer_header(self.api_key)
        if len(idempotency_key) > 30:
            raise ValueError("Snippe Idempotency-Key must be 30 characters or fewer.")
        delays = (0.4, 1.2)
        last_reason = "request failed"
        for attempt in range(3):
            try:
                status, payload = self._raw_request("POST", "/v1/payments", body, idempotency_key)
            except SnippeUnavailable as exc:
                last_reason = str(exc)
                if attempt < len(delays):
                    time.sleep(delays[attempt])
                    continue
                raise SnippeUnavailable(last_reason) from exc
            if 200 <= status < 300:
                data = payload.get("data") if isinstance(payload, dict) else None
                if not isinstance(data, dict) or not data.get("reference"):
                    raise SnippeUnavailable("Snippe response did not include a payment reference.")
                return data
            if status == 429 or status >= 500:
                last_reason = f"Snippe returned HTTP {status}"
                if attempt < len(delays):
                    time.sleep(delays[attempt])
                    continue
                raise SnippeUnavailable(last_reason)
            raise self._error_from(status, payload)
        raise SnippeUnavailable(last_reason)

    def get_payment(self, reference: str) -> dict:
        """Authoritative payment status. Returns the ``data`` object."""
        self._validate_bearer_header(self.api_key)
        path = "/v1/payments/" + urllib.parse.quote(str(reference), safe="")
        last_reason = "request failed"
        for attempt in range(2):
            try:
                status, payload = self._raw_request("GET", path)
            except SnippeUnavailable as exc:
                last_reason = str(exc)
                if attempt == 0:
                    time.sleep(0.25)
                    continue
                raise
            if 200 <= status < 300:
                data = payload.get("data") if isinstance(payload, dict) else None
                if not isinstance(data, dict):
                    raise SnippeUnavailable("Snippe status response was empty.")
                return data
            if status == 429 or status >= 500:
                last_reason = f"Snippe returned HTTP {status}"
                if attempt == 0:
                    time.sleep(0.25)
                    continue
                raise SnippeUnavailable(last_reason)
            raise self._error_from(status, payload)
        raise SnippeUnavailable(last_reason)

    def push_payment(self, reference: str) -> dict:
        """Ask Snippe to resend the USSD prompt. Raises SnippeError on 4xx."""
        self._validate_bearer_header(self.api_key)
        path = "/v1/payments/" + urllib.parse.quote(str(reference), safe="") + "/push"
        status, payload = self._raw_request("POST", path, None)
        if 200 <= status < 300:
            return payload if isinstance(payload, dict) else {}
        raise self._error_from(status, payload)
