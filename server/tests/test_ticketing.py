"""End-to-end backend tests for the Rio de Janeiro ticketing server.

Run from the project root:

    python server/tests/test_ticketing.py

The suite starts a local Snippe-compatible mock (server/mock_snippe.py) and a
real server subprocess backed by a temporary SQLite database. No real API key,
real phone number or real money is involved.
"""
from __future__ import annotations

import concurrent.futures
import copy
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from server.config import load_config  # noqa: E402
from server.mock_snippe import MockSnippe  # noqa: E402

ADMIN_EMAIL = "rio@gmail.com"
ADMIN_PASSWORD = "12345"
API_KEY = "snp_test_mock_key_123"
WEBHOOK_SECRET = "whsec_test_mock_secret_123"


class Resp:
    def __init__(self, status, body, raw, headers):
        self.status = status
        self.body = body
        self.raw = raw
        self.headers = headers

    @property
    def text(self):
        return self.raw.decode("utf-8", "replace")


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def request(method, url, body=None, headers=None, raw=None, timeout=20):
    data = raw
    hdrs = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method)
    for k, v in hdrs.items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_body = resp.read()
            status = resp.status
            resp_headers = dict(resp.headers.items())
    except urllib.error.HTTPError as exc:
        raw_body = exc.read()
        status = exc.code
        resp_headers = dict(exc.headers.items())
        exc.close()
    parsed = None
    if raw_body:
        try:
            parsed = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            parsed = None
    return Resp(status, parsed, raw_body, resp_headers)


class TicketingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="rio-ticketing-test-"))
        cls.db_path = cls.tmp / "test.sqlite3"
        cls.mock = MockSnippe(api_key=API_KEY, webhook_secret=WEBHOOK_SECRET).start()
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = os.environ.copy()
        env.update({
            "RIO_HOST": "127.0.0.1",
            "RIO_PORT": str(cls.port),
            "RIO_DB_PATH": str(cls.db_path),
            "ADMIN_EMAIL": ADMIN_EMAIL,
            "ADMIN_PASSWORD": ADMIN_PASSWORD,
            "SNIPPE_API_KEY": API_KEY,
            "SNIPPE_WEBHOOK_SECRET": WEBHOOK_SECRET,
            "SNIPPE_BASE_URL": cls.mock.base_url,
            "PUBLIC_BASE_URL": cls.base,
            "PAYMENT_TTL_SECONDS": "10",
            "RESERVATION_GRACE_SECONDS": "0",
            "EXPIRY_GRACE_SECONDS": "0",
            "CLEANUP_INTERVAL_SECONDS": "1",
            "SNIPPE_TIMEOUT_SECONDS": "4",
            "SNIPPE_MODE": "sandbox",
        })
        cls.log_path = cls.tmp / "server.log"
        cls.log_file = open(cls.log_path, "wb")
        cls.proc = subprocess.Popen([sys.executable, str(ROOT / "server" / "app.py")], cwd=str(ROOT), env=env,
                                    stdout=cls.log_file, stderr=subprocess.STDOUT)
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                r = request("GET", cls.base + "/healthz", timeout=2)
                if r.status == 200:
                    break
            except Exception:
                pass
            if cls.proc.poll() is not None:
                break
            time.sleep(0.15)
        else:
            raise RuntimeError("server did not start: " + cls.log_path.read_text("utf-8", "replace"))
        if cls.proc.poll() is not None:
            raise RuntimeError("server exited early: " + cls.log_path.read_text("utf-8", "replace"))
        cls.token = ""
        cls.seq = 0
        cls.event_seq = 0
        cls.admin_login()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.proc.terminate()
            cls.proc.wait(timeout=10)
        except Exception:
            try:
                cls.proc.kill()
            except Exception:
                pass
        try:
            cls.log_file.close()
        except Exception:
            pass
        try:
            cls.mock.stop()
        except Exception:
            pass
        if os.environ.get("RIO_KEEP_TEST_TMP") != "1":
            shutil.rmtree(cls.tmp, ignore_errors=True)
        else:
            print("Kept test dir:", cls.tmp)

    # ------------------------------------------------------------------ helpers
    @classmethod
    def admin_login(cls):
        r = request("POST", cls.base + "/api/admin/login", {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, {"Origin": cls.base})
        assert r.status == 200, (r.status, r.text)
        cookie = r.headers.get("Set-Cookie", "")
        cls.token = cookie.split(";", 1)[0].split("=", 1)[1]

    def admin(self, method, path, body=None, csrf=True, headers=None):
        hdrs = {"Cookie": f"rio_admin={self.token}", "Origin": self.base}
        if csrf and method in ("POST", "PUT", "PATCH", "DELETE"):
            hdrs["X-Requested-With"] = "rio-admin"
        if headers:
            hdrs.update(headers)
        return request(method, self.base + path, body, hdrs)

    def pub(self, method, path, body=None, headers=None):
        return request(method, self.base + path, body, headers)

    def next_phone(self, last_digit="4", pause=False):
        type(self).seq += 1
        local = f"074{self.seq:06d}{last_digit}"  # 10 digits, ends with last_digit
        norm = "255" + local[1:]
        if pause:
            self.mock.paused_phones.add(norm)
        return local

    def create_event(self, categories=None, title=None, publish=True, **extra):
        type(self).event_seq += 1
        title = title or f"Test Night {self.event_seq} {uuid.uuid4().hex[:5]}"
        future = (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%d")
        payload = {
            "title": title,
            "description": "An automated test event for the ticketing system.",
            "poster": "",
            "posterAlt": title,
            "date": future,
            "startTime": "21:00",
            "endTime": "03:00",
            "venue": "Hamugembe, Bukoba, Kagera, Tanzania",
            "category": "Nightlife",
            "status": "draft",
            "archiveAsPast": False,
            "tickets": categories or [
                {"name": "Normal", "description": "Standard entry", "priceTZS": 5000, "quantity": 5, "salesCloseDate": ""},
                {"name": "VIP", "description": "VIP area", "priceTZS": 15000, "quantity": 2, "salesCloseDate": ""},
                {"name": "VVIP", "description": "Table service", "priceTZS": 50000, "quantity": 1, "salesCloseDate": ""},
            ],
            "payment": {"enabled": False, "instructions": "", "recipientName": "", "phoneNumber": "", "methodLabel": ""},
        }
        payload.update(extra)
        r = self.admin("POST", "/api/admin/events", payload)
        self.assertEqual(r.status, 201, r.text)
        ev = r.body["event"]
        if publish:
            r = self.admin("POST", f"/api/admin/events/{ev['id']}/status", {"status": "published"})
            self.assertEqual(r.status, 200, r.text)
            ev = r.body["event"]
        return ev

    def category(self, event, name):
        for t in event["tickets"]:
            if t["name"] == name:
                return t
        raise AssertionError(f"no category {name} in {[t['name'] for t in event['tickets']]}")

    def checkout(self, event_id, items, *, phone=None, last_digit="4", pause=False, full_name="Amina Juma",
                 email="amina@example.com", network="", key=None, raw_items=False):
        phone = phone or self.next_phone(last_digit, pause)
        payload_items = items if raw_items else [{"categoryId": cid, "qty": qty} for cid, qty in items]
        key = key or ("ck-" + uuid.uuid4().hex)
        payload = {
            "eventId": event_id,
            "items": payload_items,
            "customer": {"fullName": full_name, "phone": phone, "email": email},
            "network": network,
        }
        return self.pub("POST", "/api/checkout", payload, {"X-Idempotency-Key": key, "Origin": self.base}), key, phone

    def public_event(self, event_id):
        r = self.pub("GET", f"/api/events/{event_id}")
        self.assertEqual(r.status, 200, r.text)
        return r.body["event"]

    def public_order(self, ref, token):
        r = self.pub("GET", f"/api/orders/{ref}?t={token}")
        return r

    def admin_order(self, ref):
        r = self.admin("GET", f"/api/admin/orders/{ref}")
        self.assertEqual(r.status, 200, r.text)
        return r.body["order"]

    def admin_stats(self):
        r = self.admin("GET", "/api/admin/overview")
        self.assertEqual(r.status, 200, r.text)
        return r.body["stats"]

    def webhook_envelope(self, payment_ref, event_type, *, overrides=None, livemode=False, event_id=None):
        with self.mock.lock:
            data = copy.deepcopy(self.mock._data(self.mock.payments[payment_ref], webhook=True))
        status = {"payment.completed": "completed", "payment.failed": "failed", "payment.cancelled": "cancelled",
                  "payment.reversed": "reversed"}[event_type]
        data["status"] = status
        if status == "completed":
            data["completed_at"] = now_iso()
            data.pop("failure_code", None)
            data.pop("failure_reason", None)
        if overrides:
            data.update(overrides)
        return {
            "id": event_id or ("evt_test_" + uuid.uuid4().hex),
            "type": event_type,
            "livemode": livemode,
            "api_version": "2026-01-25",
            "created_at": now_iso(),
            "data": data,
        }

    def deliver(self, envelope, *, raw=None, timestamp=None, secret=None, signature=None):
        return self.mock.deliver_webhook(envelope, raw=raw, timestamp=timestamp, secret=secret, signature=signature, webhook_url=self.base + "/webhooks/snippe")

    def wait_for(self, fn, timeout=10.0, interval=0.15, msg="condition not met"):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = fn()
            if last:
                return last
            time.sleep(interval)
        raise AssertionError(f"{msg} (last={last!r})")

    def wait_order(self, ref, token, statuses, timeout=10.0):
        if isinstance(statuses, str):
            statuses = (statuses,)
        return self.wait_for(lambda: (lambda r: r.body["order"] if r.status == 200 and r.body["order"]["status"] in statuses else None)(self.public_order(ref, token)),
                             timeout=timeout, msg=f"order {ref} never reached {statuses}")

    def emit(self, payment_ref, event_type, **kwargs):
        result = self.mock.emit_payment_event(payment_ref, event_type, **kwargs)
        self.assertIsNotNone(result, "mock did not emit event")
        return result

    def mark_paid_silently(self, payment_ref):
        """Change the mock's status without delivering a webhook (tests polling fallback)."""
        with self.mock.lock:
            pay = self.mock.payments[payment_ref]
            pay.update(status="completed", completed_at=now_iso(), terminal_emitted=True, channel_sent=True, due_at=None)

    # ------------------------------------------------------------------ 01 access & static security
    def test_01_static_and_secret_exposure(self):
        r = self.pub("GET", "/")
        self.assertEqual(r.status, 200)
        self.assertIn(b"Rio de Janeiro", r.raw)
        for path in ["/server/app.py", "/server/config.py", "/server/data/rio.sqlite3", "/server/tests/test_ticketing.py",
                     "/.env", "/TICKETING-SETUP.md", "/EVENTS-ADMIN-GUIDE.md", "/assets/../server/app.py",
                     "/%2e%2e/server/config.py", "/server/mock_snippe.py", "/server/__pycache__/db.cpython-312.pyc"]:
            rr = self.pub("GET", path)
            self.assertEqual(rr.status, 404, f"{path} should be blocked, got {rr.status}")
        r = self.pub("GET", "/api/config")
        self.assertEqual(r.status, 200)
        text = r.text
        for secret in [API_KEY, WEBHOOK_SECRET, ADMIN_PASSWORD]:
            self.assertNotIn(secret, text)
        self.assertTrue(r.body["paymentsEnabled"])
        self.assertEqual({n["id"] for n in r.body["networks"]}, {"mpesa", "mixx", "airtel", "halopesa"})
        self.assertNotIn("provider", json.dumps(r.body["networks"][0]).lower())
        # public events never include drafts
        draft = self.create_event(publish=False, title="Draft Secret Event")
        ids = [e["id"] for e in self.pub("GET", "/api/events").body["events"]]
        self.assertNotIn(draft["id"], ids)
        self.assertEqual(self.pub("GET", f"/api/events/{draft['id']}").status, 404)

    # ------------------------------------------------------------------ 02 admin auth / CSRF / sessions
    def test_02_admin_auth_and_csrf(self):
        # unauthenticated access
        self.assertEqual(self.pub("GET", "/api/admin/overview").status, 401)
        self.assertEqual(self.pub("GET", "/api/admin/orders").status, 401)
        # wrong credentials
        r = self.pub("POST", "/api/admin/login", {"email": ADMIN_EMAIL, "password": "wrong-password"}, {"Origin": self.base})
        self.assertEqual(r.status, 401)
        self.assertEqual(r.body["error"], "Incorrect email or password")
        # session check
        me = self.pub("GET", "/api/admin/me", headers={"Cookie": f"rio_admin={self.token}"})
        self.assertEqual(me.status, 200)
        self.assertTrue(me.body["authenticated"])
        self.assertEqual(me.body["email"], ADMIN_EMAIL)
        # CSRF header required for mutations
        self.assertEqual(self.admin("POST", "/api/admin/settings/reset", {}, csrf=False).status, 403)
        # cross-origin mutation rejected even with CSRF header
        bad_origin = self.admin("POST", "/api/admin/settings/reset", {}, headers={"Origin": "https://evil.example"})
        self.assertEqual(bad_origin.status, 403)
        # session cookie flags
        r = self.pub("POST", "/api/admin/login", {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, {"Origin": self.base})
        self.assertEqual(r.status, 200)
        set_cookie = r.headers.get("Set-Cookie", "")
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Lax", set_cookie)
        self.assertNotIn("12345", set_cookie)
        # logout invalidates only that session
        token2 = set_cookie.split(";", 1)[0].split("=", 1)[1]
        out = self.pub("POST", "/api/admin/logout", {}, {"Cookie": f"rio_admin={token2}", "Origin": self.base})
        self.assertEqual(out.status, 200)
        self.assertFalse(self.pub("GET", "/api/admin/me", headers={"Cookie": f"rio_admin={token2}"}).body["authenticated"])
        self.assertTrue(self.pub("GET", "/api/admin/me", headers={"Cookie": f"rio_admin={self.token}"}).body["authenticated"])

    # ------------------------------------------------------------------ 03 events / categories validation
    def test_03_events_and_category_rules(self):
        ev = self.create_event(categories=[
            {"name": "Normal", "description": "", "priceTZS": 10000, "quantity": 10, "salesCloseDate": ""},
            {"name": "VIP", "description": "", "priceTZS": 25000, "quantity": 4, "salesCloseDate": ""},
            {"name": "Old Comp", "description": "", "priceTZS": 0, "quantity": 2, "salesCloseDate": ""},
        ], title="Validation Night")
        self.assertTrue(ev["id"].startswith("validation-night"))
        self.assertEqual(len(ev["tickets"]), 3)
        for t in ev["tickets"]:
            self.assertRegex(t["id"], r"^cat_[a-f0-9]{16}$")
            self.assertEqual(t["sold"], 0)
            self.assertEqual(t["reserved"], 0)
        # duplicate name rejected
        r = self.admin("POST", "/api/admin/events", {
            "title": "Broken", "description": "x", "date": "2030-01-01", "startTime": "20:00", "venue": "Here",
            "tickets": [{"name": "VIP", "priceTZS": 1000, "quantity": 1}, {"name": "vip", "priceTZS": 2000, "quantity": 1}],
        })
        self.assertEqual(r.status, 400)
        # missing required fields
        r = self.admin("POST", "/api/admin/events", {"title": "", "tickets": []})
        self.assertEqual(r.status, 400)
        # update: keep Normal/VIP (with ids), omit Old Comp (unused -> deleted), add Early
        normal = self.category(ev, "Normal")
        vip = self.category(ev, "VIP")
        payload = {
            "title": ev["title"], "description": "Updated description", "poster": "", "posterAlt": ev["title"],
            "date": ev["date"], "startTime": "22:00", "endTime": "04:00", "venue": ev["venue"], "category": "Nightlife",
            "status": "published", "archiveAsPast": False,
            "tickets": [
                {"id": normal["id"], "name": "Normal", "description": "Std", "priceTZS": 12000, "quantity": 8, "salesCloseDate": ""},
                {"id": vip["id"], "name": "VIP", "description": "VIP", "priceTZS": 30000, "quantity": 4, "salesCloseDate": ""},
                {"name": "Early Bird", "description": "Limited", "priceTZS": 7000, "quantity": 3, "salesCloseDate": ""},
            ],
        }
        r = self.admin("PUT", f"/api/admin/events/{ev['id']}", payload)
        self.assertEqual(r.status, 200, r.text)
        updated = r.body["event"]
        names = [t["name"] for t in updated["tickets"]]
        self.assertEqual(names, ["Normal", "VIP", "Early Bird"])
        self.assertEqual(self.category(updated, "Normal")["id"], normal["id"])
        self.assertEqual(self.category(updated, "Normal")["priceTZS"], 12000)
        self.assertEqual(self.category(updated, "Normal")["quantity"], 8)
        self.assertEqual(self.category(updated, "Early Bird")["remaining"], 3)
        # public event reflects inventory
        pub = self.public_event(ev["id"])
        self.assertEqual([t["name"] for t in pub["tickets"]], ["Normal", "VIP", "Early Bird"])
        # sales closing date in the past hides purchasing (but category remains visible with salesClosed)
        payload["tickets"][2]["salesCloseDate"] = "2020-01-01"
        r = self.admin("PUT", f"/api/admin/events/{ev['id']}", payload)
        self.assertEqual(r.status, 200)
        pub = self.public_event(ev["id"])
        self.assertTrue(self.category(pub, "Early Bird")["salesClosed"])
        # draft event cannot be booked; delete unused event works
        draft = self.create_event(publish=False, title="Deletable Draft")
        r = self.admin("DELETE", f"/api/admin/events/{draft['id']}")
        self.assertEqual(r.status, 200)
        self.assertEqual(self.admin("GET", f"/api/admin/events/{draft['id']}").status, 404)
        # invalid status
        self.assertEqual(self.admin("POST", f"/api/admin/events/{ev['id']}/status", {"status": "archived"}).status, 400)

    # ------------------------------------------------------------------ 04 settings
    def test_04_settings_override_confirmation(self):
        r = self.admin("GET", "/api/admin/settings")
        self.assertEqual(r.status, 200)
        defaults = r.body["defaults"]
        self.assertEqual(defaults["whatsappUrl"], "https://wa.me/255714948693")
        # unconfirmed override is ignored
        r = self.admin("PUT", "/api/admin/settings", {"values": dict(defaults, contactNumber="+255 700 000 000", paymentInstructionPlaceholder="Pay at door"), "confirmOfficialOverride": False})
        self.assertEqual(r.status, 200)
        self.assertEqual(r.body["settings"]["contactNumber"], defaults["contactNumber"])
        self.assertEqual(r.body["settings"]["paymentInstructionPlaceholder"], "Pay at door")
        self.assertFalse(r.body["settings"]["officialConfirmed"])
        # confirmed override is saved
        r = self.admin("PUT", "/api/admin/settings", {"values": dict(defaults, contactNumber="+255 700 000 000"), "confirmOfficialOverride": True})
        self.assertEqual(r.body["settings"]["contactNumber"], "+255 700 000 000")
        self.assertTrue(r.body["settings"]["officialConfirmed"])
        # reset
        r = self.admin("POST", "/api/admin/settings/reset", {})
        self.assertEqual(r.body["settings"]["contactNumber"], defaults["contactNumber"])
        self.assertEqual(r.body["settings"]["paymentInstructionPlaceholder"], defaults["paymentInstructionPlaceholder"])

    # ------------------------------------------------------------------ 05 checkout validation & math
    def test_05_checkout_validation_math_and_idempotency(self):
        ev = self.create_event()
        normal, vip, vvip = self.category(ev, "Normal"), self.category(ev, "VIP"), self.category(ev, "VVIP")
        # invalid customer inputs do not reserve stock
        for body_customer, code in [
            ({"fullName": "Amina", "phone": "0741234567", "email": "a@example.com"}, "validation_error"),
            ({"fullName": "Amina Juma", "phone": "12345", "email": "a@example.com"}, "validation_error"),
            ({"fullName": "Amina Juma", "phone": "0741234567", "email": "not-an-email"}, "validation_error"),
            ({"fullName": "Amina Juma", "phone": "0741234567", "email": ""}, "validation_error"),
        ]:
            r = self.pub("POST", "/api/checkout", {"eventId": ev["id"], "items": [{"categoryId": normal["id"], "qty": 1}], "customer": body_customer}, {"X-Idempotency-Key": "ck-" + uuid.uuid4().hex, "Origin": self.base})
            self.assertEqual(r.status, 400, r.text)
            self.assertEqual(r.body["code"], code)
        # unknown network
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 1)], network="paypal")
        self.assertEqual(r.status, 400)
        # zero selection
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 0)])
        self.assertEqual(r.status, 400)
        # over quantity available
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 6)], pause=True)
        self.assertEqual(r.status, 409)
        self.assertEqual(r.body["code"], "insufficient_stock")
        # over max tickets per order
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 6), (vip["id"], 2)], pause=True)
        self.assertEqual(r.status, 409)  # can't even reserve 6 Normal
        # stock untouched after failures
        e = self.public_event(ev["id"])
        self.assertEqual(self.category(e, "Normal")["reserved"], 0)
        self.assertEqual(self.category(e, "Normal")["remaining"], 5)

        # successful multi-category order: 2 Normal + 1 VIP + 1 VVIP = 10,000 + 15,000 + 50,000 = 75,000
        phone = self.next_phone("4", pause=True)
        key = "ck-" + uuid.uuid4().hex
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 2), (vip["id"], 1), (vvip["id"], 1)], phone=phone, key=key, network="airtel")
        self.assertEqual(r.status, 201, r.text)
        out = r.body
        self.assertFalse(out["replayed"])
        order = out["order"]
        self.assertRegex(order["ref"], r"^RJ-[A-Z0-9]{8}$")
        self.assertEqual(order["status"], "pending")
        self.assertEqual(order["totalTZS"], 75000)
        self.assertEqual(order["valueTZS"], 75000)
        self.assertEqual(order["currency"], "TZS")
        self.assertEqual(order["kind"], "paid")
        self.assertIsNone(order["completedAt"])
        self.assertEqual(order["tickets"], [])
        self.assertEqual([(i["categoryName"], i["qty"], i["unitPriceTZS"], i["lineTotalTZS"]) for i in order["items"]], [
            ("Normal", 2, 5000, 10000), ("VIP", 1, 15000, 15000), ("VVIP", 1, 50000, 50000),
        ])
        self.assertRegex(order["paymentReference"], r"^pay_[a-f0-9]+$")
        self.assertEqual(order["payment"]["provider"], "Snippe")
        self.assertEqual(order["payment"]["status"], "pending")
        self.assertEqual(order["payment"]["method"], "mobile_money")
        self.assertEqual(order["payment"]["livemode"], False)
        self.assertIn(f"confirmation.html?ref={order['ref']}&t=", order["confirmationUrl"])
        self.assertTrue(order["confirmationUrl"].startswith(self.base))
        self.assertNotIn("idempotency", json.dumps(order).lower())
        # network picker is only a hint: mock received no provider/network field
        req = self.mock.payment_requests[-1]
        sent = req["body"]
        self.assertNotIn("provider", sent)
        self.assertNotIn("network", sent)
        self.assertEqual(sent["payment_type"], "mobile")
        self.assertEqual(sent["details"], {"amount": 75000, "currency": "TZS"})
        self.assertEqual(sent["phone_number"], "255" + phone[1:])
        self.assertEqual(sent["customer"]["firstname"], "Amina")
        self.assertEqual(sent["customer"]["lastname"], "Juma")
        self.assertEqual(sent["customer"]["email"], "amina@example.com")
        self.assertEqual(sent["webhook_url"], self.base + "/webhooks/snippe")
        self.assertEqual(sent["metadata"]["order_id"], order["ref"])
        idem_key = req["headers"].get("Idempotency-Key") or req["headers"].get("Idempotency-key")
        self.assertTrue(idem_key and len(idem_key) <= 30)
        # inventory: reserved updated, remaining reduced, sold unchanged
        e = self.public_event(ev["id"])
        self.assertEqual((self.category(e, "Normal")["reserved"], self.category(e, "Normal")["remaining"], self.category(e, "Normal")["sold"]), (2, 3, 0))
        self.assertEqual((self.category(e, "VIP")["reserved"], self.category(e, "VIP")["remaining"]), (1, 1))
        self.assertEqual((self.category(e, "VVIP")["reserved"], self.category(e, "VVIP")["remaining"]), (1, 0))
        # replay with same checkout key: same order, no extra stock, no extra Snippe call
        calls_before = len(self.mock.payment_requests)
        r2, _, _ = self.checkout(ev["id"], [(normal["id"], 2), (vip["id"], 1), (vvip["id"], 1)], phone=phone, key=key)
        self.assertEqual(r2.status, 200, r2.text)
        self.assertTrue(r2.body["replayed"])
        self.assertEqual(r2.body["order"]["ref"], order["ref"])
        self.assertEqual(len(self.mock.payment_requests), calls_before)
        e = self.public_event(ev["id"])
        self.assertEqual(self.category(e, "Normal")["reserved"], 2)
        # token-protected view
        self.assertEqual(self.public_order(order["ref"], "wrong-token").status, 404)
        self.assertEqual(self.public_order(order["ref"], order["confirmationUrl"].split("t=", 1)[1]).status, 200)
        # price tampering in the request is ignored: prices come from the DB
        r3, _, _ = self.checkout(ev["id"], [{"categoryId": normal["id"], "qty": 1, "price": 1, "unitPriceTZS": 1, "lineTotal": 1}], raw_items=True, pause=True)
        self.assertEqual(r3.status, 201, r3.text)
        self.assertEqual(r3.body["order"]["totalTZS"], 5000)
        # sourceMock: price charged at Snippe is 5000
        self.assertEqual(self.mock.payment_requests[-1]["body"]["details"]["amount"], 5000)
        # missing/invalid checkout key
        r = self.pub("POST", "/api/checkout", {"eventId": ev["id"], "items": [{"categoryId": normal["id"], "qty": 1}], "customer": {"fullName": "Amina Juma", "phone": "0741234567", "email": "a@example.com"}}, {"Origin": self.base})
        self.assertEqual(r.status, 400)
        # checkout key replay after order ended returns that ended order (no new stock held)
        self.mark_paid_silently(order["paymentReference"])
        r4, _, _ = self.checkout(ev["id"], [(normal["id"], 2), (vip["id"], 1), (vvip["id"], 1)], phone=phone, key=key)
        self.assertEqual(r4.status, 200)
        self.assertEqual(r4.body["order"]["ref"], order["ref"])
        self.assertEqual(r4.body["order"]["status"], "completed")
        self.assertEqual(len(r4.body["order"]["tickets"]), 4)

    # ------------------------------------------------------------------ 06 insufficient stock & totals
    def test_06_insufficient_stock_and_minimum(self):
        ev = self.create_event(categories=[
            {"name": "Free", "description": "", "priceTZS": 0, "quantity": 5, "salesCloseDate": ""},
            {"name": "Cheap", "description": "", "priceTZS": 200, "quantity": 10, "salesCloseDate": ""},
            {"name": "Normal", "description": "", "priceTZS": 1000, "quantity": 2, "salesCloseDate": ""},
        ])
        free, cheap, normal = self.category(ev, "Free"), self.category(ev, "Cheap"), self.category(ev, "Normal")
        # total below Snippe minimum (500) is refused
        r, _, _ = self.checkout(ev["id"], [(free["id"], 1)], pause=True)
        self.assertEqual(r.status, 400)
        r, _, _ = self.checkout(ev["id"], [(cheap["id"], 2)], pause=True)
        self.assertEqual(r.status, 400)
        self.assertIn("500", r.body["error"])
        # first order takes both Normal tickets
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 2)], pause=True)
        self.assertEqual(r.status, 201, r.text)
        ref, token = r.body["order"]["ref"], r.body["order"]["confirmationUrl"].split("t=", 1)[1]
        # second customer cannot get any Normal ticket
        r2, _, _ = self.checkout(ev["id"], [(normal["id"], 1)], pause=True)
        self.assertEqual(r2.status, 409)
        self.assertEqual(r2.body["code"], "insufficient_stock")
        self.assertEqual(r2.body["details"]["remaining"], 0)
        e = self.public_event(ev["id"])
        self.assertEqual(self.category(e, "Normal")["reserved"], 2)
        self.assertEqual(self.category(e, "Normal")["remaining"], 0)
        calls = len([p for p in self.mock.payment_requests if p["body"]["metadata"].get("event_id") == ev["id"]])
        self.assertEqual(calls, 1)  # rejected checkout never reached Snippe

    # ------------------------------------------------------------------ 07 completion, tickets, duplicate & bad webhooks
    def test_07_verified_webhook_issues_unique_tickets(self):
        start = self.admin_stats()
        ev = self.create_event()
        normal, vip = self.category(ev, "Normal"), self.category(ev, "VIP")
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 2), (vip["id"], 1)], pause=True)
        self.assertEqual(r.status, 201, r.text)
        order = r.body["order"]
        ref, token, pref = order["ref"], order["confirmationUrl"].split("t=", 1)[1], order["paymentReference"]
        # nothing is issued while pending
        self.assertEqual(len(self.admin_order(ref)["tickets"]), 0)

        # 1) invalid signatures and stale timestamps are rejected without side effects
        envelope = self.webhook_envelope(pref, "payment.completed")
        self.assertEqual(self.deliver(envelope, secret="whsec_wrong")[0], 401)
        old_ts = str(int(time.time()) - 1000)
        self.assertEqual(self.deliver(envelope, timestamp=old_ts)[0], 401)
        self.assertEqual(self.deliver(envelope, signature="00" * 32)[0], 401)
        self.assertEqual(self.private_order_status(ref, token), "pending")

        # 2) livemode mismatch (sandbox event claiming live) is ignored
        status, body = self.deliver(self.webhook_envelope(pref, "payment.completed", livemode=True))
        self.assertEqual(status, 200)
        self.assertEqual(body.get("ignored"), "livemode_mismatch")
        self.assertEqual(self.public_order(ref, token).body["order"]["status"], "pending")

        # 3) amount tampering is rejected
        tampered = self.webhook_envelope(pref, "payment.completed", overrides={"amount": {"value": 1, "currency": "TZS"}})
        status, body = self.deliver(tampered)
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "amount_mismatch")
        self.assertEqual(self.public_order(ref, token).body["order"]["status"], "pending")
        self.assertEqual(len(self.admin_order(ref)["tickets"]), 0)

        # 4) genuine signed completion issues tickets
        result = self.emit(pref, "payment.completed")
        self.assertEqual(result["http_status"], 200, result)
        self.assertEqual(result["body"]["result"], "completed")
        o = self.public_order(ref, token).body["order"]
        self.assertEqual(o["status"], "completed")
        self.assertEqual(o["payment"]["status"], "completed")
        self.assertIsNotNone(o["completedAt"])
        self.assertEqual(len(o["tickets"]), 3)
        ids = [t["id"] for t in o["tickets"]]
        tokens = [t["token"] for t in o["tickets"]]
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(len(set(tokens)), 3)
        self.assertEqual(ids, [f"{ref}-01", f"{ref}-02", f"{ref}-03"])
        self.assertEqual([t["categoryName"] for t in o["tickets"]], ["Normal", "Normal", "VIP"])
        self.assertEqual([t["priceTZS"] for t in o["tickets"]], [5000, 5000, 15000])
        for t in o["tickets"]:
            self.assertEqual(t["status"], "valid")
            self.assertFalse(t["complimentary"])
            self.assertEqual(t["customerName"], "Amina Juma")
            self.assertEqual(t["eventTitle"], ev["title"])
            self.assertEqual(t["eventDate"], ev["date"])
            self.assertEqual(t["verifyUrl"], f"{self.base}/verify.html?t={t['token']}")
            self.assertNotIn("id=", t["verifyUrl"])
            self.assertRegex(t["token"], r"^[A-Za-z0-9_-]{20,}$")
        # 5) duplicate webhook (exact retry) is ignored and does not double-issue
        last = self.mock.last_webhook_for(pref)
        status, body = self.deliver(None, raw=last["raw"].encode("utf-8"), timestamp=last["timestamp"], signature=last["signature"])
        self.assertEqual(status, 200)
        self.assertTrue(body.get("duplicate"))
        # a brand new event id for the same payment is also a no-op
        res2 = self.emit_again(pref, "payment.completed")
        self.assertEqual(res2, 200)
        o2 = self.public_order(ref, token).body["order"]
        self.assertEqual([t["id"] for t in o2["tickets"]], ids)
        self.assertEqual(o2["status"], "completed")
        # 6) inventory: sold only now, holds released
        e = self.public_event(ev["id"])
        n, v = self.category(e, "Normal"), self.category(e, "VIP")
        self.assertEqual((n["sold"], n["reserved"], n["remaining"]), (2, 0, 3))
        self.assertEqual((v["sold"], v["reserved"], v["remaining"]), (1, 0, 1))
        # 7) admin stats & orders
        stats = self.admin_stats()
        self.assertEqual(stats["verifiedRevenueTZS"] - start["verifiedRevenueTZS"], 25000)
        self.assertEqual(stats["paidOrders"] - start["paidOrders"], 1)
        self.assertEqual(stats["ticketsSold"] - start["ticketsSold"], 3)
        admin_order = self.admin_order(ref)
        self.assertEqual(admin_order["payment"]["reference"], pref)
        self.assertEqual(admin_order["payment"]["provider"], "Snippe")
        self.assertEqual(len(admin_order["tickets"]), 3)
        self.assertTrue(any(n["channel"] == "email" and n["status"] == "not_configured" for n in admin_order["notifications"]))
        # 8) failure after completion is ignored
        fake_fail = self.webhook_envelope(pref, "payment.failed", overrides={"failure_code": "X", "failure_reason": "late failure"})
        status, body = self.deliver(fake_fail)
        self.assertEqual(status, 200)
        self.assertTrue(str(body.get("result", "")).startswith("ignored_order_completed"))
        self.assertEqual(self.public_order(ref, token).body["order"]["status"], "completed")
        self.assertEqual(len(self.public_order(ref, token).body["order"]["tickets"]), 3)
        # 9) order search
        found = self.admin("GET", f"/api/admin/orders?q={ref}").body["orders"]
        self.assertEqual([x["ref"] for x in found], [ref])
        found = self.admin("GET", "/api/admin/orders?q=amina&status=completed&kind=paid").body["orders"]
        self.assertIn(ref, [x["ref"] for x in found])
        found = self.admin("GET", "/api/admin/orders?q=zzz-no-such-customer").body["orders"]
        self.assertEqual(found, [])

    def private_order_status(self, ref, token):
        return self.public_order(ref, token).body["order"]["status"]

    def emit_again(self, payment_ref, event_type):
        envelope = self.webhook_envelope(payment_ref, event_type)
        status, body = self.deliver(envelope)
        self.assertEqual(status, 200, (status, body))
        return status

    # ------------------------------------------------------------------ 08 failed / cancelled / expired payments
    def test_08_failed_cancelled_expired_release_stock(self):
        start = self.admin_stats()
        ev = self.create_event(categories=[
            {"name": "Normal", "description": "", "priceTZS": 5000, "quantity": 6, "salesCloseDate": ""},
        ])
        normal = self.category(ev, "Normal")

        def availability():
            return self.category(self.public_event(ev["id"]), "Normal")

        # --- phone ending 0: insufficient balance -> payment.failed (auto webhook)
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 1)], last_digit="0")
        self.assertEqual(r.status, 201, r.text)
        o0 = r.body["order"]
        token0 = o0["confirmationUrl"].split("t=", 1)[1]
        self.assertEqual(availability()["reserved"], 1)
        o0 = self.wait_order(o0["ref"], token0, "failed", timeout=8)
        self.assertEqual(o0["payment"]["status"], "failed")
        self.assertEqual(o0["failureCode"], "PAY_003")
        self.assertIn("Insufficient balance", o0["failureReason"])
        self.assertEqual(o0["tickets"], [])
        self.assertIsNone(o0["paymentReference"] and o0["completedAt"])
        a = availability()
        self.assertEqual((a["reserved"], a["sold"], a["remaining"]), (0, 0, 6))

        # --- phone ending 2: customer cancels -> payment.failed
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 1)], last_digit="2")
        o2 = r.body["order"]
        o2 = self.wait_order(o2["ref"], o2["confirmationUrl"].split("t=", 1)[1], "failed", timeout=8)
        self.assertEqual(o2["failureCode"], "PAY_004")
        self.assertIn("cancelled", o2["failureReason"].lower())
        a = availability()
        self.assertEqual((a["reserved"], a["sold"], a["remaining"]), (0, 0, 6))

        # --- phone ending 1: no answer -> provider expires it -> cancelled (or locally expired)
        old_ttl = self.mock.ttl_seconds
        self.mock.ttl_seconds = 1.2
        try:
            r, _, _ = self.checkout(ev["id"], [(normal["id"], 2)], last_digit="1")
            self.assertEqual(r.status, 201, r.text)
            o1 = r.body["order"]
            token1 = o1["confirmationUrl"].split("t=", 1)[1]
            self.assertEqual(availability()["reserved"], 2)
            o1 = self.wait_order(o1["ref"], token1, ("cancelled", "expired"), timeout=10)
            self.assertEqual(o1["tickets"], [])
            self.assertIn(o1["failureCode"], ("PAY_001", "payment_expired"))
            a = availability()
            self.assertEqual((a["reserved"], a["sold"], a["remaining"]), (0, 0, 6))
        finally:
            self.mock.ttl_seconds = old_ttl

        # --- explicit provider cancel webhook on a paused order
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 1)], pause=True)
        oc = r.body["order"]
        tokc = oc["confirmationUrl"].split("t=", 1)[1]
        self.assertEqual(availability()["reserved"], 1)
        res = self.emit(oc["paymentReference"], "payment.cancelled", failure_code="PAY_010", failure_reason="Payment request was cancelled.")
        self.assertEqual(res["http_status"], 200, res)
        oc = self.public_order(oc["ref"], tokc).body["order"]
        self.assertEqual(oc["status"], "cancelled")
        self.assertEqual(oc["payment"]["status"], "cancelled")
        self.assertEqual(oc["failureReason"], "Payment request was cancelled.")
        a = availability()
        self.assertEqual((a["reserved"], a["sold"], a["remaining"]), (0, 0, 6))
        # no revenue or tickets were created by failed attempts
        stats = self.admin_stats()
        self.assertEqual(stats["verifiedRevenueTZS"], start["verifiedRevenueTZS"])
        self.assertEqual(stats["ticketsSold"], start["ticketsSold"])
        # a failed payment cannot be "resurrected" by the browser: there is no endpoint that accepts a client-claimed status
        self.assertIn(self.pub("PATCH", f"/api/orders/{oc['ref']}", {"status": "completed"}).status, (404, 405))
        self.assertEqual(self.pub("POST", "/api/orders/" + oc["ref"] + "/complete", {"status": "completed"}, {"Origin": self.base}).status, 404)
        self.assertEqual(self.public_order(oc["ref"], tokc).body["order"]["status"], "cancelled")

    # ------------------------------------------------------------------ 09 reservation expiry, polling fallback, late completion
    def test_09_expiry_without_webhook_late_completion_and_oversell_flag(self):
        ev = self.create_event(categories=[
            {"name": "Last", "description": "", "priceTZS": 5000, "quantity": 1, "salesCloseDate": ""},
            {"name": "Extra", "description": "", "priceTZS": 5000, "quantity": 5, "salesCloseDate": ""},
        ])
        last = self.category(ev, "Last")
        old_ttl = self.mock.ttl_seconds
        self.mock.ttl_seconds = 1.0
        phone_a = self.next_phone("4", pause=True)
        try:
            r, _, _ = self.checkout(ev["id"], [(last["id"], 1)], phone=phone_a)
            self.assertEqual(r.status, 201, r.text)
            order_a = r.body["order"]
            ref_a, tok_a, pref_a = order_a["ref"], order_a["confirmationUrl"].split("t=", 1)[1], order_a["paymentReference"]
            a = self.category(self.public_event(ev["id"]), "Last")
            self.assertEqual((a["reserved"], a["remaining"]), (1, 0))
            # The mock never sends a webhook for this paused payment. The server's
            # cleanup (and order polling) checks Snippe, sees it still unpaid past
            # expiry, and releases the reservation.
            order_a = self.wait_order(ref_a, tok_a, "expired", timeout=10)
            self.assertEqual(order_a["failureCode"], "payment_expired")
            self.assertEqual(order_a["tickets"], [])
            a = self.category(self.public_event(ev["id"]), "Last")
            self.assertEqual((a["reserved"], a["sold"], a["remaining"]), (0, 0, 1))
        finally:
            self.mock.ttl_seconds = old_ttl

        # Customer B now buys the released last ticket.
        phone_b = self.next_phone("4", pause=True)
        r, _, _ = self.checkout(ev["id"], [(last["id"], 1)], phone=phone_b)
        self.assertEqual(r.status, 201, r.text)
        order_b = r.body["order"]
        pref_b = order_b["paymentReference"]
        a = self.category(self.public_event(ev["id"]), "Last")
        self.assertEqual((a["reserved"], a["sold"], a["remaining"]), (1, 0, 0))

        # A late, validly signed payment.completed for order A arrives after expiry.
        status, body = self.deliver(self.webhook_envelope(pref_a, "payment.completed"))
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"], "completed")
        oa = self.public_order(ref_a, tok_a).body["order"]
        self.assertEqual(oa["status"], "completed")
        self.assertEqual(len(oa["tickets"]), 1)
        self.assertIn("Oversold", oa["stockException"])
        self.assertIn("Last", oa["stockException"])
        self.assertEqual(oa["payment"]["status"], "completed")
        # Money was taken for both customers, so both must receive their tickets.
        res = self.emit(pref_b, "payment.completed")
        self.assertEqual(res["http_status"], 200, res)
        ob = self.public_order(order_b["ref"], order_b["confirmationUrl"].split("t=", 1)[1]).body["order"]
        self.assertEqual(ob["status"], "completed")
        self.assertEqual(len(ob["tickets"]), 1)
        self.assertIn("Oversold", ob["stockException"])
        a = self.category(self.public_event(ev["id"]), "Last")
        self.assertEqual((a["sold"], a["reserved"], a["remaining"], a["quantity"]), (2, 0, 0, 1))
        # the admin inventory shows the exception count truthfully (sold can exceed total after a late confirmation)
        cats = self.admin("GET", f"/api/admin/categories?eventId={ev['id']}").body["categories"]
        last_admin = [c for c in cats if c["name"] == "Last"][0]
        self.assertEqual((last_admin["sold"], last_admin["reserved"], last_admin["remaining"]), (2, 0, 0))
        # A different fake amount on the late webhook would have been rejected (checked in test_07).

    def test_10_late_completion_after_failed_is_honoured(self):
        start = self.admin_stats()
        ev = self.create_event(categories=[{"name": "Normal", "description": "", "priceTZS": 5000, "quantity": 3, "salesCloseDate": ""}])
        normal = self.category(ev, "Normal")
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 1)], last_digit="0")
        o = self.wait_order(r.body["order"]["ref"], r.body["order"]["confirmationUrl"].split("t=", 1)[1], "failed", timeout=8)
        self.assertEqual(self.category(self.public_event(ev["id"]), "Normal")["reserved"], 0)
        self.assertEqual(o["failureCode"], "PAY_003")
        # Snippe docs: a late payment.completed can arrive after failed and then the payment is paid.
        status, body = self.deliver(self.webhook_envelope(o["paymentReference"], "payment.completed"))
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"], "completed")
        o2 = self.public_order(o["ref"], o["confirmationUrl"].split("t=", 1)[1]).body["order"]
        self.assertEqual(o2["status"], "completed")
        self.assertEqual(len(o2["tickets"]), 1)
        self.assertIsNone(o2["failureCode"])
        self.assertIsNone(o2["stockException"])
        c = self.category(self.public_event(ev["id"]), "Normal")
        self.assertEqual((c["sold"], c["reserved"], c["remaining"]), (1, 0, 2))
        stats = self.admin_stats()
        self.assertEqual(stats["verifiedRevenueTZS"] - start["verifiedRevenueTZS"], 5000)

    # ------------------------------------------------------------------ 11 status polling fallback
    def test_11_polling_fallback_issues_tickets_without_webhook(self):
        ev = self.create_event(categories=[{"name": "Normal", "description": "", "priceTZS": 8000, "quantity": 2, "salesCloseDate": ""}])
        normal = self.category(ev, "Normal")
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 1)], pause=True)
        o = r.body["order"]
        ref, token, pref = o["ref"], o["confirmationUrl"].split("t=", 1)[1], o["paymentReference"]
        self.mark_paid_silently(pref)  # provider says completed, but no webhook is delivered
        got = self.public_order(ref, token).body["order"]
        self.assertEqual(got["status"], "completed")
        self.assertEqual(len(got["tickets"]), 1)
        self.assertEqual(got["payment"]["status"], "completed")
        c = self.category(self.public_event(ev["id"]), "Normal")
        self.assertEqual((c["sold"], c["reserved"], c["remaining"]), (1, 0, 1))

    # ------------------------------------------------------------------ 12 reversal
    def test_12_reversal_cancels_tickets_and_restores_inventory(self):
        start = self.admin_stats()
        ev = self.create_event(categories=[
            {"name": "Normal", "description": "", "priceTZS": 10000, "quantity": 2, "salesCloseDate": ""},
            {"name": "VIP", "description": "", "priceTZS": 30000, "quantity": 1, "salesCloseDate": ""},
        ])
        normal = self.category(ev, "Normal")
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 2)], pause=True)
        o = r.body["order"]
        ref, token, pref = o["ref"], o["confirmationUrl"].split("t=", 1)[1], o["paymentReference"]
        res = self.emit(pref, "payment.completed")
        self.assertEqual(res["http_status"], 200, res)
        done = self.public_order(ref, token).body["order"]
        self.assertEqual(done["status"], "completed")
        tokens = [t["token"] for t in done["tickets"]]
        self.assertEqual(len(tokens), 2)
        mid = self.admin_stats()
        self.assertEqual(mid["verifiedRevenueTZS"] - start["verifiedRevenueTZS"], 20000)
        c = self.category(self.public_event(ev["id"]), "Normal")
        self.assertEqual((c["sold"], c["reserved"], c["remaining"]), (2, 0, 0))
        # one ticket gets used before the reversal
        r = self.admin("POST", "/api/admin/tickets/check-in", {"token": tokens[0]})
        self.assertEqual(r.status, 200, r.text)

        res = self.emit(pref, "payment.reversed")
        self.assertEqual(res["http_status"], 200, res)
        self.assertEqual(res["body"]["result"], "reversed")
        rev = self.public_order(ref, token).body["order"]
        self.assertEqual(rev["status"], "reversed")
        self.assertEqual(rev["payment"]["status"], "reversed")
        self.assertEqual([t["status"] for t in rev["tickets"]], ["used", "cancelled"])
        c = self.category(self.public_event(ev["id"]), "Normal")
        self.assertEqual((c["sold"], c["reserved"], c["remaining"]), (0, 0, 2))
        after = self.admin_stats()
        self.assertEqual(after["verifiedRevenueTZS"], start["verifiedRevenueTZS"])
        # unused cancelled ticket cannot be checked in; used ticket remains used
        lookup = self.admin("GET", f"/api/admin/tickets/lookup?token={tokens[1]}").body
        self.assertEqual(lookup["status"], "cancelled")
        r = self.admin("POST", "/api/admin/tickets/check-in", {"token": tokens[1]})
        self.assertEqual(r.status, 409)
        self.assertEqual(r.body["code"], "ticket_cancelled")
        r = self.admin("POST", "/api/admin/tickets/check-in", {"token": tokens[0]})
        self.assertEqual(r.status, 409)
        self.assertEqual(r.body["code"], "already_used")
        # late completed event after reversal is ignored
        status, body = self.deliver(self.webhook_envelope(pref, "payment.completed"))
        self.assertEqual(status, 200, body)
        self.assertTrue(str(body.get("result", "")).startswith("ignored_order_reversed"))
        rev2 = self.public_order(ref, token).body["order"]
        self.assertEqual(rev2["status"], "reversed")
        self.assertEqual([t["status"] for t in rev2["tickets"]], ["used", "cancelled"])
        # duplicate reversal is idempotent
        res_dup = self.emit_again(pref, "payment.reversed")
        self.assertEqual(res_dup, 200)
        c = self.category(self.public_event(ev["id"]), "Normal")
        self.assertEqual((c["sold"], c["reserved"], c["remaining"]), (0, 0, 2))
        # order filter finds reversed orders
        listed = self.admin("GET", "/api/admin/orders?status=reversed").body["orders"]
        self.assertIn(ref, [x["ref"] for x in listed])

    # ------------------------------------------------------------------ 13 resend prompt
    def test_13_push_prompt_and_not_pending_reconciliation(self):
        ev = self.create_event(categories=[{"name": "Normal", "description": "", "priceTZS": 5000, "quantity": 3, "salesCloseDate": ""}])
        normal = self.category(ev, "Normal")
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 2)], pause=True)
        o = r.body["order"]
        ref, token, pref = o["ref"], o["confirmationUrl"].split("t=", 1)[1], o["paymentReference"]
        # wrong order token cannot trigger a push
        bad = self.pub("POST", f"/api/orders/{ref}/push", {"t": "not-the-token"}, {"Origin": self.base})
        self.assertEqual(bad.status, 404)
        # successful resend
        r = self.pub("POST", f"/api/orders/{ref}/push", {"t": token}, {"Origin": self.base})
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(r.body["order"]["status"], "processing")
        self.assertEqual(r.body["order"]["payment"]["status"], "processing")
        self.assertEqual(r.body["order"]["tickets"], [])
        self.assertIn(pref, self.mock.push_calls)
        c = self.category(self.public_event(ev["id"]), "Normal")
        self.assertEqual((c["reserved"], c["sold"]), (2, 0))
        # push not supported by network -> 409 with honest message, stock still held
        self.mock.push_fails = True
        try:
            r = self.pub("POST", f"/api/orders/{ref}/push", {"t": token}, {"Origin": self.base})
            self.assertEqual(r.status, 409)
            self.assertEqual(r.body["code"], "push_failed")
        finally:
            self.mock.push_fails = False
        c = self.category(self.public_event(ev["id"]), "Normal")
        self.assertEqual((c["reserved"], c["sold"]), (2, 0))
        # provider completed meanwhile: push returns VAL_002, server reconciles and reports not pending
        self.mark_paid_silently(pref)
        r = self.pub("POST", f"/api/orders/{ref}/push", {"t": token}, {"Origin": self.base})
        # Either the cleanup already completed the order (not pending before the call)
        # or the mock's VAL_002 triggers the reconciliation path. Both end as not_pending.
        self.assertEqual(r.status, 409, r.text)
        self.assertEqual(r.body["code"], "not_pending")
        finished = self.public_order(ref, token).body["order"]
        self.assertEqual(finished["status"], "completed")
        self.assertEqual(len(finished["tickets"]), 2)
        # pushing a completed order is refused and issues nothing
        r = self.pub("POST", f"/api/orders/{ref}/push", {"t": token}, {"Origin": self.base})
        self.assertEqual(r.status, 409)
        self.assertEqual(r.body["code"], "not_pending")

    # ------------------------------------------------------------------ 14 manual orders
    def test_14_manual_complimentary_and_payment_required_orders(self):
        start = self.admin_stats()
        ev = self.create_event(categories=[
            {"name": "Normal", "description": "", "priceTZS": 5000, "quantity": 3, "salesCloseDate": ""},
            {"name": "VIP", "description": "", "priceTZS": 15000, "quantity": 1, "salesCloseDate": ""},
        ])
        normal, vip = self.category(ev, "Normal"), self.category(ev, "VIP")

        # ---- complimentary (admin-issued) order: tickets immediately, recorded separately from paid
        phone = self.next_phone("4")
        r = self.admin("POST", "/api/admin/orders/manual", {
            "eventId": ev["id"], "mode": "complimentary",
            "customer": {"fullName": "Staff Guest", "phone": phone, "email": ""},
            "items": [{"categoryId": normal["id"], "qty": 2}, {"categoryId": vip["id"], "qty": 1}],
        })
        self.assertEqual(r.status, 201, r.text)
        comp = r.body["order"]
        self.assertEqual(comp["kind"], "complimentary")
        self.assertTrue(comp["complimentary"])
        self.assertEqual(comp["source"], "admin")
        self.assertEqual(comp["status"], "completed")
        self.assertEqual(comp["totalTZS"], 0)
        self.assertEqual(comp["valueTZS"], 25000)
        self.assertIsNone(comp["payment"])
        self.assertIsNone(comp["paymentReference"])
        self.assertEqual(len(comp["tickets"]), 3)
        self.assertTrue(all(t["complimentary"] for t in comp["tickets"]))
        self.assertTrue(all(t["priceTZS"] == 0 for t in comp["tickets"]))
        self.assertEqual([t["categoryName"] for t in comp["tickets"]], ["Normal", "Normal", "VIP"])
        self.assertEqual(len({t["id"] for t in comp["tickets"]}), 3)
        self.assertEqual(len({t["token"] for t in comp["tickets"]}), 3)
        self.assertTrue(any(n["status"] == "not_configured" for n in comp["notifications"]))
        e = self.public_event(ev["id"])
        self.assertEqual((self.category(e, "Normal")["sold"], self.category(e, "Normal")["reserved"], self.category(e, "Normal")["remaining"]), (2, 0, 1))
        self.assertEqual((self.category(e, "VIP")["sold"], self.category(e, "VIP")["reserved"], self.category(e, "VIP")["remaining"]), (1, 0, 0))
        stats = self.admin_stats()
        self.assertEqual(stats["verifiedRevenueTZS"], start["verifiedRevenueTZS"])  # not counted as revenue
        self.assertEqual(stats["complimentaryOrders"] - start["complimentaryOrders"], 1)
        self.assertEqual(stats["ticketsSold"] - start["ticketsSold"], 3)
        self.assertEqual(stats["complimentaryTickets"] - start["complimentaryTickets"], 3)
        self.assertEqual(stats["paidOrders"] - start["paidOrders"], 0)
        # complimentary tickets are individually verifiable
        ct = comp["tickets"][0]
        look = self.admin("GET", f"/api/admin/tickets/lookup?token={ct['token']}").body
        self.assertEqual(look["status"], "valid")
        self.assertTrue(look["complimentary"])

        # ---- payment-required validation
        r = self.admin("POST", "/api/admin/orders/manual", {
            "eventId": ev["id"], "mode": "payment_required",
            "customer": {"fullName": "Grace Mushi", "phone": self.next_phone("4"), "email": ""},
            "items": [{"categoryId": normal["id"], "qty": 1}],
        })
        self.assertEqual(r.status, 400)
        r = self.admin("POST", "/api/admin/orders/manual", {
            "eventId": ev["id"], "mode": "complimentary",
            "customer": {"fullName": "Grace Mushi", "phone": self.next_phone("4"), "email": "grace@example.com"},
            "items": [{"categoryId": vip["id"], "qty": 1}],  # VIP is sold out
        })
        self.assertEqual(r.status, 409)
        self.assertEqual(r.body["code"], "insufficient_stock")
        r = self.admin("POST", "/api/admin/orders/manual", {
            "eventId": ev["id"], "mode": "credit",
            "customer": {"fullName": "Grace Mushi", "phone": self.next_phone("4"), "email": "grace@example.com"},
            "items": [{"categoryId": normal["id"], "qty": 1}],
        })
        self.assertEqual(r.status, 400)

        # ---- payment-required order: pending, NOT paid just because an admin created it
        calls_before = len(self.mock.payment_requests)
        phone_p = self.next_phone("4", pause=True)
        r = self.admin("POST", "/api/admin/orders/manual", {
            "eventId": ev["id"], "mode": "payment_required",
            "customer": {"fullName": "Grace Mushi", "phone": phone_p, "email": "grace@example.com"},
            "items": [{"categoryId": normal["id"], "qty": 1}],
        })
        self.assertEqual(r.status, 201, r.text)
        pr = r.body["order"]
        self.assertEqual(pr["kind"], "paid")
        self.assertEqual(pr["source"], "admin")
        self.assertEqual(pr["status"], "pending")
        self.assertEqual(pr["totalTZS"], 5000)
        self.assertEqual(pr["tickets"], [])
        self.assertIsNone(pr["completedAt"])
        self.assertEqual(pr["payment"]["status"], "pending")
        self.assertEqual(pr["payment"]["provider"], "Snippe")
        self.assertRegex(pr["paymentReference"], r"^pay_")
        self.assertEqual(len(self.mock.payment_requests), calls_before + 1)
        sent = self.mock.payment_requests[-1]["body"]
        self.assertEqual(sent["details"]["amount"], 5000)
        self.assertEqual(sent["customer"]["firstname"], "Grace")
        self.assertEqual(sent["customer"]["lastname"], "Mushi")
        self.assertEqual(sent["customer"]["email"], "grace@example.com")
        self.assertEqual(sent["metadata"]["order_id"], pr["ref"])
        e = self.public_event(ev["id"])
        # Normal: total 3, sold 2 (comp), reserved 1 (pending admin order) -> remaining 0
        self.assertEqual((self.category(e, "Normal")["sold"], self.category(e, "Normal")["reserved"], self.category(e, "Normal")["remaining"]), (2, 1, 0))
        time.sleep(1.3)  # cleanup polls the provider; it still reports pending, so nothing is issued
        still = self.admin_order(pr["ref"])
        self.assertEqual(still["status"], "pending")
        self.assertEqual(still["tickets"], [])
        self.assertEqual(self.admin_stats()["verifiedRevenueTZS"], start["verifiedRevenueTZS"])
        # only a verified payment completes it
        res = self.emit(pr["paymentReference"], "payment.completed")
        self.assertEqual(res["http_status"], 200, res)
        paid = self.admin_order(pr["ref"])
        self.assertEqual(paid["status"], "completed")
        self.assertEqual(len(paid["tickets"]), 1)
        self.assertFalse(paid["tickets"][0]["complimentary"])
        self.assertEqual(paid["tickets"][0]["priceTZS"], 5000)
        self.assertEqual(self.admin_stats()["verifiedRevenueTZS"] - start["verifiedRevenueTZS"], 5000)
        self.assertEqual(self.admin_stats()["paidOrders"] - start["paidOrders"], 1)
        # public order view works for admin-created orders too when the customer has the link
        pub_path = paid["confirmationPath"]
        r = self.pub("GET", "/api/orders/" + pub_path.split("ref=", 1)[1].replace("&t=", "?t=", 1))
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(r.body["order"]["ref"], pr["ref"])

        # ---- admin payment-required order on an auto-completing sandbox number
        ev2 = self.create_event(categories=[{"name": "Normal", "description": "", "priceTZS": 6000, "quantity": 2, "salesCloseDate": ""}])
        n2 = self.category(ev2, "Normal")
        r = self.admin("POST", "/api/admin/orders/manual", {
            "eventId": ev2["id"], "mode": "payment_required",
            "customer": {"fullName": "John Mwita", "phone": self.next_phone("4"), "email": "john@example.com"},
            "items": [{"categoryId": n2["id"], "qty": 1}],
        })
        self.assertEqual(r.status, 201, r.text)
        ref2 = r.body["order"]["ref"]
        self.assertEqual(r.body["order"]["status"], "pending")
        done2 = self.wait_for(lambda: (lambda o: o if o["status"] == "completed" else None)(self.admin_order(ref2)), timeout=10, msg="admin payment-required order did not complete after verified payment")
        self.assertEqual(len(done2["tickets"]), 1)
        self.assertFalse(done2["tickets"][0]["complimentary"])
        c2 = self.category(self.public_event(ev2["id"]), "Normal")
        self.assertEqual((c2["sold"], c2["reserved"], c2["remaining"]), (1, 0, 1))
        # orders list includes both sources and search by customer name / email / phone works
        listed = self.admin("GET", "/api/admin/orders?q=" + urllib.request.quote("Grace Mushi")).body["orders"]
        self.assertIn(pr["ref"], [x["ref"] for x in listed])
        listed = self.admin("GET", "/api/admin/orders?q=grace%40example.com&kind=paid").body["orders"]
        self.assertIn(pr["ref"], [x["ref"] for x in listed])
        listed = self.admin("GET", "/api/admin/orders?q=Staff+Guest&kind=complimentary").body["orders"]
        self.assertIn(comp["ref"], [x["ref"] for x in listed])

    # ------------------------------------------------------------------ 15 admin inventory management
    def test_15_inventory_management_safety(self):
        ev = self.create_event(categories=[
            {"name": "Normal", "description": "", "priceTZS": 5000, "quantity": 3, "salesCloseDate": ""},
            {"name": "VIP", "description": "", "priceTZS": 15000, "quantity": 2, "salesCloseDate": ""},
        ])
        normal, vip = self.category(ev, "Normal"), self.category(ev, "VIP")
        # add category
        r = self.admin("POST", "/api/admin/categories", {"eventId": ev["id"], "name": "Table for 4", "description": "Bottle service", "priceTZS": 100000, "quantity": 1, "salesCloseDate": ""})
        self.assertEqual(r.status, 201, r.text)
        table = r.body["category"]
        self.assertTrue(table["id"].startswith("cat_"))
        self.assertEqual((table["eventId"], table["eventTitle"], table["sold"], table["reserved"], table["remaining"], table["active"]), (ev["id"], ev["title"], 0, 0, 1, True))
        # duplicate / invalid categories rejected
        self.assertEqual(self.admin("POST", "/api/admin/categories", {"eventId": ev["id"], "name": "normal", "priceTZS": 1000, "quantity": 1}).status, 409)
        self.assertEqual(self.admin("POST", "/api/admin/categories", {"eventId": ev["id"], "name": "Bad", "priceTZS": -1, "quantity": 1}).status, 400)
        self.assertEqual(self.admin("POST", "/api/admin/categories", {"eventId": "no-such-event", "name": "X", "priceTZS": 1000, "quantity": 1}).status, 404)
        # edit price and total
        r = self.admin("PUT", f"/api/admin/categories/{table['id']}", {"priceTZS": 90000, "quantity": 2, "description": "Bottle service + mixers"})
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual((r.body["category"]["priceTZS"], r.body["category"]["remaining"], r.body["category"]["description"]), (90000, 2, "Bottle service + mixers"))
        r = self.admin("PUT", f"/api/admin/categories/{table['id']}", {"quantity": 1})
        self.assertEqual(r.status, 200)
        # place a pending order holding 2 Normal + 1 Table
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 2), (table["id"], 1)], pause=True)
        self.assertEqual(r.status, 201, r.text)
        order = r.body["order"]
        pref, token = order["paymentReference"], order["confirmationUrl"].split("t=", 1)[1]
        # total cannot drop below sold + reserved
        r = self.admin("PUT", f"/api/admin/categories/{normal['id']}", {"quantity": 1})
        self.assertEqual(r.status, 409)
        self.assertEqual(r.body["code"], "inventory_conflict")
        r = self.admin("PUT", f"/api/admin/categories/{normal['id']}", {"quantity": 2})  # equal to held is allowed
        self.assertEqual(r.status, 200)
        r = self.admin("PUT", f"/api/admin/categories/{table['id']}", {"quantity": 0})
        self.assertEqual(r.status, 409)
        # categories with holds/sales/orders cannot be removed
        self.assertEqual(self.admin("DELETE", f"/api/admin/categories/{normal['id']}").status, 409)
        self.assertEqual(self.admin("DELETE", f"/api/admin/categories/{table['id']}").status, 409)
        # unused category can be removed
        r = self.admin("DELETE", f"/api/admin/categories/{vip['id']}")
        self.assertEqual(r.status, 200, r.text)
        self.assertNotIn("VIP", [t["name"] for t in self.public_event(ev["id"])["tickets"]])
        # hiding a category removes it from public sale but keeps history/admin visibility
        r = self.admin("PUT", f"/api/admin/categories/{normal['id']}", {"active": False})
        self.assertEqual(r.status, 200)
        self.assertFalse(r.body["category"]["active"])
        pub = self.public_event(ev["id"])
        self.assertNotIn("Normal", [t["name"] for t in pub["tickets"]])
        self.assertIn("Table for 4", [t["name"] for t in pub["tickets"]])
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 1)], pause=True)
        self.assertEqual(r.status, 409)
        self.assertEqual(r.body["code"], "category_unavailable")
        cats = self.admin("GET", f"/api/admin/categories?eventId={ev['id']}").body["categories"]
        by_name = {c["name"]: c for c in cats}
        self.assertFalse(by_name["Normal"]["active"])
        self.assertEqual(by_name["Table for 4"]["reserved"], 1)
        self.assertEqual(by_name["Table for 4"]["remaining"], 0)
        # re-show, then complete the pending order
        self.assertEqual(self.admin("PUT", f"/api/admin/categories/{normal['id']}", {"active": True}).status, 200)
        res = self.emit(pref, "payment.completed")
        self.assertEqual(res["http_status"], 200, res)
        done = self.public_order(order["ref"], token).body["order"]
        self.assertEqual(done["status"], "completed")
        cats = self.admin("GET", f"/api/admin/categories?eventId={ev['id']}").body["categories"]
        by_name = {c["name"]: c for c in cats}
        n = by_name["Normal"]
        self.assertEqual((n["sold"], n["reserved"], n["remaining"], n["revenueTZS"], n["quantity"]), (2, 0, 0, 10000, 2))
        tt = by_name["Table for 4"]
        self.assertEqual((tt["sold"], tt["reserved"], tt["remaining"], tt["revenueTZS"], tt["quantity"]), (1, 0, 0, 90000, 1))
        # now sold locks quantity and deletion
        self.assertEqual(self.admin("PUT", f"/api/admin/categories/{normal['id']}", {"quantity": 1}).status, 409)
        self.assertEqual(self.admin("DELETE", f"/api/admin/categories/{normal['id']}").status, 409)
        # an event with orders/tickets cannot be deleted
        r = self.admin("DELETE", f"/api/admin/events/{ev['id']}")
        self.assertEqual(r.status, 409)
        self.assertEqual(r.body["code"], "event_in_use")

    # ------------------------------------------------------------------ 16 ticket verification & check-in
    def test_16_ticket_verification_and_duplicate_checkin_prevention(self):
        ev = self.create_event(categories=[
            {"name": "Normal", "description": "", "priceTZS": 5000, "quantity": 3, "salesCloseDate": ""},
            {"name": "VIP", "description": "", "priceTZS": 20000, "quantity": 1, "salesCloseDate": ""},
        ])
        normal, vip = self.category(ev, "Normal"), self.category(ev, "VIP")
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 2), (vip["id"], 1)], pause=True)
        o = r.body["order"]
        self.assertEqual(self.emit(o["paymentReference"], "payment.completed")["http_status"], 200)
        done = self.public_order(o["ref"], o["confirmationUrl"].split("t=", 1)[1]).body["order"]
        tokens = [t["token"] for t in done["tickets"]]
        self.assertEqual(len(tokens), 3)
        # staff authentication is required
        self.assertEqual(self.pub("GET", f"/api/admin/tickets/lookup?token={tokens[0]}").status, 401)
        self.assertEqual(self.pub("POST", "/api/admin/tickets/check-in", {"token": tokens[0]}, {"Origin": self.base}).status, 401)
        # staff without the CSRF header cannot check in
        self.assertEqual(self.admin("POST", "/api/admin/tickets/check-in", {"token": tokens[0]}, csrf=False).status, 403)
        # lookup valid
        look = self.admin("GET", f"/api/admin/tickets/lookup?token={tokens[0]}")
        self.assertEqual(look.status, 200)
        self.assertEqual(look.body["status"], "valid")
        self.assertEqual(look.body["orderStatus"], "completed")
        self.assertEqual(look.body["ticket"]["id"], f"{o['ref']}-01")
        self.assertEqual(look.body["ticket"]["categoryName"], "Normal")
        self.assertEqual(look.body["ticket"]["verifyUrl"], f"{self.base}/verify.html?t={tokens[0]}")
        # first check-in succeeds
        r = self.admin("POST", "/api/admin/tickets/check-in", {"token": tokens[0]})
        self.assertEqual(r.status, 200, r.text)
        self.assertEqual(r.body["status"], "checked_in")
        self.assertTrue(r.body["checkedIn"])
        self.assertEqual(r.body["ticket"]["status"], "used")
        self.assertEqual(r.body["ticket"]["usedBy"], ADMIN_EMAIL)
        self.assertIsNotNone(r.body["ticket"]["usedAt"])
        # duplicate check-in is refused atomically
        r = self.admin("POST", "/api/admin/tickets/check-in", {"token": tokens[0]})
        self.assertEqual(r.status, 409)
        self.assertEqual(r.body["code"], "already_used")
        self.assertEqual(r.body["details"]["status"], "already_used")
        look = self.admin("GET", f"/api/admin/tickets/lookup?token={tokens[0]}").body
        self.assertEqual(look["status"], "already_used")
        self.assertEqual(look["ticket"]["usedBy"], ADMIN_EMAIL)
        # concurrent duplicate check-ins: exactly one wins
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.admin("POST", "/api/admin/tickets/check-in", {"token": tokens[1]}), range(2)))
        codes = sorted([r.status for r in results])
        self.assertEqual(codes, [200, 409], [(r.status, r.text) for r in results])
        self.assertEqual([r.body.get("code") for r in results if r.status == 409], ["already_used"])
        # the VIP ticket is untouched
        self.assertEqual(self.admin("GET", f"/api/admin/tickets/lookup?token={tokens[2]}").body["status"], "valid")
        # complimentary ticket: valid, flagged, and check-in enforced the same way
        ev2 = self.create_event(categories=[{"name": "Guest", "description": "", "priceTZS": 0, "quantity": 1, "salesCloseDate": ""}])
        g = self.category(ev2, "Guest")
        r = self.admin("POST", "/api/admin/orders/manual", {
            "eventId": ev2["id"], "mode": "complimentary",
            "customer": {"fullName": "Friend Of House", "phone": self.next_phone("4"), "email": ""},
            "items": [{"categoryId": g["id"], "qty": 1}],
        })
        self.assertEqual(r.status, 201, r.text)
        gt = r.body["order"]["tickets"][0]
        look = self.admin("GET", f"/api/admin/tickets/lookup?token={gt['token']}").body
        self.assertEqual(look["status"], "valid")
        self.assertTrue(look["complimentary"])
        self.assertEqual(look["ticket"]["id"], f"{r.body['order']['ref']}-01")
        self.assertEqual(self.admin("POST", "/api/admin/tickets/check-in", {"token": gt["token"]}).status, 200)
        self.assertEqual(self.admin("POST", "/api/admin/tickets/check-in", {"token": gt["token"]}).status, 409)
        # invalid / forged tokens
        self.assertEqual(self.admin("GET", "/api/admin/tickets/lookup?token=not-a-real-token").body["status"], "invalid")
        self.assertEqual(self.admin("GET", "/api/admin/tickets/lookup?token=" + "A" * 30).body["status"], "invalid")
        self.assertEqual(self.admin("GET", "/api/admin/tickets/lookup").body["status"], "invalid")
        r = self.admin("POST", "/api/admin/tickets/check-in", {"token": "not-a-real-token"})
        self.assertEqual(r.status, 404)
        self.assertEqual(r.body["code"], "ticket_not_found")
        r = self.admin("POST", "/api/admin/tickets/check-in", {"token": "A" * 30})
        self.assertEqual(r.status, 404)
        # ticket IDs/tokens are never guessable sequential numbers only: token is high-entropy
        self.assertTrue(all(len(t) >= 24 for t in tokens))

    # ------------------------------------------------------------------ 17 last-ticket race
    def test_17_last_ticket_race_is_atomic(self):
        ev = self.create_event(categories=[
            {"name": "Last", "description": "", "priceTZ": 0, "priceTZS": 5000, "quantity": 1, "salesCloseDate": ""},
            {"name": "Side", "description": "", "priceTZS": 5000, "quantity": 5, "salesCloseDate": ""},
        ])
        last = self.category(ev, "Last")
        phones = [self.next_phone("4", pause=True) for _ in range(2)]
        keys = ["ck-race-" + uuid.uuid4().hex for _ in range(2)]
        barrier = threading.Barrier(2)

        def worker(i):
            barrier.wait()
            r, _, _ = self.checkout(ev["id"], [(last["id"], 1)], phone=phones[i], key=keys[i])
            return r

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, range(2)))
        self.assertEqual(sorted(r.status for r in results), [201, 409], [(r.status, r.text) for r in results])
        winner = [r for r in results if r.status == 201][0].body["order"]
        loser = [r for r in results if r.status == 409][0].body
        self.assertEqual(loser["code"], "insufficient_stock")
        self.assertEqual(loser["details"]["remaining"], 0)
        c = self.category(self.public_event(ev["id"]), "Last")
        self.assertEqual((c["reserved"], c["sold"], c["remaining"]), (1, 0, 0))
        calls = [p for p in self.mock.payment_requests if p["body"]["metadata"].get("event_id") == ev["id"]]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["body"]["metadata"]["order_id"], winner["ref"])
        orders = [x for x in self.admin("GET", "/api/admin/orders").body["orders"] if x["eventId"] == ev["id"]]
        self.assertEqual([x["ref"] for x in orders], [winner["ref"]])
        self.assertEqual([x["status"] for x in orders], ["pending"])

    # ------------------------------------------------------------------ 18 provider rejection
    def test_18_provider_rejection_releases_stock(self):
        ev = self.create_event(categories=[{"name": "Normal", "description": "", "priceTZS": 5000, "quantity": 2, "salesCloseDate": ""}])
        normal = self.category(ev, "Normal")
        calls = len(self.mock.payment_requests)
        old_key = self.mock.api_key
        self.mock.api_key = "rotated_key_causes_401"
        try:
            r, _, _ = self.checkout(ev["id"], [(normal["id"], 1)], pause=True)
        finally:
            self.mock.api_key = old_key
        self.assertEqual(r.status, 201, r.text)
        o = r.body["order"]
        self.assertEqual(o["status"], "failed")
        self.assertEqual(o["failureCode"], "provider_rejected")
        self.assertIn("Invalid or missing API key", o["failureReason"])
        self.assertIsNone(o["paymentReference"])
        self.assertIsNone(o["payment"])
        self.assertEqual(o["tickets"], [])
        self.assertEqual(len(self.mock.payment_requests), calls)
        c = self.category(self.public_event(ev["id"]), "Normal")
        self.assertEqual((c["reserved"], c["sold"], c["remaining"]), (0, 0, 2))
        # replaying the same checkout key returns the failed order and reserves nothing
        r2, _, _ = self.checkout(ev["id"], [(normal["id"], 1)], pause=True, key=None)
        self.assertEqual(r2.status, 201)  # new key works once provider is healthy again

    # ------------------------------------------------------------------ 19 login throttle / provider down (keep last)
    def test_19_public_availability_fields_across_hold_and_completion(self):
        ev = self.create_event(categories=[{"name": "Normal", "description": "", "priceTZS": 5000, "quantity": 4, "salesCloseDate": ""}])
        normal = self.category(ev, "Normal")
        pub = self.public_event(ev["id"])
        c0 = self.category(pub, "Normal")
        self.assertEqual((c0["quantity"], c0["sold"], c0["reserved"], c0["remaining"]), (4, 0, 0, 4))
        self.assertEqual(c0["testIssued"], 0)
        self.assertTrue(pub["purchasable"])
        # Public category payload must never carry customer/payment details.
        self.assertNotIn("customer", json.dumps(c0).lower())
        self.assertNotIn("paymentreference", json.dumps(c0).lower())

        r, _, _ = self.checkout(ev["id"], [(normal["id"], 2)], pause=True)
        o = r.body["order"]
        self.assertEqual(o["status"], "pending")
        c1 = self.category(self.public_event(ev["id"]), "Normal")
        self.assertEqual((c1["sold"], c1["reserved"], c1["remaining"]), (0, 2, 2))

        status, body = self.deliver(self.webhook_envelope(o["paymentReference"], "payment.completed"))
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"], "completed")
        c2 = self.category(self.public_event(ev["id"]), "Normal")
        self.assertEqual((c2["quantity"], c2["sold"], c2["reserved"], c2["remaining"]), (4, 2, 0, 2))
        self.assertEqual(c2["testIssued"], 0)
        self.assertTrue(self.public_event(ev["id"])["purchasable"])

    def test_20_event_dashboard_stats_are_separate_and_consistent(self):
        ev_a = self.create_event(categories=[{"name": "Normal", "description": "", "priceTZS": 5000, "quantity": 4, "salesCloseDate": ""}])
        ev_b = self.create_event(categories=[{"name": "Normal", "description": "", "priceTZS": 7000, "quantity": 3, "salesCloseDate": ""}])
        a_cat = self.category(ev_a, "Normal")
        b_cat = self.category(ev_b, "Normal")

        def stats_for(event_id):
            ov = self.admin("GET", "/api/admin/overview").body
            return ov, next(e for e in ov["events"] if e["eventId"] == event_id)

        # A: paused checkout holds 2 of 4 -> reserved, not sold, revenue 0.
        r, _, _ = self.checkout(ev_a["id"], [(a_cat["id"], 2)], pause=True)
        o = r.body["order"]
        _, a_hold = stats_for(ev_a["id"])
        self.assertEqual((a_hold["sold"], a_hold["reserved"], a_hold["remaining"], a_hold["revenueTZS"], a_hold["pendingPayments"]), (0, 2, 2, 0, 1))

        # Duplicate completed deliveries (fresh webhook ids) count revenue once.
        for _ in range(2):
            status, body = self.deliver(self.webhook_envelope(o["paymentReference"], "payment.completed"))
            self.assertEqual(status, 200, body)
        _, a_done = stats_for(ev_a["id"])
        self.assertEqual(
            (a_done["capacity"], a_done["sold"], a_done["reserved"], a_done["remaining"],
             a_done["successfulPayments"], a_done["revenueTZS"], a_done["pendingPayments"], a_done["salesPerformancePct"]),
            (4, 2, 0, 2, 1, 10000, 0, 50.0),
        )

        # B: a failed payment never counts as sold or revenue.
        rb, _, _ = self.checkout(ev_b["id"], [(b_cat["id"], 1)], last_digit="0")
        ob = rb.body["order"]
        token_b = ob["confirmationUrl"].split("t=", 1)[1]
        self.wait_order(ob["ref"], token_b, "failed", timeout=8)
        ov, b_stats = stats_for(ev_b["id"])
        self.assertEqual(
            (b_stats["capacity"], b_stats["sold"], b_stats["remaining"], b_stats["successfulPayments"], b_stats["revenueTZS"], b_stats["failedPayments"]),
            (3, 0, 3, 0, 0, 1),
        )
        totals = ov["eventTotals"]
        for key in ("capacity", "sold", "reserved", "remaining", "successfulPayments", "revenueTZS", "pendingPayments", "failedPayments", "testTicketsIssued"):
            self.assertEqual(totals[key], sum(e[key] for e in ov["events"]), key)

    def test_zz_login_throttle(self):
        saw_429 = False
        for _ in range(12):
            r = self.pub("POST", "/api/admin/login", {"email": ADMIN_EMAIL, "password": "definitely-wrong"}, {"Origin": self.base})
            if r.status == 429:
                saw_429 = True
                break
            self.assertEqual(r.status, 401)
        self.assertTrue(saw_429, "login throttling did not trigger")
        r = self.pub("POST", "/api/admin/login", {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, {"Origin": self.base})
        self.assertEqual(r.status, 429)
        self.assertEqual(r.body["code"], "rate_limited")
        # existing sessions keep working
        self.assertEqual(self.admin("GET", "/api/admin/overview").status, 200)

    def test_zzz_provider_unavailable_releases_stock(self):
        ev = self.create_event(categories=[{"name": "Normal", "description": "", "priceTZS": 5000, "quantity": 2, "salesCloseDate": ""}])
        normal = self.category(ev, "Normal")
        self.mock.stop()
        r, _, _ = self.checkout(ev["id"], [(normal["id"], 1)])
        self.assertEqual(r.status, 201, r.text)
        o = r.body["order"]
        self.assertEqual(o["status"], "failed")
        self.assertEqual(o["failureCode"], "provider_unavailable")
        self.assertIn("No money was taken", o["failureReason"])
        self.assertEqual(o["tickets"], [])
        c = self.category(self.public_event(ev["id"]), "Normal")
        self.assertEqual((c["reserved"], c["sold"], c["remaining"]), (0, 0, 2))


class StandaloneTests(unittest.TestCase):
    """Tests that do not need the HTTP server or the mock provider."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rio-standalone-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_disabled_payments_refuses_online_checkout_but_complimentary_orders_work(self):
        from server import db as dbmod
        from server.service import ApiError, Service
        cfg = replace(load_config({}), db_path=self.tmp / "disabled.sqlite3", snippe_api_key="", snippe_webhook_secret="",
                      snippe_mode="unconfigured", public_base_url="http://127.0.0.1:9")
        dbmod.init_db(cfg.db_path)
        svc = Service(cfg)
        self.assertFalse(svc.cfg.payments_enabled)
        self.assertFalse(svc.public_config()["paymentsEnabled"])
        ev = svc.create_event({
            "title": "Disabled Payments Event", "description": "x", "date": "2030-01-01", "startTime": "20:00", "venue": "Bukoba",
            "status": "published", "tickets": [{"name": "Normal", "priceTZS": 5000, "quantity": 2}, {"name": "Guest", "priceTZS": 0, "quantity": 1}],
        })
        normal = [t for t in ev["tickets"] if t["name"] == "Normal"][0]
        with self.assertRaises(ApiError) as ctx:
            svc.checkout({"eventId": ev["id"], "items": [{"categoryId": normal["id"], "qty": 1}],
                          "customer": {"fullName": "Amina Juma", "phone": "0741234567", "email": "amina@example.com"}}, "ck-12345678")
        self.assertEqual(ctx.exception.status, 503)
        self.assertEqual(ctx.exception.code, "payments_unavailable")
        # nothing was reserved
        again = svc.get_public_event(ev["id"])
        self.assertEqual([t for t in again["tickets"] if t["name"] == "Normal"][0]["reserved"], 0)
        # payment-required manual order refused too (not silently marked paid)
        with self.assertRaises(ApiError) as ctx:
            svc.admin_create_order({"eventId": ev["id"], "mode": "payment_required",
                                    "customer": {"fullName": "Amina Juma", "phone": "0741234567", "email": "amina@example.com"},
                                    "items": [{"categoryId": normal["id"], "qty": 1}]})
        self.assertEqual(ctx.exception.status, 503)
        self.assertEqual(ctx.exception.code, "payments_unavailable")
        # complimentary manual order still works fully offline
        comp = svc.admin_create_order({"eventId": ev["id"], "mode": "complimentary",
                                       "customer": {"fullName": "Friend Guest", "phone": "0741234567", "email": ""},
                                       "items": [{"categoryId": normal["id"], "qty": 1}]})
        self.assertEqual(comp["status"], "completed")
        self.assertEqual(comp["kind"], "complimentary")
        self.assertEqual(comp["totalTZS"], 0)
        self.assertEqual(len(comp["tickets"]), 1)
        self.assertTrue(comp["tickets"][0]["complimentary"])
        self.assertIsNone(comp["payment"])
        # webhook rejects everything when no signing secret is configured
        with self.assertRaises(ApiError) as ctx:
            svc.handle_webhook({}, b"{}")
        self.assertEqual(ctx.exception.status, 503)

    def test_config_safety(self):
        from server.config import ConfigError
        secure = load_config({"SNIPPE_API_KEY": "snp_test_abc", "SNIPPE_MODE": "live"})
        self.assertEqual(secure.snippe_mode, "sandbox")
        self.assertFalse(secure.livemode)
        self.assertFalse(secure.webhook_enabled)
        live = load_config({"SNIPPE_API_KEY": "snp_live_abc", "PUBLIC_BASE_URL": "https://tickets.example.com/"})
        self.assertEqual(live.snippe_mode, "live")
        self.assertTrue(live.livemode)
        self.assertEqual(live.webhook_url, "https://tickets.example.com/webhooks/snippe")
        none = load_config({})
        self.assertEqual(none.snippe_mode, "unconfigured")
        self.assertFalse(none.payments_enabled)
        for bad in [{"RIO_PORT": "abc"}, {"RIO_PORT": "70000"}, {"SNIPPE_BASE_URL": "ftp://x"}, {"PUBLIC_BASE_URL": "tickets.example.com"}]:
            with self.assertRaises(ConfigError):
                load_config(bad)

    def test_phone_name_and_signature_helpers(self):
        from server.service import normalize_phone, split_full_name, suggest_network
        from server.snippe import sign_webhook_payload, verify_webhook_signature
        self.assertEqual(normalize_phone("0712 345 678"), "255712345678")
        self.assertEqual(normalize_phone("+255 712 345 678"), "255712345678")
        self.assertEqual(normalize_phone("255712345678"), "255712345678")
        self.assertEqual(normalize_phone("712345678"), "255712345678")
        self.assertEqual(normalize_phone("0681234567"), "255681234567")
        for bad in ["", "12345", "07123456789", "255112345678", "+254712345678", "0712abc678"]:
            self.assertIsNone(normalize_phone(bad), bad)
        self.assertEqual(suggest_network("255741234567"), "mpesa")
        self.assertEqual(suggest_network("255712345678"), "mixx")
        self.assertEqual(suggest_network("255781234567"), "airtel")
        self.assertEqual(suggest_network("255651234567"), "mixx")
        self.assertEqual(suggest_network("255621234567"), "halopesa")
        self.assertEqual(suggest_network("255771234567"), "other")
        self.assertEqual(split_full_name("  Amina   Juma  "), ("Amina", "Juma"))
        self.assertEqual(split_full_name("Amina Juma Hassan"), ("Amina", "Juma Hassan"))
        self.assertIsNone(split_full_name("Amina"))
        self.assertIsNone(split_full_name(""))
        body = b'{"hello":"world"}'
        ts = str(int(time.time()))
        sig = sign_webhook_payload("whsec_x", ts, body)
        self.assertEqual(len(sig), 64)
        self.assertEqual(verify_webhook_signature("whsec_x", ts, sig, body), (True, "ok"))
        self.assertFalse(verify_webhook_signature("whsec_x", ts, sig, body + b" ")[0])
        self.assertFalse(verify_webhook_signature("whsec_y", ts, sig, body)[0])
        old = str(int(time.time()) - 301)
        self.assertFalse(verify_webhook_signature("whsec_x", old, sign_webhook_payload("whsec_x", old, body), body)[0])
        self.assertFalse(verify_webhook_signature("", ts, sig, body)[0])
        self.assertFalse(verify_webhook_signature("whsec_x", ts, "not-hex", body)[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
