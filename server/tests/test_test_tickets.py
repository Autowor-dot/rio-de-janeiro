"""End-to-end tests for demonstration (test-mode) ticketing.

Run from the project root:

    python server/tests/test_test_tickets.py

The server subprocess runs with NO Snippe keys (payments unconfigured), which
is exactly when /api/test-checkout is available. Verifies that test orders
are persistent and flagged, generate unique test tickets, replay safely,
never touch genuine inventory counters or verified revenue, and participate
in staff verification without ever looking like real paid admission.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from server.config import load_config  # noqa: E402
from server.service import ApiError, Service  # noqa: E402
from server import db as dbmod  # noqa: E402

ADMIN_EMAIL = "rio@gmail.com"
ADMIN_PASSWORD = "12345"


class Resp:
    def __init__(self, status, body, raw, headers):
        self.status, self.body, self.raw, self.headers = status, body, raw, headers

    @property
    def text(self):
        return self.raw.decode("utf-8", "replace")


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def request(method, url, body=None, headers=None, timeout=20):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = dict(headers or {})
    if data:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method)
    for k, v in hdrs.items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_body, status, resp_headers = resp.read(), resp.status, dict(resp.headers.items())
    except urllib.error.HTTPError as exc:
        raw_body, status, resp_headers = exc.read(), exc.code, dict(exc.headers.items())
        exc.close()
    parsed = None
    if raw_body:
        try:
            parsed = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            parsed = None
    return Resp(status, parsed, raw_body, resp_headers)


class TestTicketingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="rio-test-tickets-"))
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = os.environ.copy()
        for k in ("DATABASE_URL", "DATABASE_URL_UNPOOLED", "SNIPPE_API_KEY", "SNIPPE_WEBHOOK_SECRET", "SNIPPE_BASE_URL"):
            env.pop(k, None)
        env.update({
            "RIO_HOST": "127.0.0.1",
            "RIO_PORT": str(cls.port),
            "RIO_DB_PATH": str(cls.tmp / "test.sqlite3"),
            "ADMIN_EMAIL": ADMIN_EMAIL,
            "ADMIN_PASSWORD": ADMIN_PASSWORD,
            "PUBLIC_BASE_URL": cls.base,
            "SNIPPE_MODE": "sandbox",
        })
        cls.log_file = open(cls.tmp / "server.log", "wb")
        cls.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "server" / "app.py")], cwd=str(ROOT), env=env,
            stdout=cls.log_file, stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 20
        up = False
        while time.time() < deadline:
            try:
                if request("GET", cls.base + "/healthz", timeout=2).status == 200:
                    up = True
                    break
            except Exception:
                pass
            if cls.proc.poll() is not None:
                break
            time.sleep(0.15)
        if not up:
            raise RuntimeError("server did not start: " + (cls.tmp / "server.log").read_text("utf-8", "replace"))
        cls.token = ""
        cls.seq = 0
        cls.admin_login()
        cls.event = cls.create_event()
        cls.order = None
        cls.order_key = None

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
        if os.environ.get("RIO_KEEP_TEST_TMP") != "1":
            shutil.rmtree(cls.tmp, ignore_errors=True)
        else:
            print("Kept test dir:", cls.tmp)

    # helpers -----------------------------------------------------------------
    @classmethod
    def admin_login(cls):
        r = request("POST", cls.base + "/api/admin/login", {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, {"Origin": cls.base})
        assert r.status == 200, (r.status, r.text)
        cls.token = r.headers.get("Set-Cookie", "").split(";", 1)[0].split("=", 1)[1]

    def admin(self, method, path, body=None):
        hdrs = {"Cookie": f"rio_admin={self.token}", "Origin": self.base}
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            hdrs["X-Requested-With"] = "rio-admin"
        return request(method, self.base + path, body, hdrs)

    def pub(self, method, path, body=None, headers=None):
        return request(method, self.base + path, body, headers)

    def next_phone(self):
        type(self).seq += 1
        return f"074{self.seq:06d}4"

    @classmethod
    def create_event(cls):
        future = (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%d")
        payload = {
            "title": f"Test Mode Night {uuid.uuid4().hex[:6]}",
            "description": "Automated test-mode ticketing event.",
            "poster": "", "posterAlt": "Test Mode Night",
            "date": future, "startTime": "21:00", "endTime": "03:00",
            "venue": "Hamugembe, Bukoba, Kagera, Tanzania",
            "category": "Nightlife", "status": "draft", "archiveAsPast": False,
            "tickets": [
                {"name": "Normal", "description": "Standard", "priceTZS": 10000, "quantity": 300, "salesCloseDate": ""},
                {"name": "VIP", "description": "Best seats", "priceTZS": 50000, "quantity": 30, "salesCloseDate": ""},
                {"name": "Cheap", "description": "Below minimum", "priceTZS": 100, "quantity": 5, "salesCloseDate": ""},
                {"name": "SoldOut", "description": "No stock", "priceTZS": 10000, "quantity": 0, "salesCloseDate": ""},
            ],
            "payment": {"enabled": False, "instructions": "", "recipientName": "", "phoneNumber": "", "methodLabel": ""},
        }
        # admin() is an instance helper; replicate via class token here.
        hdrs = {"Cookie": f"rio_admin={cls.token}", "Origin": cls.base, "X-Requested-With": "rio-admin"}
        r = request("POST", cls.base + "/api/admin/events", payload, hdrs)
        assert r.status == 201, (r.status, r.text)
        ev = r.body["event"]
        r = request("POST", cls.base + f"/api/admin/events/{ev['id']}/status", {"status": "published"}, hdrs)
        assert r.status == 200, (r.status, r.text)
        return r.body["event"]

    def category(self, name):
        for t in self.event["tickets"]:
            if t["name"] == name:
                return t
        raise AssertionError(f"missing category {name}")

    def public_event(self):
        r = self.pub("GET", f"/api/events/{self.event['id']}")
        self.assertEqual(r.status, 200, r.text)
        return r.body["event"]

    def do_test_checkout(self, items, *, phone=None, email="amina@example.com", name="Amina Juma", key=None):
        phone = phone or self.next_phone()
        key = key or ("ck-" + uuid.uuid4().hex)
        payload = {
            "eventId": self.event["id"],
            "items": [{"categoryId": cid, "qty": qty} for cid, qty in items],
            "customer": {"fullName": name, "phone": phone, "email": email},
            "network": "mpesa",
        }
        return self.pub("POST", "/api/test-checkout", payload, {"X-Idempotency-Key": key, "Origin": self.base}), key

    # tests -------------------------------------------------------------------
    def test_01_create_test_order_tickets_and_separation(self):
        normal, vip = self.category("Normal"), self.category("VIP")
        before = {t["id"]: (t["remaining"], t["sold"], t["reserved"]) for t in self.public_event()["tickets"]}

        r, key = self.do_test_checkout([(normal["id"], 2), (vip["id"], 1)])
        self.assertEqual(r.status, 201, r.text)
        self.assertFalse(r.body["replayed"])
        order = r.body["order"]
        type(self).order, type(self).order_key = order, key
        self.assertEqual(order["status"], "completed")
        self.assertTrue(order["isTest"])
        self.assertEqual(order["totalTZS"], 70000)
        self.assertEqual(order["payment"]["providerId"], "simulated")
        self.assertTrue(order["payment"]["isTest"])
        self.assertEqual(order["payment"]["amountTZS"], 70000)
        self.assertEqual(order["payment"]["status"], "completed")

        tickets = order["tickets"]
        self.assertEqual(len(tickets), 3)
        self.assertEqual(len({t["id"] for t in tickets}), 3)
        self.assertEqual(len({t["token"] for t in tickets}), 3)
        for t in tickets:
            self.assertTrue(t["isTest"], t)
            self.assertEqual(len(t["token"]), 32, t["token"])
            self.assertEqual(t["status"], "valid")
            self.assertIn(t["orderRef"], order["ref"])
        prices = sorted(t["priceTZS"] for t in tickets)
        self.assertEqual(prices, [10000, 10000, 50000])

        after = {t["id"]: (t["remaining"], t["sold"], t["reserved"]) for t in self.public_event()["tickets"]}
        self.assertEqual(after[normal["id"]], (298, 2, 0), "simulated sale must count as sold")
        self.assertEqual(after[vip["id"]], (29, 1, 0))
        self.assertEqual(after[self.category("Cheap")["id"]], before[self.category("Cheap")["id"]])

        stats = self.admin("GET", "/api/admin/overview").body["stats"]
        self.assertEqual(stats["verifiedRevenueTZS"], 0)
        self.assertEqual(stats["paidOrders"], 0)
        self.assertEqual(stats["ordersTotal"], 0)
        self.assertEqual(stats["ticketsIssued"], 0)
        self.assertEqual(stats["ticketsSold"], 3)
        self.assertEqual(stats["testOrders"], 1)
        self.assertEqual(stats["testRevenueTZS"], 70000)
        self.assertEqual(stats["testTicketsIssued"], 3)
        self.assertEqual(stats["testTicketsCheckedIn"], 0)
        pub = self.public_event()
        pub_normal = next(t for t in pub["tickets"] if t["name"] == "Normal")
        pub_vip = next(t for t in pub["tickets"] if t["name"] == "VIP")
        self.assertEqual((pub_normal["sold"], pub_normal["reserved"], pub_normal["remaining"], pub_normal["testIssued"]), (2, 0, 298, 2))
        self.assertEqual((pub_vip["sold"], pub_vip["reserved"], pub_vip["remaining"], pub_vip["testIssued"]), (1, 0, 29, 1))
        ov = self.admin("GET", "/api/admin/overview").body
        es = next(e for e in ov["events"] if e["eventId"] == self.event["id"])
        self.assertEqual(
            (es["capacity"], es["sold"], es["reserved"], es["remaining"], es["successfulPayments"], es["revenueTZS"], es["testTicketsIssued"], es["simulatedPayments"], es["simulatedRevenueTZS"]),
            (335, 3, 0, 332, 0, 0, 3, 1, 70000),
        )
        self.assertEqual(ov["eventTotals"]["testTicketsIssued"], sum(e["testTicketsIssued"] for e in ov["events"]))

    def test_02_replay_same_key_never_duplicates(self):
        normal = self.category("Normal")
        r, _ = self.do_test_checkout([(normal["id"], 2), (self.category("VIP")["id"], 1)], key=self.order_key)
        self.assertEqual(r.status, 200, r.text)
        self.assertTrue(r.body["replayed"])
        self.assertEqual(r.body["order"]["ref"], self.order["ref"])
        admin_order = self.admin("GET", f"/api/admin/orders/{self.order['ref']}").body["order"]
        self.assertEqual(len(admin_order["tickets"]), 3)
        stats = self.admin("GET", "/api/admin/overview").body["stats"]
        self.assertEqual(stats["testTicketsIssued"], 3)

    def test_03_validation_and_stock_guards(self):
        normal = self.category("Normal")
        r, _ = self.do_test_checkout([(normal["id"], 1)], phone="12345")
        self.assertEqual(r.status, 400, r.text)
        r, _ = self.do_test_checkout([(normal["id"], 1)], email="")
        self.assertEqual(r.status, 400, r.text)
        r, _ = self.do_test_checkout([(self.category("SoldOut")["id"], 1)])
        self.assertEqual(r.status, 409, r.text)
        self.assertEqual(r.body.get("code"), "insufficient_stock")
        r, _ = self.do_test_checkout([(self.category("Cheap")["id"], 1)])
        self.assertEqual(r.status, 400, r.text)
        r = self.pub("POST", "/api/test-checkout", {
            "eventId": self.event["id"], "items": [],
            "customer": {"fullName": "Amina Juma", "phone": self.next_phone(), "email": "a@example.com"},
        }, {"X-Idempotency-Key": "ck-" + uuid.uuid4().hex, "Origin": self.base})
        self.assertEqual(r.status, 400, r.text)

    def test_04_staff_verify_and_check_in_test_ticket(self):
        tickets = self.order["tickets"]
        tok1, tok2 = tickets[0]["token"], tickets[1]["token"]

        look = self.admin("GET", f"/api/admin/tickets/lookup?token={tok1}")
        self.assertEqual(look.status, 200, look.text)
        self.assertEqual(look.body["status"], "valid_test")
        self.assertTrue(look.body["isTest"])
        self.assertTrue(look.body["ticket"]["isTest"])
        self.assertEqual(look.body["ticket"]["eventTitle"], self.event["title"])

        done = self.admin("POST", "/api/admin/tickets/check-in", {"token": tok1})
        self.assertEqual(done.status, 200, done.text)
        self.assertEqual(done.body["status"], "checked_in")
        self.assertTrue(done.body["checkedIn"])
        self.assertTrue(done.body["isTest"])

        again = self.admin("POST", "/api/admin/tickets/check-in", {"token": tok1})
        self.assertEqual(again.status, 409, again.text)
        self.assertEqual(again.body.get("code"), "already_used")

        look2 = self.admin("GET", f"/api/admin/tickets/lookup?token={tok1}")
        self.assertEqual(look2.body["status"], "already_used")
        self.assertTrue(look2.body["isTest"])

        manual = self.admin("GET", f"/api/admin/tickets/lookup?token={tok2}")
        self.assertEqual(manual.body["status"], "valid_test")

        bogus = self.admin("GET", "/api/admin/tickets/lookup?token=test_bogustoken123456")
        self.assertEqual(bogus.body["status"], "invalid")
        self.assertIsNone(bogus.body["ticket"])

        stats = self.admin("GET", "/api/admin/overview").body["stats"]
        self.assertEqual(stats["testTicketsCheckedIn"], 1)
        self.assertEqual(stats["ticketsCheckedIn"], 0, "test check-in leaked into genuine check-ins")

    def test_06_test_checkout_rate_limit(self):
        before = self.admin("GET", "/api/admin/overview").body["stats"]["testOrders"]
        allowance = 10 - int(before)
        self.assertGreaterEqual(allowance, 1)
        created = 0
        last = None
        for _ in range(allowance + 3):
            r, _key = self.do_test_checkout([(self.category("Normal")["id"], 1)])
            last = r
            if r.status == 201:
                created += 1
            elif r.status == 429:
                break
        self.assertEqual(created, allowance)
        self.assertIsNotNone(last)
        self.assertEqual(last.status, 429)
        self.assertEqual(last.body.get("code"), "rate_limited")
        self.assertIn("wait a few minutes", last.text)

    def test_05_test_checkout_disabled_when_payments_configured(self):
        tmp = Path(tempfile.mkdtemp(prefix="rio-testmode-unit-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        db_path = tmp / "unit.sqlite3"
        dbmod.init_db(db_path)
        cfg = load_config({
            "SNIPPE_API_KEY": "snp_test_unitkey123",
            "ADMIN_EMAIL": ADMIN_EMAIL, "ADMIN_PASSWORD": ADMIN_PASSWORD,
        })
        from dataclasses import replace
        cfg = replace(cfg, db_path=db_path)
        svc = Service(cfg)
        self.assertTrue(cfg.payments_enabled)
        self.assertFalse(cfg.test_checkout_enabled)
        with self.assertRaises(ApiError) as ctx:
            svc.test_checkout(
                {"eventId": "whatever", "items": [{"categoryId": "cat_0123abcd", "qty": 1}],
                 "customer": {"fullName": "Amina Juma", "phone": "0741234564", "email": "a@example.com"}},
                "ck-unit-test-1234", self.base,
            )
        self.assertEqual(ctx.exception.code, "test_mode_disabled")


if __name__ == "__main__":
    unittest.main()
