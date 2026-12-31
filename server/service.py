"""Business logic for the Rio de Janeiro ticketing server.

Everything that touches money, stock or tickets lives here so that the HTTP
layer stays thin. Rules that matter:

* Prices and totals are ALWAYS recalculated on the server from the database.
* Stock is reserved atomically (BEGIN IMMEDIATE) when an order is created and
  released when a payment fails, is cancelled or expires. Tickets are only
  issued from a verified payment (signed webhook, or an authenticated status
  check against Snippe) and never from anything the browser claims.
* Duplicate checkouts are prevented by the client-supplied idempotency key
  stored in ``orders.checkout_key`` (UNIQUE).
* Duplicate webhooks are ignored by event id (``webhook_events``) and every
  state transition is idempotent.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import urllib.parse
from datetime import timedelta
from typing import Any, Mapping

from . import db
from .config import Config
from .snippe import SnippeClient, SnippeError, SnippeUnavailable, verify_webhook_signature

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
MAX_TICKETS_PER_ORDER = 20
MIN_ONLINE_AMOUNT_TZS = 500
MAX_PRICE_TZS = 1_000_000_000
MAX_QTY = 1_000_000
SESSION_TTL_SECONDS = 8 * 60 * 60
PBKDF2_ITERATIONS = 260_000
STALE_PAYMENT_SECONDS = 15 * 60  # keep holding stock this long if Snippe is unreachable
LOGIN_MAX_FAILURES = 8
LOGIN_WINDOW_SECONDS = 600

REF_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

# Mobile-money networks supported by Snippe for Tanzania. Prefixes are shown
# only as a helper to suggest a default in the UI: Snippe itself routes the
# USSD push using the phone number, and NO provider field is sent to Snippe.
NETWORKS = [
    {"id": "mpesa", "name": "M-Pesa", "prefixes": ["74", "75", "76"], "hint": "Vodacom M-Pesa"},
    {"id": "mixx", "name": "Mixx by Yas", "prefixes": ["71", "65", "67"], "hint": "Mixx by Yas (Tigo Pesa)"},
    {"id": "airtel", "name": "Airtel Money", "prefixes": ["78", "79"], "hint": "Airtel Money"},
    {"id": "halopesa", "name": "HaloPesa", "prefixes": ["62"], "hint": "HaloPesa (Halotel)"},
]
NETWORK_IDS = {n["id"] for n in NETWORKS} | {"other", ""}

EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
SAFE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
CAT_ID_RE = re.compile(r"^cat_[a-f0-9]{8,32}$")


class ApiError(Exception):
    """An error that maps directly to a JSON HTTP response."""

    def __init__(self, status: int, message: str, code: str = "error", details: Any = None):
        super().__init__(message)
        self.status = int(status)
        self.message = str(message)
        self.code = code
        self.details = details


class _ReplayRace(Exception):
    """Internal: a concurrent checkout with the same idempotency key won the insert.

    Raised inside the reservation transaction so it rolls back (releasing the
    stock it reserved), then the caller returns the winner's order as a replay.
    """

    def __init__(self, checkout_key: str):
        super().__init__(checkout_key)
        self.checkout_key = checkout_key


# ---------------------------------------------------------------------------
# Small pure helpers
# ---------------------------------------------------------------------------
def new_order_ref() -> str:
    return "RJ-" + "".join(secrets.choice(REF_ALPHABET) for _ in range(8))


def new_token(nbytes: int = 24) -> str:
    return secrets.token_urlsafe(nbytes)


def new_category_id() -> str:
    return "cat_" + secrets.token_hex(8)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def slugify(text: str) -> str:
    text = str(text or "").lower().strip()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return (text[:48] or "event").strip("-") or "event"


def normalize_phone(raw: Any) -> str | None:
    """Return the Tanzanian mobile number as 255XXXXXXXXX, or None if invalid."""
    s = str(raw or "").strip()
    s = re.sub(r"[\s\-().]", "", s)
    if s.startswith("+"):
        s = s[1:]
    if s.startswith("00"):
        s = s[2:]
    if re.fullmatch(r"0[67]\d{8}", s):  # 07XXXXXXXX
        s = "255" + s[1:]
    elif re.fullmatch(r"[67]\d{8}", s):  # 7XXXXXXXX (9 digits)
        s = "255" + s
    if not re.fullmatch(r"255[67]\d{8}", s):
        return None
    return s


def suggest_network(phone255: str) -> str:
    if not phone255 or len(phone255) != 12:
        return ""
    prefix = phone255[3:5]
    for net in NETWORKS:
        if prefix in net["prefixes"]:
            return net["id"]
    return "other"


def split_full_name(raw: Any) -> tuple[str, str] | None:
    name = re.sub(r"\s+", " ", str(raw or "").strip())
    if len(name) < 3 or len(name) > 120:
        return None
    words = name.split(" ")
    if len(words) < 2:
        return None
    first = words[0][:60]
    last = " ".join(words[1:])[:80]
    if not first or not last:
        return None
    return first, last


def valid_email(raw: Any) -> str | None:
    email = str(raw or "").strip()
    if len(email) > 160 or not EMAIL_RE.match(email):
        return None
    return email


def money_int(value: Any) -> int | None:
    try:
        if isinstance(value, bool):
            return None
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n


def s(n: Any) -> str:
    return "" if n is None else str(n)


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------
class Service:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.snippe = SnippeClient(cfg.snippe_api_key, cfg.snippe_base_url, timeout=cfg.snippe_timeout_seconds)
        self._reconcile_lock = threading.Lock()

    # -- database shortcuts ------------------------------------------------
    def _conn(self):
        # db.open_db picks PostgreSQL when DATABASE_URL is configured, else SQLite.
        return db.open_db(self.cfg)

    def _lock_categories(self, conn, category_ids) -> None:
        """Lock category rows in a deterministic order (PostgreSQL row locks).

        Every transaction that changes stock takes category locks sorted by
        id, which makes deadlocks between concurrent checkouts / webhooks /
        admin edits impossible. SQLite strips FOR UPDATE (single writer).
        """
        for cid in sorted({s(c) for c in category_ids if c}):
            conn.execute("SELECT id FROM ticket_categories WHERE id = ? FOR UPDATE", (cid,))

    # ======================================================================
    # OFFICIAL DEFAULTS / SETTINGS
    # ======================================================================
    def official_defaults(self) -> dict:
        return {
            "businessName": "Rio de Janeiro",
            "listingName": "Rio De Jenairo Hotel, Bar",
            "contactNumber": "+255 714 948 693",
            "whatsappNumber": "+255 714 948 693",
            "whatsappUrl": "https://wa.me/255714948693",
            "instagramUrl": "https://www.instagram.com/riodejaneirobukoba/",
            "defaultVenue": "Hamugembe, Bukoba, Kagera, Tanzania",
            "paymentInstructionPlaceholder": "Payment instructions will be announced. Please contact Rio de Janeiro for ticket enquiries.",
            "futurePaymentMethodLabels": ["M-Pesa", "Airtel Money", "Mixx by Yas", "HaloPesa"],
            "officialConfirmed": False,
        }

    def get_settings(self) -> dict:
        defaults = self.official_defaults()
        with self._conn() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = 'business'").fetchone()
        if not row:
            return defaults
        try:
            saved = json.loads(row["value"])
        except ValueError:
            return defaults
        merged = dict(defaults)
        merged.update(saved if isinstance(saved, dict) else {})
        return merged

    def save_settings(self, values: Mapping[str, Any], confirm_official_override: bool = False) -> dict:
        defaults = self.official_defaults()
        values = values if isinstance(values, Mapping) else {}
        official_keys = ["businessName", "contactNumber", "whatsappNumber", "whatsappUrl", "instagramUrl", "defaultVenue"]
        saved = dict(defaults)
        for key in official_keys:
            proposed = defaults[key] if values.get(key) is None else str(values.get(key)).strip()
            if proposed == defaults[key]:
                saved[key] = defaults[key]
            elif confirm_official_override:
                saved[key] = proposed
            # Unconfirmed overrides are ignored; the official default stays.
        placeholder = str(values.get("paymentInstructionPlaceholder") or defaults["paymentInstructionPlaceholder"]).strip()
        saved["paymentInstructionPlaceholder"] = placeholder[:1000] or defaults["paymentInstructionPlaceholder"]
        saved["officialConfirmed"] = bool(confirm_official_override) and any(saved[k] != defaults[k] for k in official_keys)
        with self._conn() as conn:
            with db.write_tx(conn):
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES ('business', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (json.dumps(saved),),
                )
        return saved

    def reset_settings(self) -> dict:
        with self._conn() as conn:
            with db.write_tx(conn):
                conn.execute("DELETE FROM settings WHERE key = 'business'")
        return self.official_defaults()

    # ======================================================================
    # ADMIN AUTH
    # ======================================================================
    @staticmethod
    def _hash_password(password: str, salt: bytes) -> str:
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
        return salt.hex() + "$" + digest.hex()

    @staticmethod
    def _check_password(password: str, stored: str) -> bool:
        try:
            salt_hex, digest_hex = stored.split("$", 1)
            salt = bytes.fromhex(salt_hex)
        except (ValueError, AttributeError):
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
        return hmac.compare_digest(digest.hex(), digest_hex)

    def bootstrap_admin(self) -> str:
        """Create/update the admin from env vars. Returns a status message."""
        email = self.cfg.admin_email
        password = self.cfg.admin_password
        with self._conn() as conn:
            with db.write_tx(conn):
                # Serialise concurrent cold starts (several serverless instances
                # booting at once must not race to insert the first admin).
                db.xact_lock(conn, "rio_bootstrap_admin")
                existing = conn.execute("SELECT id, email, password_hash FROM admins LIMIT 1").fetchone()
                if not email or not password:
                    if existing:
                        return "Admin login uses the existing stored account (ADMIN_EMAIL/ADMIN_PASSWORD not set)."
                    return "DISABLED: no admin account exists and ADMIN_EMAIL/ADMIN_PASSWORD are not set."
                if len(password) < 5:
                    raise ValueError("ADMIN_PASSWORD must be at least 5 characters.")
                if not valid_email(email):
                    raise ValueError("ADMIN_EMAIL must be a valid email address.")
                now = db.now_iso()
                if (
                    existing
                    and s(existing["email"]).lower() == email
                    and self._check_password(password, existing["password_hash"])
                    and not conn.execute("SELECT 1 FROM admins WHERE id <> ? LIMIT 1", (existing["id"],)).fetchone()
                ):
                    # Unchanged credentials: no rewrite (keeps cold starts cheap).
                    conn.execute("DELETE FROM admin_sessions WHERE expires_at < ?", (now,))
                    return "Admin account matches ADMIN_EMAIL/ADMIN_PASSWORD."
                salt = secrets.token_bytes(16)
                pw_hash = self._hash_password(password, salt)
                if existing:
                    changed = not self._check_password(password, existing["password_hash"])
                    conn.execute(
                        "UPDATE admins SET email = ?, password_hash = ?, updated_at = ? WHERE id = ?",
                        (email, pw_hash, now, existing["id"]),
                    )
                    conn.execute("DELETE FROM admins WHERE id <> ?", (existing["id"],))
                    if changed:
                        conn.execute("DELETE FROM admin_sessions")
                else:
                    conn.execute(
                        "INSERT INTO admins (email, password_hash, created_at, updated_at) VALUES (?, ?, ?, ?)",
                        (email, pw_hash, now, now),
                    )
                conn.execute("DELETE FROM admin_sessions WHERE expires_at < ?", (now,))
        return "Admin account seeded from environment."

    # -- login throttle (DB-backed: shared by all serverless instances) -----
    def login_throttle_blocked(self, ip: str) -> bool:
        cutoff = db.iso_after(-LOGIN_WINDOW_SECONDS)
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM login_attempts WHERE ip = ? AND attempted_at >= ?",
                (str(ip or "unknown"), cutoff),
            ).fetchone()
        return int(row["n"]) >= LOGIN_MAX_FAILURES

    def login_throttle_fail(self, ip: str) -> None:
        now = db.now_iso()
        cutoff = db.iso_after(-LOGIN_WINDOW_SECONDS)
        with self._conn() as conn:
            with db.write_tx(conn):
                conn.execute("DELETE FROM login_attempts WHERE attempted_at < ?", (cutoff,))
                conn.execute("INSERT INTO login_attempts (ip, attempted_at) VALUES (?, ?)", (str(ip or "unknown"), now))

    def login_throttle_clear(self, ip: str) -> None:
        with self._conn() as conn:
            with db.write_tx(conn):
                conn.execute("DELETE FROM login_attempts WHERE ip = ?", (str(ip or "unknown"),))

    def login(self, email: Any, password: Any) -> dict:
        email_n = str(email or "").strip().lower()
        password = str(password or "")
        with self._conn() as conn:
            row = conn.execute("SELECT id, email, password_hash FROM admins WHERE email = ?", (email_n,)).fetchone()
            if not row or not self._check_password(password, row["password_hash"]):
                raise ApiError(401, "Incorrect email or password", "invalid_credentials")
            token = new_token(32)
            now = db.now_iso()
            expires = db.iso_after(SESSION_TTL_SECONDS)
            with db.write_tx(conn):
                conn.execute("DELETE FROM admin_sessions WHERE expires_at < ?", (now,))
                conn.execute(
                    "INSERT INTO admin_sessions (token_hash, admin_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                    (sha256_hex(token), row["id"], now, expires),
                )
        return {"token": token, "email": row["email"], "expiresAt": expires}

    def get_session(self, token: str | None) -> dict | None:
        if not token:
            return None
        with self._conn() as conn:
            row = conn.execute(
                """SELECT s.admin_id, s.expires_at, a.email FROM admin_sessions s
                   JOIN admins a ON a.id = s.admin_id WHERE s.token_hash = ?""",
                (sha256_hex(token),),
            ).fetchone()
        if not row or row["expires_at"] < db.now_iso():
            return None
        return {"adminId": row["admin_id"], "email": row["email"], "expiresAt": row["expires_at"]}

    def logout(self, token: str | None) -> None:
        if not token:
            return
        with self._conn() as conn:
            with db.write_tx(conn):
                conn.execute("DELETE FROM admin_sessions WHERE token_hash = ?", (sha256_hex(token),))

    # ======================================================================
    # EVENTS & TICKET CATEGORIES (admin + public projections)
    # ======================================================================
    @staticmethod
    def _category_remaining(row: Mapping[str, Any]) -> int:
        return max(0, int(row["total_qty"]) - int(row["sold"]) - int(row["reserved"]))

    @staticmethod
    def _sales_closed(row: Mapping[str, Any], today: str) -> bool:
        close = s(row["sales_close_date"])
        return bool(close) and today > close

    def _category_json(self, row: Mapping[str, Any], admin: bool, today: str, test_issued: int = 0) -> dict:
        remaining = self._category_remaining(row)
        data = {
            "id": row["id"],
            "name": row["name"],
            "description": row["description"],
            "priceTZS": int(row["price_tzs"]),
            "quantity": int(row["total_qty"]),
            "sold": int(row["sold"]),
            "reserved": int(row["reserved"]),
            "remaining": remaining,
            "testIssued": int(test_issued),
            "salesCloseDate": row["sales_close_date"],
            "salesClosed": self._sales_closed(row, today),
            "sortOrder": int(row["sort_order"]),
            "active": bool(row["active"]),
            "revenueTZS": int(row["sold"]) * int(row["price_tzs"]),
        }
        return data

    def _load_events(self, conn, public_only: bool) -> list[dict]:
        today = db.today_eat()
        if public_only:
            events = conn.execute(
                "SELECT * FROM events WHERE status = 'published' ORDER BY (date = '') ASC, date ASC, start_time ASC, created_at ASC"
            ).fetchall()
        else:
            events = conn.execute("SELECT * FROM events ORDER BY created_at DESC").fetchall()
        cats = conn.execute("SELECT * FROM ticket_categories ORDER BY event_id, sort_order ASC, created_at ASC").fetchall()
        # Demonstration tickets are counted separately and never merged into
        # the genuine sold/reserved counters above.
        test_counts = {
            r["category_id"]: int(r["n"])
            for r in conn.execute(
                "SELECT category_id, COUNT(*) AS n FROM tickets WHERE COALESCE(is_test,0) = 1 GROUP BY category_id"
            ).fetchall()
        }
        by_event: dict[str, list] = {}
        for c in cats:
            by_event.setdefault(c["event_id"], []).append(c)
        out = []
        for ev in events:
            rows = by_event.get(ev["id"], [])
            tickets = []
            for c in rows:
                if public_only and not c["active"]:
                    continue
                tickets.append(self._category_json(c, not public_only, today, test_counts.get(c["id"], 0)))
            try:
                payment = json.loads(ev["payment_json"] or "{}")
            except ValueError:
                payment = {}
            event = {
                "id": ev["id"],
                "title": ev["title"],
                "description": ev["description"],
                "poster": ev["poster"],
                "posterAlt": ev["poster_alt"] or ev["title"],
                "date": ev["date"],
                "startTime": ev["start_time"],
                "endTime": ev["end_time"],
                "venue": ev["venue"],
                "category": ev["category"],
                "status": ev["status"],
                "archiveAsPast": bool(ev["archive_as_past"]),
                "tickets": tickets,
                "payment": {
                    "enabled": bool(payment.get("enabled")),
                    "instructions": s(payment.get("instructions")),
                    "recipientName": s(payment.get("recipientName")),
                    "phoneNumber": s(payment.get("phoneNumber")),
                    "methodLabel": s(payment.get("methodLabel")),
                },
                "createdAt": ev["created_at"],
                "updatedAt": ev["updated_at"],
            }
            if public_only:
                event["purchasable"] = self._event_purchasable(event, today)
            out.append(event)
        return out

    def _event_purchasable(self, event: Mapping[str, Any], today: str) -> bool:
        if event["status"] != "published" or event["archiveAsPast"]:
            return False
        date = s(event["date"])
        if date and date < today:
            return False
        return any(t["active"] and not t["salesClosed"] and t["remaining"] > 0 for t in event["tickets"])

    def list_public_events(self) -> list[dict]:
        with self._conn() as conn:
            return self._load_events(conn, public_only=True)

    def get_public_event(self, event_id: str) -> dict:
        with self._conn() as conn:
            events = self._load_events(conn, public_only=True)
        for ev in events:
            if ev["id"] == event_id:
                return ev
        raise ApiError(404, "Event not found.", "not_found")

    def list_events(self) -> list[dict]:
        with self._conn() as conn:
            return self._load_events(conn, public_only=False)

    def get_event(self, event_id: str) -> dict:
        for ev in self.list_events():
            if ev["id"] == event_id:
                return ev
        raise ApiError(404, "Event not found.", "not_found")

    # -- validation ---------------------------------------------------------
    def _clean_ticket_inputs(self, raw_tickets: Any) -> list[dict]:
        if not isinstance(raw_tickets, list) or not raw_tickets:
            raise ApiError(400, "Add at least one ticket category.", "validation_error")
        if len(raw_tickets) > 20:
            raise ApiError(400, "An event can have at most 20 ticket categories.", "validation_error")
        cleaned = []
        seen_names = set()
        for i, t in enumerate(raw_tickets, start=1):
            if not isinstance(t, Mapping):
                raise ApiError(400, f"Ticket category {i} is invalid.", "validation_error")
            name = re.sub(r"\s+", " ", str(t.get("name") or "").strip())
            if not name:
                raise ApiError(400, f"Ticket category {i}: name is required.", "validation_error")
            if len(name) > 60:
                raise ApiError(400, f"Ticket category {i}: name is too long (max 60 characters).", "validation_error")
            if name.lower() in seen_names:
                raise ApiError(400, f"Ticket category {i}: “{name}” is listed more than once.", "validation_error")
            seen_names.add(name.lower())
            description = str(t.get("description") or "").strip()
            if len(description) > 200:
                raise ApiError(400, f"Ticket category {i}: description is too long (max 200 characters).", "validation_error")
            price = money_int(t.get("priceTZS", t.get("price")))
            if price is None or price < 0 or price > MAX_PRICE_TZS:
                raise ApiError(400, f"Ticket category {i}: enter a valid TZS price (0 or more).", "validation_error")
            qty = money_int(t.get("quantity", t.get("totalQty")))
            if qty is None or qty < 0 or qty > MAX_QTY:
                raise ApiError(400, f"Ticket category {i}: enter a valid available quantity (0 or more).", "validation_error")
            close = str(t.get("salesCloseDate") or "").strip()
            if close and not db.valid_date(close):
                raise ApiError(400, f"Ticket category {i}: sales closing date is invalid.", "validation_error")
            tid = str(t.get("id") or "").strip()
            cleaned.append({
                "id": tid if CAT_ID_RE.match(tid) else "",
                "name": name,
                "description": description,
                "priceTZS": price,
                "quantity": qty,
                "salesCloseDate": close,
            })
        return cleaned

    def _clean_event_payload(self, payload: Mapping[str, Any]) -> dict:
        if not isinstance(payload, Mapping):
            raise ApiError(400, "Invalid request body.", "validation_error")
        title = re.sub(r"\s+", " ", str(payload.get("title") or "").strip())
        description = str(payload.get("description") or "").strip()
        date = str(payload.get("date") or "").strip()
        start = str(payload.get("startTime") or "").strip()
        end = str(payload.get("endTime") or "").strip()
        venue = str(payload.get("venue") or "").strip()
        poster = str(payload.get("poster") or "")
        poster_alt = str(payload.get("posterAlt") or "").strip()[:200]
        category = str(payload.get("category") or "Event").strip()[:40] or "Event"
        status = "published" if payload.get("status") == "published" else "draft"
        archive = 1 if payload.get("archiveAsPast") else 0
        if not title:
            raise ApiError(400, "Event title is required.", "validation_error")
        if len(title) > 140:
            raise ApiError(400, "Event title is too long (max 140 characters).", "validation_error")
        if not description:
            raise ApiError(400, "Event description is required.", "validation_error")
        if len(description) > 8000:
            raise ApiError(400, "Event description is too long (max 8000 characters).", "validation_error")
        if not db.valid_date(date):
            raise ApiError(400, "Event date is required (YYYY-MM-DD).", "validation_error")
        if not db.valid_time(start):
            raise ApiError(400, "Starting time is required (HH:MM).", "validation_error")
        if end and not db.valid_time(end):
            raise ApiError(400, "Ending time must be HH:MM.", "validation_error")
        if not venue:
            raise ApiError(400, "Venue is required.", "validation_error")
        if len(venue) > 200:
            raise ApiError(400, "Venue is too long.", "validation_error")
        if poster:
            ok = (
                (poster.startswith("data:image/webp;base64,") or poster.startswith("data:image/jpeg;base64,")
                 or poster.startswith("data:image/png;base64,"))
                and len(poster) <= 5_000_000
            ) or (poster.startswith("assets/images/") and len(poster) <= 300) or (
                (poster.startswith("https://") or poster.startswith("http://")) and len(poster) <= 1000
            )
            if not ok:
                raise ApiError(400, "Poster must be an uploaded JPG/PNG/WebP image (max ~3.5 MB) or a site image path.", "validation_error")
        pay = payload.get("payment") if isinstance(payload.get("payment"), Mapping) else {}
        pay_enabled = bool(pay.get("enabled"))
        payment = {
            "enabled": pay_enabled,
            "instructions": str(pay.get("instructions") or "").strip()[:1000],
            "recipientName": str(pay.get("recipientName") or "").strip()[:120],
            "phoneNumber": str(pay.get("phoneNumber") or "").strip()[:40],
            "methodLabel": str(pay.get("methodLabel") or "").strip()[:60],
        }
        if pay_enabled and not all([payment["instructions"], payment["recipientName"], payment["phoneNumber"], payment["methodLabel"]]):
            raise ApiError(400, "Payment instructions, recipient name, phone and method are required when manual payment details are enabled.", "validation_error")
        tickets = self._clean_ticket_inputs(payload.get("tickets"))
        return {
            "title": title, "description": description, "poster": poster, "posterAlt": poster_alt,
            "date": date, "startTime": start, "endTime": end, "venue": venue, "category": category,
            "status": status, "archiveAsPast": archive, "payment": payment, "tickets": tickets,
        }

    def _sync_categories(self, conn, event_id: str, tickets: list[dict], now: str) -> None:
        """Reconcile the submitted category rows with stored inventory safely.

        * Rows with an existing id are updated; total can never drop below
          sold + reserved (409).
        * Rows without an id are inserted.
        * Stored categories that were omitted from the form are deleted when
          they have never sold/reserved anything, otherwise hidden (active=0)
          so historical orders and tickets keep their references.
        """
        # Lock rows in id order so two concurrent edits (or an edit racing a
        # checkout) serialise cleanly on PostgreSQL; SQLite strips FOR UPDATE.
        existing = {
            r["id"]: r
            for r in conn.execute("SELECT * FROM ticket_categories WHERE event_id = ? ORDER BY id FOR UPDATE", (event_id,)).fetchall()
        }
        seen_ids = set()
        for index, t in enumerate(tickets):
            if t["id"] and t["id"] in existing:
                row = existing[t["id"]]
                seen_ids.add(t["id"])
                floor = int(row["sold"]) + int(row["reserved"])
                if t["quantity"] < floor:
                    raise ApiError(
                        409,
                        f"“{row['name']}”: available quantity cannot be lower than sold + reserved ({floor}).",
                        "inventory_conflict",
                    )
                conn.execute(
                    """UPDATE ticket_categories SET name = ?, description = ?, price_tzs = ?, total_qty = ?,
                       sales_close_date = ?, sort_order = ?, active = 1, updated_at = ? WHERE id = ? AND event_id = ?""",
                    (t["name"], t["description"], t["priceTZS"], t["quantity"], t["salesCloseDate"], index, now, t["id"], event_id),
                )
            else:
                conn.execute(
                    """INSERT INTO ticket_categories
                       (id, event_id, name, description, price_tzs, total_qty, sold, reserved, sales_close_date, sort_order, active, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?, ?, 1, ?, ?)""",
                    (new_category_id(), event_id, t["name"], t["description"], t["priceTZS"], t["quantity"], t["salesCloseDate"], index, now, now),
                )
        for cid, row in existing.items():
            if cid in seen_ids:
                continue
            if int(row["sold"]) == 0 and int(row["reserved"]) == 0:
                # Delete only when no order item references it. (The WHERE NOT
                # EXISTS guard works on both backends and never aborts the
                # surrounding PostgreSQL transaction like a FK error would.)
                cur = conn.execute(
                    "DELETE FROM ticket_categories WHERE id = ? AND NOT EXISTS (SELECT 1 FROM order_items WHERE category_id = ?)",
                    (cid, cid),
                )
                if cur.rowcount != 1:
                    conn.execute("UPDATE ticket_categories SET active = 0, updated_at = ? WHERE id = ?", (now, cid))
            else:
                conn.execute("UPDATE ticket_categories SET active = 0, updated_at = ? WHERE id = ?", (now, cid))

    def create_event(self, payload: Mapping[str, Any]) -> dict:
        data = self._clean_event_payload(payload)
        now = db.now_iso()
        with self._conn() as conn:
            with db.write_tx(conn):
                base = slugify(data["title"])
                event_id = base
                n = 2
                while conn.execute("SELECT 1 FROM events WHERE id = ?", (event_id,)).fetchone():
                    event_id = f"{base[:54]}-{n}"
                    n += 1
                conn.execute(
                    """INSERT INTO events (id, title, description, poster, poster_alt, date, start_time, end_time, venue, category, status, archive_as_past, payment_json, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (event_id, data["title"], data["description"], data["poster"], data["posterAlt"], data["date"], data["startTime"],
                     data["endTime"], data["venue"], data["category"], data["status"], data["archiveAsPast"], json.dumps(data["payment"]), now, now),
                )
                self._sync_categories(conn, event_id, data["tickets"], now)
        return self.get_event(event_id)

    def update_event(self, event_id: str, payload: Mapping[str, Any]) -> dict:
        data = self._clean_event_payload(payload)
        now = db.now_iso()
        with self._conn() as conn:
            with db.write_tx(conn):
                row = conn.execute("SELECT id FROM events WHERE id = ? FOR UPDATE", (event_id,)).fetchone()
                if not row:
                    raise ApiError(404, "Event not found.", "not_found")
                conn.execute(
                    """UPDATE events SET title = ?, description = ?, poster = ?, poster_alt = ?, date = ?, start_time = ?, end_time = ?,
                       venue = ?, category = ?, status = ?, archive_as_past = ?, payment_json = ?, updated_at = ? WHERE id = ?""",
                    (data["title"], data["description"], data["poster"], data["posterAlt"], data["date"], data["startTime"], data["endTime"],
                     data["venue"], data["category"], data["status"], data["archiveAsPast"], json.dumps(data["payment"]), now, event_id),
                )
                self._sync_categories(conn, event_id, data["tickets"], now)
        return self.get_event(event_id)

    def delete_event(self, event_id: str) -> dict:
        with self._conn() as conn:
            with db.write_tx(conn):
                row = conn.execute("SELECT id FROM events WHERE id = ? FOR UPDATE", (event_id,)).fetchone()
                if not row:
                    raise ApiError(404, "Event not found.", "not_found")
                has_orders = conn.execute("SELECT 1 FROM orders WHERE event_id = ? LIMIT 1", (event_id,)).fetchone()
                has_tickets = conn.execute("SELECT 1 FROM tickets WHERE event_id = ? LIMIT 1", (event_id,)).fetchone()
                if has_orders or has_tickets:
                    raise ApiError(
                        409,
                        "This event already has orders or tickets and cannot be deleted. Unpublish it or mark it as past instead.",
                        "event_in_use",
                    )
                conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
        return {"deleted": True, "id": event_id}

    def set_event_status(self, event_id: str, status: Any) -> dict:
        if status not in ("draft", "published"):
            raise ApiError(400, "Status must be 'draft' or 'published'.", "validation_error")
        with self._conn() as conn:
            with db.write_tx(conn):
                cur = conn.execute("UPDATE events SET status = ?, updated_at = ? WHERE id = ?", (status, db.now_iso(), event_id))
                if cur.rowcount == 0:
                    raise ApiError(404, "Event not found.", "not_found")
        return self.get_event(event_id)

    # ======================================================================
    # ADMIN INVENTORY (per-category price / available / sold / reserved)
    # ======================================================================
    def _clean_category_payload(self, payload: Mapping[str, Any], partial: bool = False) -> dict:
        payload = payload if isinstance(payload, Mapping) else {}
        out: dict[str, Any] = {}
        if not partial or "name" in payload:
            name = re.sub(r"\s+", " ", str(payload.get("name") or "").strip())
            if not name:
                raise ApiError(400, "Category name is required.", "validation_error")
            if len(name) > 60:
                raise ApiError(400, "Category name is too long (max 60 characters).", "validation_error")
            out["name"] = name
        if "description" in payload:
            desc = str(payload.get("description") or "").strip()
            if len(desc) > 200:
                raise ApiError(400, "Category description is too long (max 200 characters).", "validation_error")
            out["description"] = desc
        if not partial or "priceTZS" in payload:
            price = money_int(payload.get("priceTZS"))
            if price is None or price < 0 or price > MAX_PRICE_TZS:
                raise ApiError(400, "Enter a valid price in TZS (0 or more).", "validation_error")
            out["priceTZS"] = price
        if not partial or "quantity" in payload:
            qty = money_int(payload.get("quantity"))
            if qty is None or qty < 0 or qty > MAX_QTY:
                raise ApiError(400, "Enter a valid total available quantity (0 or more).", "validation_error")
            out["quantity"] = qty
        if "salesCloseDate" in payload:
            close = str(payload.get("salesCloseDate") or "").strip()
            if close and not db.valid_date(close):
                raise ApiError(400, "Sales closing date is invalid.", "validation_error")
            out["salesCloseDate"] = close
        if "active" in payload:
            out["active"] = 1 if payload.get("active") else 0
        return out

    def _admin_category(self, conn, cid: str) -> dict | None:
        row = conn.execute("SELECT * FROM ticket_categories WHERE id = ?", (cid,)).fetchone()
        if not row:
            return None
        today = db.today_eat()
        test_row = conn.execute("SELECT COUNT(*) AS n FROM tickets WHERE category_id = ? AND COALESCE(is_test,0) = 1", (cid,)).fetchone()
        data = self._category_json(row, True, today, int(test_row["n"]) if test_row else 0)
        ev = conn.execute("SELECT title FROM events WHERE id = ?", (row["event_id"],)).fetchone()
        data["eventId"] = row["event_id"]
        data["eventTitle"] = ev["title"] if ev else ""
        return data

    def list_categories(self, event_id: str = "") -> list[dict]:
        with self._conn() as conn:
            sql = """SELECT c.*, e.title AS event_title FROM ticket_categories c JOIN events e ON e.id = c.event_id"""
            params: tuple = ()
            if event_id:
                sql += " WHERE c.event_id = ?"
                params = (event_id,)
            sql += " ORDER BY e.date DESC, e.created_at DESC, c.sort_order ASC, c.created_at ASC"
            rows = conn.execute(sql, params).fetchall()
            test_counts = {
                r["category_id"]: int(r["n"])
                for r in conn.execute(
                    "SELECT category_id, COUNT(*) AS n FROM tickets WHERE COALESCE(is_test,0) = 1 GROUP BY category_id"
                ).fetchall()
            }
        today = db.today_eat()
        out = []
        for r in rows:
            data = self._category_json(r, True, today, test_counts.get(r["id"], 0))
            data["eventId"] = r["event_id"]
            data["eventTitle"] = r["event_title"]
            out.append(data)
        return out

    def add_category(self, event_id: str, payload: Mapping[str, Any]) -> dict:
        data = self._clean_category_payload(payload, partial=False)
        now = db.now_iso()
        with self._conn() as conn:
            with db.write_tx(conn):
                # Lock the event row: serialises concurrent category additions
                # for the same event (duplicate names / sort_order) and event
                # deletion on PostgreSQL.
                if not conn.execute("SELECT 1 FROM events WHERE id = ? FOR UPDATE", (event_id,)).fetchone():
                    raise ApiError(404, "Event not found.", "not_found")
                dup = conn.execute(
                    "SELECT 1 FROM ticket_categories WHERE event_id = ? AND active = 1 AND lower(name) = lower(?)",
                    (event_id, data["name"]),
                ).fetchone()
                if dup:
                    raise ApiError(409, f"A category named “{data['name']}” already exists for this event.", "duplicate_name")
                row = conn.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 AS n FROM ticket_categories WHERE event_id = ?", (event_id,)).fetchone()
                cid = new_category_id()
                conn.execute(
                    """INSERT INTO ticket_categories (id, event_id, name, description, price_tzs, total_qty, sold, reserved, sales_close_date, sort_order, active, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?, ?, 1, ?, ?)""",
                    (cid, event_id, data["name"], data.get("description", ""), data["priceTZS"], data["quantity"], data.get("salesCloseDate", ""), row["n"], now, now),
                )
                return self._admin_category(conn, cid)

    def update_category(self, cid: str, payload: Mapping[str, Any]) -> dict:
        data = self._clean_category_payload(payload, partial=True)
        now = db.now_iso()
        with self._conn() as conn:
            with db.write_tx(conn):
                row = conn.execute("SELECT * FROM ticket_categories WHERE id = ? FOR UPDATE", (cid,)).fetchone()
                if not row:
                    raise ApiError(404, "Ticket category not found.", "not_found")
                if "name" in data and data["name"].lower() != row["name"].lower():
                    dup = conn.execute(
                        "SELECT 1 FROM ticket_categories WHERE event_id = ? AND id <> ? AND active = 1 AND lower(name) = lower(?)",
                        (row["event_id"], cid, data["name"]),
                    ).fetchone()
                    if dup:
                        raise ApiError(409, f"A category named “{data['name']}” already exists for this event.", "duplicate_name")
                if "quantity" in data:
                    floor = int(row["sold"]) + int(row["reserved"])
                    if data["quantity"] < floor:
                        raise ApiError(
                            409,
                            f"Total available cannot be lower than sold + reserved ({floor}).",
                            "inventory_conflict",
                        )
                fields = {
                    "name": data.get("name", row["name"]),
                    "description": data.get("description", row["description"]),
                    "price_tzs": data.get("priceTZS", int(row["price_tzs"])),
                    "total_qty": data.get("quantity", int(row["total_qty"])),
                    "sales_close_date": data.get("salesCloseDate", row["sales_close_date"]),
                    "active": data.get("active", int(row["active"])),
                }
                conn.execute(
                    """UPDATE ticket_categories SET name = ?, description = ?, price_tzs = ?, total_qty = ?, sales_close_date = ?, active = ?, updated_at = ? WHERE id = ?""",
                    (fields["name"], fields["description"], fields["price_tzs"], fields["total_qty"], fields["sales_close_date"], fields["active"], now, cid),
                )
                return self._admin_category(conn, cid)

    def delete_category(self, cid: str) -> dict:
        with self._conn() as conn:
            with db.write_tx(conn):
                row = conn.execute("SELECT * FROM ticket_categories WHERE id = ? FOR UPDATE", (cid,)).fetchone()
                if not row:
                    raise ApiError(404, "Ticket category not found.", "not_found")
                if int(row["sold"]) > 0 or int(row["reserved"]) > 0:
                    raise ApiError(
                        409,
                        "This category already has sold or reserved tickets and cannot be removed. Hide it instead so existing orders and tickets stay valid.",
                        "category_in_use",
                    )
                used = conn.execute("SELECT 1 FROM order_items WHERE category_id = ? LIMIT 1", (cid,)).fetchone()
                if used:
                    raise ApiError(
                        409,
                        "This category is referenced by existing orders and cannot be removed. Hide it instead.",
                        "category_in_use",
                    )
                conn.execute("DELETE FROM ticket_categories WHERE id = ?", (cid,))
        return {"deleted": True, "id": cid}

    # ======================================================================
    # SERIALISERS
    # ======================================================================
    @staticmethod
    def _row_is_test(row) -> bool:
        """True for demonstration rows (pre-migration rows read as genuine)."""
        try:
            return bool(row["is_test"])
        except (KeyError, IndexError, TypeError):
            return False

    def _base(self, base_url: str = "") -> str:
        base = (base_url or self.cfg.public_base_url or "").rstrip("/")
        return base

    def _ticket_json(self, row: Mapping[str, Any], base_url: str = "") -> dict:
        base = self._base(base_url)
        verify_url = f"{base}/verify.html?t={urllib.parse.quote(row['token'], safe='')}" if base else f"verify.html?t={urllib.parse.quote(row['token'], safe='')}"
        return {
            "id": row["id"],
            "token": row["token"],
            "orderRef": row["order_ref"],
            "eventId": row["event_id"],
            "categoryId": row["category_id"],
            "categoryName": row["category_name"],
            "customerName": row["customer_name"],
            "eventTitle": row["event_title"],
            "eventDate": row["event_date"],
            "eventStartTime": row["event_start_time"],
            "eventVenue": row["event_venue"],
            "priceTZS": int(row["price_tzs"]),
            "complimentary": bool(row["complimentary"]),
            "isTest": self._row_is_test(row),
            "status": row["status"],
            "issuedAt": row["issued_at"],
            "usedAt": row["used_at"],
            "usedBy": row["used_by"],
            "cancelledAt": row["cancelled_at"],
            "cancelReason": row["cancel_reason"],
            "verifyUrl": verify_url,
        }

    def _items_for_orders(self, conn, refs: list[str]) -> dict[str, list[dict]]:
        if not refs:
            return {}
        marks = ",".join("?" for _ in refs)
        rows = conn.execute(f"SELECT * FROM order_items WHERE order_id IN ({marks}) ORDER BY id ASC", tuple(refs)).fetchall()
        out: dict[str, list[dict]] = {}
        for r in rows:
            out.setdefault(r["order_id"], []).append({
                "categoryId": r["category_id"],
                "categoryName": r["category_name"],
                "unitPriceTZS": int(r["unit_price_tzs"]),
                "qty": int(r["qty"]),
                "lineTotalTZS": int(r["line_total_tzs"]),
            })
        return out

    def _payment_for_order(self, conn, order_ref: str) -> dict | None:
        row = conn.execute("SELECT * FROM payments WHERE order_ref = ?", (order_ref,)).fetchone()
        if not row:
            return None
        is_test = self._row_is_test(row)
        return {
            "provider": "Simulated" if is_test else "Snippe",
            "providerId": "simulated" if is_test else "snippe",
            "providerLabel": "Simulated Payment" if is_test else "Snippe",
            "method": "simulated" if is_test else "mobile_money",
            "methodLabel": "Simulated payment — Snippe not yet connected" if is_test else "Mobile money (USSD prompt)",
            "isTest": is_test,
            "reference": row["reference"],
            "status": row["status"],
            "amountTZS": int(row["amount_tzs"]),
            "currency": row["currency"],
            "phone": row["phone"],
            "networkHint": row["network_hint"],
            "livemode": None if row["livemode"] is None else bool(row["livemode"]),
            "expiresAt": row["expires_at"],
            "completedAt": row["completed_at"],
            "failureCode": row["failure_code"],
            "failureReason": row["failure_reason"],
        }

    def _order_json(self, conn, row: Mapping[str, Any], items: list[dict], tickets: list[dict], base_url: str = "", admin: bool = False) -> dict:
        ev = conn.execute("SELECT title, date, start_time, venue FROM events WHERE id = ?", (row["event_id"],)).fetchone()
        token = row["access_token"]
        base = self._base(base_url)
        confirmation_path = f"confirmation.html?ref={urllib.parse.quote(row['ref'])}&t={urllib.parse.quote(token)}"
        data = {
            "ref": row["ref"],
            "eventId": row["event_id"],
            "eventTitle": ev["title"] if ev else "",
            "eventDate": ev["date"] if ev else "",
            "eventStartTime": ev["start_time"] if ev else "",
            "eventVenue": ev["venue"] if ev else "",
            "kind": row["kind"],
            "complimentary": row["kind"] == "complimentary",
            "isTest": self._row_is_test(row),
            "source": row["source"],
            "status": row["status"],
            "customerName": row["customer_name"],
            "customerPhone": row["customer_phone"],
            "customerEmail": row["customer_email"],
            "totalTZS": int(row["total_tzs"]),
            "valueTZS": int(row["value_tzs"]),
            "currency": row["currency"],
            "paymentReference": row["payment_reference"],
            "paymentPhone": row["payment_phone"],
            "networkHint": row["network_hint"],
            "holdExpiresAt": row["hold_expires_at"],
            "stockHeld": bool(row["stock_held"]),
            "failureCode": row["failure_code"],
            "failureReason": row["failure_reason"],
            "stockException": row["stock_exception"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
            "completedAt": row["completed_at"],
            "cancelledAt": row["cancelled_at"],
            "items": items,
            "tickets": tickets,
            "payment": self._payment_for_order(conn, row["ref"]),
            "confirmationUrl": (base + "/" + confirmation_path) if base else confirmation_path,
            "confirmationPath": confirmation_path,
        }
        if admin:
            data["accessToken"] = token
            notifs = conn.execute("SELECT channel, recipient, status, detail, created_at FROM notifications WHERE order_ref = ? ORDER BY id ASC", (row["ref"],)).fetchall()
            data["notifications"] = [dict(n) for n in notifs]
        return data

    # ======================================================================
    # ADMIN ORDERS / OVERVIEW
    # ======================================================================
    def list_admin_orders(self, query: str = "", status: str = "", kind: str = "", base_url: str = "") -> list[dict]:
        q = str(query or "").strip().lower()
        status = str(status or "").strip().lower()
        kind = str(kind or "").strip().lower()
        valid_status = {"pending", "processing", "completed", "failed", "cancelled", "expired", "reversed"}
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT o.*, e.title AS event_title FROM orders o JOIN events e ON e.id = o.event_id ORDER BY o.created_at DESC"""
            ).fetchall()
            refs = [r["ref"] for r in rows]
            items = self._items_for_orders(conn, refs)
            out = []
            for r in rows:
                if status and status != "all" and r["status"] != status:
                    continue
                if kind and kind != "all" and r["kind"] != kind:
                    continue
                if q:
                    hay = " ".join([
                        s(r["ref"]), s(r["customer_name"]), s(r["customer_phone"]), s(r["customer_email"]),
                        s(r["payment_reference"]), s(r["event_title"]), s(r["status"]),
                        " ".join(i["categoryName"] for i in items.get(r["ref"], [])),
                    ]).lower()
                    if q not in hay:
                        continue
                trows = conn.execute("SELECT * FROM tickets WHERE order_ref = ? ORDER BY seq ASC", (r["ref"],)).fetchall()
                tickets = [self._ticket_json(t, base_url) for t in trows]
                out.append(self._order_json(conn, r, items.get(r["ref"], []), tickets, base_url, admin=True))
            return out

    def get_admin_order(self, ref: str, base_url: str = "") -> dict:
        with self._conn() as conn:
            row = conn.execute("SELECT o.*, e.title AS event_title FROM orders o JOIN events e ON e.id = o.event_id WHERE o.ref = ?", (ref,)).fetchone()
            if not row:
                raise ApiError(404, "Order not found.", "not_found")
            items = self._items_for_orders(conn, [ref]).get(ref, [])
            trows = conn.execute("SELECT * FROM tickets WHERE order_ref = ? ORDER BY seq ASC", (ref,)).fetchall()
            return self._order_json(conn, row, items, [self._ticket_json(t, base_url) for t in trows], base_url, admin=True)

    def admin_stats(self) -> dict:
        with self._conn() as conn:
            inv = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(sold),0) AS sold, COALESCE(SUM(reserved),0) AS reserved, COALESCE(SUM(total_qty),0) AS total FROM ticket_categories").fetchone()
            paid = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(total_tzs),0) AS revenue FROM orders WHERE status = 'completed' AND kind = 'paid' AND COALESCE(is_test,0) = 0").fetchone()
            pending = conn.execute("SELECT COUNT(*) AS n FROM orders WHERE status IN ('pending','processing') AND COALESCE(is_test,0) = 0").fetchone()
            comp = conn.execute("SELECT COUNT(*) AS n FROM orders WHERE kind = 'complimentary' AND status = 'completed' AND COALESCE(is_test,0) = 0").fetchone()
            tickets = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(CASE WHEN complimentary = 1 THEN 1 ELSE 0 END),0) AS comp, COALESCE(SUM(CASE WHEN status = 'used' THEN 1 ELSE 0 END),0) AS used FROM tickets WHERE COALESCE(is_test,0) = 0").fetchone()
            events = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(CASE WHEN status = 'published' THEN 1 ELSE 0 END),0) AS pub FROM events").fetchone()
            orders = conn.execute("SELECT COUNT(*) AS n FROM orders WHERE COALESCE(is_test,0) = 0").fetchone()
            test_orders = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(total_tzs),0) AS revenue FROM orders WHERE COALESCE(is_test,0) = 1 AND status = 'completed'").fetchone()
            test_tickets = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(CASE WHEN status = 'used' THEN 1 ELSE 0 END),0) AS used FROM tickets WHERE COALESCE(is_test,0) = 1").fetchone()
        return {
            "eventsTotal": events["n"],
            "eventsPublished": events["pub"],
            "categoriesTotal": inv["n"],
            "inventoryTotal": int(inv["total"]),
            "ticketsSold": int(inv["sold"]),
            "ticketsReserved": int(inv["reserved"]),
            "ticketsRemaining": max(0, int(inv["total"]) - int(inv["sold"]) - int(inv["reserved"])),
            "verifiedRevenueTZS": int(paid["revenue"]),
            "paidOrders": int(paid["n"]),
            "pendingOrders": int(pending["n"]),
            "complimentaryOrders": int(comp["n"]),
            "ticketsIssued": int(tickets["n"]),
            "complimentaryTickets": int(tickets["comp"]),
            "ticketsCheckedIn": int(tickets["used"]),
            "ordersTotal": int(orders["n"]),
            "testOrders": int(test_orders["n"]),
            "testRevenueTZS": int(test_orders["revenue"]),
            "testTicketsIssued": int(test_tickets["n"]),
            "testTicketsCheckedIn": int(test_tickets["used"]),
        }

    def event_stats(self) -> list[dict]:
        """Per-published-event sales figures for the admin overview.

        Genuine figures use the maintained ticket_categories counters
        (sold/reserved) and genuine orders only (is_test=0, kind='paid'):
        revenue and successful-payment counts count completed orders once
        (webhook/state-machine idempotency means a duplicate delivery can
        never double-count). Test tickets are reported separately and are
        excluded from every genuine figure.
        """
        with self._conn() as conn:
            events = conn.execute(
                "SELECT id, title, date FROM events WHERE status = 'published' "
                "ORDER BY (date = '') ASC, date ASC, start_time ASC, created_at ASC"
            ).fetchall()
            cats = {
                r["event_id"]: r
                for r in conn.execute(
                    "SELECT event_id, COALESCE(SUM(total_qty),0) AS capacity, "
                    "COALESCE(SUM(sold),0) AS sold, COALESCE(SUM(reserved),0) AS reserved "
                    "FROM ticket_categories GROUP BY event_id"
                ).fetchall()
            }
            orders = {
                r["event_id"]: r
                for r in conn.execute(
                    "SELECT event_id, "
                    "COALESCE(SUM(CASE WHEN status = 'completed' AND kind = 'paid' THEN 1 ELSE 0 END),0) AS successful_payments, "
                    "COALESCE(SUM(CASE WHEN status = 'completed' AND kind = 'paid' THEN total_tzs ELSE 0 END),0) AS revenue_tzs, "
                    "COALESCE(SUM(CASE WHEN status IN ('pending','processing') THEN 1 ELSE 0 END),0) AS pending_payments, "
                    "COALESCE(SUM(CASE WHEN status IN ('failed','cancelled','expired') THEN 1 ELSE 0 END),0) AS failed_payments "
                    "FROM orders WHERE COALESCE(is_test,0) = 0 GROUP BY event_id"
                ).fetchall()
            }
            tests = {
                r["event_id"]: int(r["n"])
                for r in conn.execute(
                    "SELECT event_id, COUNT(*) AS n FROM tickets WHERE COALESCE(is_test,0) = 1 GROUP BY event_id"
                ).fetchall()
            }
            sims = {
                r["event_id"]: r
                for r in conn.execute(
                    "SELECT event_id, COUNT(*) AS n, COALESCE(SUM(total_tzs),0) AS revenue_tzs "
                    "FROM orders WHERE COALESCE(is_test,0) = 1 AND status = 'completed' GROUP BY event_id"
                ).fetchall()
            }
        out = []
        for ev in events:
            c = cats.get(ev["id"])
            o = orders.get(ev["id"])
            capacity = int(c["capacity"]) if c else 0
            sold = int(c["sold"]) if c else 0
            reserved = int(c["reserved"]) if c else 0
            out.append({
                "eventId": ev["id"],
                "title": ev["title"],
                "date": ev["date"],
                "capacity": capacity,
                "sold": sold,
                "reserved": reserved,
                "remaining": max(0, capacity - sold - reserved),
                "successfulPayments": int(o["successful_payments"]) if o else 0,
                "revenueTZS": int(o["revenue_tzs"]) if o else 0,
                "pendingPayments": int(o["pending_payments"]) if o else 0,
                "failedPayments": int(o["failed_payments"]) if o else 0,
                "testTicketsIssued": tests.get(ev["id"], 0),
                "simulatedPayments": int(sims[ev["id"]]["n"]) if ev["id"] in sims else 0,
                "simulatedRevenueTZS": int(sims[ev["id"]]["revenue_tzs"]) if ev["id"] in sims else 0,
                "salesPerformancePct": round(sold / capacity * 100, 1) if capacity > 0 else 0.0,
            })
        return out

    def admin_overview(self) -> dict:
        stats = self.admin_stats()
        events = self.event_stats()
        totals = {
            "capacity": sum(e["capacity"] for e in events),
            "sold": sum(e["sold"] for e in events),
            "reserved": sum(e["reserved"] for e in events),
            "remaining": sum(e["remaining"] for e in events),
            "successfulPayments": sum(e["successfulPayments"] for e in events),
            "revenueTZS": sum(e["revenueTZS"] for e in events),
            "pendingPayments": sum(e["pendingPayments"] for e in events),
            "failedPayments": sum(e["failedPayments"] for e in events),
            "testTicketsIssued": sum(e["testTicketsIssued"] for e in events),
            "simulatedPayments": sum(e["simulatedPayments"] for e in events),
            "simulatedRevenueTZS": sum(e["simulatedRevenueTZS"] for e in events),
        }
        return {
            "stats": stats,
            "events": events,
            "eventTotals": totals,
            "paymentsEnabled": self.cfg.payments_enabled,
            "snippeMode": self.cfg.snippe_mode,
            "webhookConfigured": self.cfg.webhook_enabled,
            "webhookUrl": self.cfg.webhook_url,
            "publicBaseUrl": self.cfg.public_base_url,
            "holdSeconds": self.cfg.hold_seconds,
        }

    # ======================================================================
    # CUSTOMER CHECKOUT — validation, atomic stock reservation, Snippe create
    # ======================================================================
    def public_config(self) -> dict:
        return {
            "paymentsEnabled": self.cfg.payments_enabled,
            "snippeMode": self.cfg.snippe_mode,
            "networks": [{"id": n["id"], "name": n["name"], "hint": n["hint"]} for n in NETWORKS],
            "minOnlineAmountTZS": MIN_ONLINE_AMOUNT_TZS,
            "maxTicketsPerOrder": MAX_TICKETS_PER_ORDER,
            "holdSeconds": self.cfg.hold_seconds,
            "paymentTtlSeconds": self.cfg.payment_ttl_seconds,
        }

    def _clean_customer(self, payload: Mapping[str, Any], require_email: bool) -> dict:
        raw = payload.get("customer") if isinstance(payload.get("customer"), Mapping) else payload
        full_name = re.sub(r"\s+", " ", str(raw.get("fullName", raw.get("name", "")) or "").strip())
        if not split_full_name(full_name):
            raise ApiError(400, "Please enter your full name (first and last name).", "validation_error", {"field": "fullName"})
        phone = normalize_phone(raw.get("phone"))
        if not phone:
            raise ApiError(400, "Enter a valid Tanzanian mobile number, e.g. 0712 345 678 or +255 712 345 678.", "validation_error", {"field": "phone"})
        email_raw = str(raw.get("email") or "").strip()
        email = valid_email(email_raw) if email_raw else None
        if email_raw and not email:
            raise ApiError(400, "Enter a valid email address.", "validation_error", {"field": "email"})
        if require_email and not email:
            raise ApiError(400, "Email is required for online payments.", "validation_error", {"field": "email"})
        return {"fullName": full_name, "phone": phone, "email": email or ""}

    def _clean_items(self, raw_items: Any) -> list[dict]:
        if not isinstance(raw_items, list) or not raw_items:
            raise ApiError(400, "Select at least one ticket.", "validation_error")
        merged: dict[str, int] = {}
        order: list[str] = []
        for item in raw_items:
            if not isinstance(item, Mapping):
                raise ApiError(400, "Invalid ticket selection.", "validation_error")
            cid = str(item.get("categoryId") or "").strip()
            qty = money_int(item.get("qty", item.get("quantity", 0)))
            if not cid:
                raise ApiError(400, "Invalid ticket selection.", "validation_error")
            if qty is None or qty < 0 or qty > MAX_TICKETS_PER_ORDER:
                raise ApiError(400, "Invalid ticket quantity.", "validation_error")
            if qty == 0:
                continue
            if cid in merged:
                raise ApiError(400, "Each ticket category can only appear once.", "validation_error")
            merged[cid] = qty
            order.append(cid)
        if not order:
            raise ApiError(400, "Select at least one ticket.", "validation_error")
        if sum(merged.values()) > MAX_TICKETS_PER_ORDER:
            raise ApiError(400, f"An order can contain at most {MAX_TICKETS_PER_ORDER} tickets. Please place a separate order for more.", "validation_error")
        return [{"categoryId": cid, "qty": merged[cid]} for cid in order]

    def _clean_network(self, raw: Any, phone255: str) -> str:
        hint = str(raw or "").strip().lower()
        if hint and hint not in NETWORK_IDS:
            raise ApiError(400, "Unknown mobile-money network.", "validation_error")
        if hint in ("", "other"):
            suggested = suggest_network(phone255)
            return "" if suggested == "other" else suggested
        return hint

    def _webhook_url(self, base_url: str) -> str:
        if self.cfg.webhook_url:
            return self.cfg.webhook_url
        base = self._base(base_url)
        return base + "/webhooks/snippe" if base else ""

    def _snippe_request_body(self, order_ref: str, event_id: str, amount: int, phone: str, customer: Mapping[str, str], base_url: str) -> dict:
        first, last = split_full_name(customer.get("fullName", "")) or ("Customer", "Rio")
        body = {
            "payment_type": "mobile",
            "details": {"amount": int(amount), "currency": "TZS"},
            "phone_number": phone,
            "customer": {"firstname": first, "lastname": last, "email": customer.get("email") or ""},
            "webhook_url": self._webhook_url(base_url),
            "metadata": {"order_id": order_ref, "event_id": event_id},
        }
        return body

    def _unique_order_ref(self, conn) -> str:
        for _ in range(20):
            ref = new_order_ref()
            if not conn.execute("SELECT 1 FROM orders WHERE ref = ?", (ref,)).fetchone():
                return ref
        raise ApiError(500, "Could not allocate an order reference.", "server_error")

    def _load_order_public(self, conn, ref: str, base_url: str = "") -> dict:
        row = conn.execute("SELECT * FROM orders WHERE ref = ?", (ref,)).fetchone()
        if not row:
            raise ApiError(404, "Order not found.", "not_found")
        items = self._items_for_orders(conn, [ref]).get(ref, [])
        trows = conn.execute("SELECT * FROM tickets WHERE order_ref = ? ORDER BY seq ASC", (ref,)).fetchall()
        return self._order_json(conn, row, items, [self._ticket_json(t, base_url) for t in trows], base_url, admin=False)

    def checkout(self, payload: Mapping[str, Any], checkout_key: str = "", base_url: str = "") -> tuple[dict, bool]:
        """Create an online order and start the Snippe mobile-money payment.

        Returns ``(order_dict, replayed)``. ``order_dict`` is the customer view.
        """
        if not isinstance(payload, Mapping):
            raise ApiError(400, "Invalid request body.", "validation_error")
        key = str(checkout_key or payload.get("checkoutKey") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", key):
            raise ApiError(400, "Missing or invalid checkout key. Please reload the page and try again.", "validation_error")
        if not self.cfg.payments_enabled:
            raise ApiError(503, "Online mobile-money payments are not configured yet. Please contact Rio de Janeiro on WhatsApp to book tickets.", "payments_unavailable")

        event_id = str(payload.get("eventId") or "").strip()
        event = self.get_public_event(event_id)
        items = self._clean_items(payload.get("items"))
        customer = self._clean_customer(payload, require_email=True)
        network = self._clean_network(payload.get("network"), customer["phone"])

        # -- replay of an existing checkout key -----------------------------
        with self._conn() as conn:
            existing = conn.execute("SELECT ref FROM orders WHERE checkout_key = ?", (key,)).fetchone()
        if existing:
            # A retry after an ambiguous network failure: return the same order,
            # refreshed against the provider, without reserving stock again.
            self._maybe_reconcile_public(existing["ref"])
            with self._conn() as conn:
                return self._load_order_public(conn, existing["ref"], base_url), True

        now_dt = db.now_dt()
        now = db.to_iso(now_dt)
        new_ref = ""
        replay_ref = ""
        try:
            with self._conn() as conn:
                with db.write_tx(conn):
                    again = conn.execute("SELECT ref FROM orders WHERE checkout_key = ?", (key,)).fetchone()
                    if again:
                        replay_ref = again["ref"]
                    else:
                        # FOR SHARE on the event blocks a concurrent event delete
                        # until this transaction commits (PostgreSQL).
                        ev = conn.execute("SELECT * FROM events WHERE id = ? FOR SHARE", (event_id,)).fetchone()
                        today = db.today_eat()
                        if not ev or ev["status"] != "published":
                            raise ApiError(404, "This event is not available for booking.", "event_unavailable")
                        if ev["archive_as_past"] or (ev["date"] and ev["date"] < today):
                            raise ApiError(409, "Ticket sales for this event have closed.", "event_unavailable")
                        # Lock every selected category row in a fixed (id) order
                        # before reading stock. Two customers racing for the last
                        # ticket are therefore serialised: the second waits for
                        # the first to commit and then sees the updated counters.
                        locked: dict[str, Any] = {}
                        for cid in sorted({item["categoryId"] for item in items}):
                            row = conn.execute(
                                "SELECT * FROM ticket_categories WHERE id = ? AND event_id = ? FOR UPDATE",
                                (cid, event_id),
                            ).fetchone()
                            if row:
                                locked[cid] = row
                        total = 0
                        lines: list[dict] = []
                        for item in items:
                            cat = locked.get(item["categoryId"])
                            if not cat or not cat["active"]:
                                raise ApiError(409, "A selected ticket category is no longer available. Please reload the page and choose again.", "category_unavailable")
                            if self._sales_closed(cat, today):
                                raise ApiError(409, f"Ticket sales for “{cat['name']}” have closed.", "sales_closed")
                            remaining = self._category_remaining(cat)
                            if item["qty"] > remaining:
                                if remaining <= 0:
                                    raise ApiError(409, f"“{cat['name']}” is sold out.", "insufficient_stock", {"categoryId": cat["id"], "remaining": 0})
                                raise ApiError(409, f"Only {remaining} ticket(s) of “{cat['name']}” are still available.", "insufficient_stock", {"categoryId": cat["id"], "remaining": remaining})
                            lines.append({"cat": cat, "qty": item["qty"], "unit": int(cat["price_tzs"])})
                            total += int(cat["price_tzs"]) * item["qty"]
                        if total < MIN_ONLINE_AMOUNT_TZS:
                            raise ApiError(400, f"Online mobile-money payment requires a total of at least TZS {MIN_ONLINE_AMOUNT_TZS:,}.", "validation_error")
                        for line in lines:
                            cur = conn.execute(
                                """UPDATE ticket_categories SET reserved = reserved + ?, updated_at = ?
                                   WHERE id = ? AND active = 1 AND (total_qty - sold - reserved) >= ?""",
                                (line["qty"], now, line["cat"]["id"], line["qty"]),
                            )
                            if cur.rowcount != 1:
                                raise ApiError(409, f"“{line['cat']['name']}” no longer has enough tickets. Please reload the page and try again.", "insufficient_stock")
                        new_ref = self._unique_order_ref(conn)
                        hold_expires = db.iso_after(self.cfg.hold_seconds, now_dt)
                        cur = conn.execute(
                            """INSERT INTO orders (ref, event_id, kind, source, status, customer_name, customer_phone, customer_email,
                               total_tzs, value_tzs, currency, access_token, checkout_key, payment_phone, network_hint, hold_expires_at,
                               stock_held, created_at, updated_at)
                               VALUES (?, ?, 'paid', 'online', 'pending', ?, ?, ?, ?, ?, 'TZS', ?, ?, ?, ?, ?, 1, ?, ?)
                               ON CONFLICT (checkout_key) DO NOTHING""",
                            (new_ref, event_id, customer["fullName"], customer["phone"], customer["email"], total, total,
                             new_token(24), key, customer["phone"], network, hold_expires, now, now),
                        )
                        if cur.rowcount != 1:
                            # Another request with the same checkout key committed
                            # first (possible under PostgreSQL READ COMMITTED).
                            # Roll back our reservation and return that order.
                            raise _ReplayRace(key)
                        for line in lines:
                            cat = line["cat"]
                            conn.execute(
                                """INSERT INTO order_items (order_id, category_id, category_name, unit_price_tzs, qty, line_total_tzs)
                                   VALUES (?, ?, ?, ?, ?, ?)""",
                                (new_ref, cat["id"], cat["name"], line["unit"], line["qty"], line["unit"] * line["qty"]),
                            )
        except _ReplayRace as race:
            with self._conn() as conn:
                again = conn.execute("SELECT ref FROM orders WHERE checkout_key = ?", (race.checkout_key,)).fetchone()
            replay_ref = again["ref"] if again else ""
        if replay_ref:
            with self._conn() as conn:
                return self._load_order_public(conn, replay_ref, base_url), True

        # -- start the payment at Snippe (outside the DB transaction) --------
        self._start_snippe_payment(new_ref, even_if_provider_disabled=False, base_url=base_url)
        with self._conn() as conn:
            return self._load_order_public(conn, new_ref, base_url), False

    def test_checkout(self, payload: Mapping[str, Any], checkout_key: str = "", base_url: str = "") -> tuple[dict, bool]:
        """Simulated checkout, available only while real payments are off.

        Creates one persistent simulated order (``is_test=1`` — the internal
        financial distinction from Snippe-verified sales) with a simulated
        completed payment and individually generated tickets in a single
        transaction. Simulated sales DO increment the sold counters (so
        availability/revenue presentation updates immediately) but are
        excluded from verified-revenue reporting everywhere via ``is_test``.
        No Snippe call is made and no money is charged. Idempotent replay on
        the checkout key never duplicates tickets or counts. Ticket tokens
        use the genuine format; the ``is_test`` flag (not the token) is what
        keeps staff verification and reporting honest. When Snippe is later
        configured this endpoint refuses and the real checkout takes over.
        Returns ``(order_dict, replayed)`` (customer view).
        """
        if not isinstance(payload, Mapping):
            raise ApiError(400, "Invalid request body.", "validation_error")
        key = str(checkout_key or payload.get("checkoutKey") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", key):
            raise ApiError(400, "Missing or invalid checkout key. Please reload the page and try again.", "validation_error")
        if self.cfg.payments_enabled:
            raise ApiError(409, "Simulated booking is disabled while real payments are configured.", "test_mode_disabled")

        event_id = str(payload.get("eventId") or "").strip()
        event = self.get_public_event(event_id)
        items = self._clean_items(payload.get("items"))
        customer = self._clean_customer(payload, require_email=True)
        network = self._clean_network(payload.get("network"), customer["phone"])

        with self._conn() as conn:
            existing = conn.execute("SELECT ref FROM orders WHERE checkout_key = ?", (key,)).fetchone()
        if existing:
            with self._conn() as conn:
                return self._load_order_public(conn, existing["ref"], base_url), True

        now_dt = db.now_dt()
        now = db.to_iso(now_dt)
        new_ref = ""
        replay_ref = ""
        try:
            with self._conn() as conn:
                with db.write_tx(conn):
                    again = conn.execute("SELECT ref FROM orders WHERE checkout_key = ?", (key,)).fetchone()
                    if again:
                        replay_ref = again["ref"]
                    else:
                        ev = conn.execute("SELECT * FROM events WHERE id = ? FOR SHARE", (event_id,)).fetchone()
                        today = db.today_eat()
                        if not ev or ev["status"] != "published":
                            raise ApiError(404, "This event is not available for booking.", "event_unavailable")
                        if ev["archive_as_past"] or (ev["date"] and ev["date"] < today):
                            raise ApiError(409, "Ticket sales for this event have closed.", "event_unavailable")
                        locked: dict[str, Any] = {}
                        for cid in sorted({item["categoryId"] for item in items}):
                            row = conn.execute(
                                "SELECT * FROM ticket_categories WHERE id = ? AND event_id = ? FOR UPDATE",
                                (cid, event_id),
                            ).fetchone()
                            if row:
                                locked[cid] = row
                        total = 0
                        lines: list[dict] = []
                        for item in items:
                            cat = locked.get(item["categoryId"])
                            if not cat or not cat["active"]:
                                raise ApiError(409, "A selected ticket category is no longer available. Please reload the page and choose again.", "category_unavailable")
                            if self._sales_closed(cat, today):
                                raise ApiError(409, f"Ticket sales for “{cat['name']}” have closed.", "sales_closed")
                            remaining = self._category_remaining(cat)
                            if item["qty"] > remaining:
                                if remaining <= 0:
                                    raise ApiError(409, f"“{cat['name']}” is sold out.", "insufficient_stock", {"categoryId": cat["id"], "remaining": 0})
                                raise ApiError(409, f"Only {remaining} ticket(s) of “{cat['name']}” are still available.", "insufficient_stock", {"categoryId": cat["id"], "remaining": remaining})
                            lines.append({"cat": cat, "qty": item["qty"], "unit": int(cat["price_tzs"])})
                            total += int(cat["price_tzs"]) * item["qty"]
                        if total < MIN_ONLINE_AMOUNT_TZS:
                            raise ApiError(400, f"A total of at least TZS {MIN_ONLINE_AMOUNT_TZS:,} is required.", "validation_error")
                        new_ref = self._unique_order_ref(conn)
                        test_ref = "SIM-" + new_ref
                        cur = conn.execute(
                            """INSERT INTO orders (ref, event_id, kind, source, status, customer_name, customer_phone, customer_email,
                               total_tzs, value_tzs, currency, access_token, checkout_key, payment_reference, payment_phone, network_hint,
                               hold_expires_at, stock_held, is_test, created_at, updated_at, completed_at)
                               VALUES (?, ?, 'paid', 'online', 'completed', ?, ?, ?, ?, ?, 'TZS', ?, ?, ?, ?, ?, NULL, 0, 1, ?, ?, ?)
                               ON CONFLICT (checkout_key) DO NOTHING""",
                            (new_ref, event_id, customer["fullName"], customer["phone"], customer["email"], total, total,
                             new_token(24), key, test_ref, customer["phone"], network, now, now, now),
                        )
                        if cur.rowcount != 1:
                            raise _ReplayRace(key)
                        for line in lines:
                            cat = line["cat"]
                            conn.execute(
                                """INSERT INTO order_items (order_id, category_id, category_name, unit_price_tzs, qty, line_total_tzs)
                                   VALUES (?, ?, ?, ?, ?, ?)""",
                                (new_ref, cat["id"], cat["name"], line["unit"], line["qty"], line["unit"] * line["qty"]),
                            )
                        # Simulated sales count toward availability exactly like
                        # genuine ones (same conditional, lock-guarded update);
                        # the is_test flag keeps them out of verified revenue.
                        for line in lines:
                            cat = line["cat"]
                            cur = conn.execute(
                                """UPDATE ticket_categories SET sold = sold + ?, updated_at = ?
                                   WHERE id = ? AND active = 1 AND (total_qty - sold - reserved) >= ?""",
                                (line["qty"], now, cat["id"], line["qty"]),
                            )
                            if cur.rowcount != 1:
                                raise ApiError(409, f"“{cat['name']}” no longer has enough tickets. Please reload the page and try again.", "insufficient_stock")
                        conn.execute(
                            """INSERT INTO payments (reference, order_ref, provider, method, amount_tzs, currency, status, phone, network_hint,
                               livemode, is_test, channel_provider, idempotency_key, request_hash, expires_at, last_checked_at, created_at, updated_at, completed_at, raw_json)
                               VALUES (?, ?, 'simulated', 'simulated', ?, 'TZS', 'completed', ?, ?, 0, 1, NULL, ?, '', NULL, NULL, ?, ?, ?, ?)""",
                            (test_ref, new_ref, total, customer["phone"], network,
                             ("sim-" + new_ref)[:30], now, now, now, '{"simulated": true, "charged": false, "provider_connected": false}'),
                        )
                        seq = 0
                        for line in lines:
                            cat = line["cat"]
                            for _ in range(line["qty"]):
                                seq += 1
                                conn.execute(
                                    """INSERT INTO tickets (id, token, order_ref, event_id, category_id, category_name, seq, customer_name, event_title,
                                       event_date, event_start_time, event_venue, price_tzs, complimentary, is_test, status, issued_at)
                                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 1, 'valid', ?)""",
                                    (f"{new_ref}-{seq:02d}", new_token(24), new_ref, event_id, cat["id"], cat["name"], seq,
                                     customer["fullName"], ev["title"], ev["date"], ev["start_time"], ev["venue"], line["unit"], now),
                                )
        except _ReplayRace as race:
            with self._conn() as conn:
                again = conn.execute("SELECT ref FROM orders WHERE checkout_key = ?", (race.checkout_key,)).fetchone()
            replay_ref = again["ref"] if again else ""
        if replay_ref:
            with self._conn() as conn:
                return self._load_order_public(conn, replay_ref, base_url), True
        with self._conn() as conn:
            return self._load_order_public(conn, new_ref, base_url), False

    def _fail_order_before_payment(self, ref: str, code: str, reason: str) -> None:
        with self._conn() as conn:
            with db.write_tx(conn):
                order = conn.execute("SELECT * FROM orders WHERE ref = ? FOR UPDATE", (ref,)).fetchone()
                if not order or order["status"] not in ("pending", "processing"):
                    return
                self._release_hold(conn, order, db.now_iso())
                conn.execute(
                    "UPDATE orders SET status = 'failed', failure_code = ?, failure_reason = ?, updated_at = ? WHERE ref = ?",
                    (code[:80], reason[:300], db.now_iso(), ref),
                )

    def _start_snippe_payment(self, ref: str, even_if_provider_disabled: bool, base_url: str = "") -> None:
        with self._conn() as conn:
            order = conn.execute("SELECT * FROM orders WHERE ref = ?", (ref,)).fetchone()
            if not order:
                return
            if order["payment_reference"]:
                return
            items = self._items_for_orders(conn, [ref]).get(ref, [])
            event = conn.execute("SELECT id FROM events WHERE id = ?", (order["event_id"],)).fetchone()
            customer = {"fullName": order["customer_name"], "email": order["customer_email"]}
        # Re-read customer full name; split into first/last happens in _snippe_request_body.
        body = self._snippe_request_body(ref, order["event_id"], int(order["value_tzs"]), order["payment_phone"], customer, base_url)
        if not body["webhook_url"]:
            self._fail_order_before_payment(ref, "webhook_url_missing", "Payment could not be started because the server's public URL is not configured.")
            return
        if len(items) == 0:  # pragma: no cover - defensive
            self._fail_order_before_payment(ref, "empty_order", "The order has no items.")
            return
        idem = "rio-" + ref  # deterministic, <= 30 chars: retries can never double-charge
        request_hash = sha256_hex(json.dumps(body, sort_keys=True, separators=(",", ":")))
        try:
            data = self.snippe.create_payment(body, idem)
        except SnippeError as exc:
            self._fail_order_before_payment(ref, "provider_rejected", f"Payment could not be started: {exc.message}")
            return
        except SnippeUnavailable:
            self._fail_order_before_payment(ref, "provider_unavailable", "Could not reach the mobile-money provider. No money was taken — please try again.")
            return
        except Exception:  # pragma: no cover - defensive
            self._fail_order_before_payment(ref, "provider_error", "Payment could not be started. No money was taken — please try again.")
            return

        reference = s(data.get("reference"))
        if not reference:
            self._fail_order_before_payment(ref, "provider_error", "The payment provider returned an unexpected response. No money was taken — please try again.")
            return
        amount = data.get("amount")
        amount_value = amount.get("value") if isinstance(amount, Mapping) else amount
        currency = (amount.get("currency") if isinstance(amount, Mapping) else None) or "TZS"
        provider_status = self._map_provider_status(s(data.get("status")) or "pending")
        now_dt = db.now_dt()
        now = db.to_iso(now_dt)
        exp_dt = db.parse_iso(data.get("expires_at")) or (now_dt + timedelta(seconds=self.cfg.payment_ttl_seconds))
        expires_at = db.to_iso(exp_dt)
        hold_expires = db.iso_after(self.cfg.reservation_grace_seconds, exp_dt)
        if provider_status not in ("pending", "processing", "completed", "failed", "cancelled"):
            provider_status = "pending"
        with self._conn() as conn:
            with db.write_tx(conn):
                current = conn.execute("SELECT * FROM orders WHERE ref = ? FOR UPDATE", (ref,)).fetchone()
                if not current or current["payment_reference"]:
                    return
                if int(amount_value if amount_value is not None else -1) != int(current["value_tzs"]) or str(currency).upper() != "TZS":
                    # Never trust a mismatched payment: cancel it locally without touching tickets.
                    self._release_hold(conn, current, now)
                    conn.execute(
                        "UPDATE orders SET status = 'failed', failure_code = 'amount_mismatch', failure_reason = 'The payment provider returned an unexpected amount.', updated_at = ? WHERE ref = ?",
                        (now, ref),
                    )
                    return
                cur = conn.execute(
                        """INSERT INTO payments (reference, order_ref, provider, method, amount_tzs, currency, status, phone, network_hint,
                           livemode, channel_provider, idempotency_key, request_hash, expires_at, last_checked_at, created_at, updated_at, raw_json)
                           VALUES (?, ?, 'snippe', 'mobile_money', ?, 'TZS', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""",
                        (reference, ref, int(amount_value), provider_status, current["payment_phone"], current["network_hint"],
                         1 if self.cfg.livemode else 0, s(data.get("channel", {}).get("provider") if isinstance(data.get("channel"), Mapping) else ""),
                         idem, request_hash, expires_at, now, now, now, json.dumps(data)[:20000]),
                    )
                if cur.rowcount != 1:
                    # The same payment reference is already attached elsewhere; do not double-link.
                    # ON CONFLICT DO NOTHING keeps the transaction alive on PostgreSQL.
                    self._release_hold(conn, current, now)
                    conn.execute(
                        "UPDATE orders SET status = 'failed', failure_code = 'provider_error', failure_reason = 'The payment provider returned a duplicate reference. No money was taken.', updated_at = ? WHERE ref = ?",
                        (now, ref),
                    )
                    return
                conn.execute(
                    "UPDATE orders SET payment_reference = ?, hold_expires_at = ?, updated_at = ? WHERE ref = ?",
                    (reference, hold_expires, now, ref),
                )
                if provider_status == "completed":
                    resp = {"status": "completed", "completed_at": data.get("completed_at")}
                    self._apply_state(conn, ref, "completed", payment_ref=reference, completed_at=s(data.get("completed_at")) or now, raw_json=data, source="create")
                elif provider_status in ("failed", "cancelled"):
                    self._apply_state(conn, ref, provider_status, payment_ref=reference, failure_code="provider_reported", failure_reason="The payment was not completed.", raw_json=data, source="create")

    # ======================================================================
    # PAYMENT STATE MACHINE (shared by webhook, polling, cleanup)
    # ======================================================================
    @staticmethod
    def _map_provider_status(raw: str) -> str:
        value = str(raw or "").strip().lower()
        if value in ("pending", "processing", "completed", "failed", "cancelled", "reversed", "expired"):
            return value
        if value in ("canceled", "cancelled"):
            return "cancelled"
        if value in ("success", "successful", "paid"):
            return "completed"
        if value in ("expire", "timed_out", "timeout"):
            return "expired"
        return value or "pending"

    def _release_hold(self, conn, order: Mapping[str, Any], now: str) -> None:
        """Release reserved stock (never touches sold). Caller re-reads stock_held."""
        if not int(order["stock_held"]):
            return
        rows = conn.execute("SELECT category_id, qty FROM order_items WHERE order_id = ?", (order["ref"],)).fetchall()
        # Lock in id order so concurrent release/complete calls cannot deadlock.
        by_cat: dict[str, int] = {}
        for r in rows:
            by_cat[s(r["category_id"])] = by_cat.get(s(r["category_id"]), 0) + int(r["qty"])
        for cid in sorted(by_cat):
            qty = by_cat[cid]
            conn.execute(
                """UPDATE ticket_categories SET reserved = CASE WHEN reserved >= ? THEN reserved - ? ELSE 0 END, updated_at = ? WHERE id = ?""",
                (qty, qty, now, cid),
            )
        conn.execute("UPDATE orders SET stock_held = 0 WHERE ref = ?", (order["ref"],))

    def _issue_tickets(self, conn, order: Mapping[str, Any], now: str) -> int:
        """Issue one unique ticket per ticket purchased (idempotent)."""
        existing = conn.execute("SELECT COUNT(*) AS n FROM tickets WHERE order_ref = ?", (order["ref"],)).fetchone()["n"]
        if existing:
            return 0
        items = conn.execute("SELECT * FROM order_items WHERE order_id = ? ORDER BY id ASC", (order["ref"],)).fetchall()
        ev = conn.execute("SELECT * FROM events WHERE id = ?", (order["event_id"],)).fetchone()
        seq = 0
        complimentary = 1 if order["kind"] == "complimentary" else 0
        for item in items:
            for _ in range(int(item["qty"])):
                seq += 1
                tid = f"{order['ref']}-{seq:02d}"
                conn.execute(
                    """INSERT INTO tickets (id, token, order_ref, event_id, category_id, category_name, seq, customer_name, event_title,
                       event_date, event_start_time, event_venue, price_tzs, complimentary, status, issued_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'valid', ?)""",
                    (tid, new_token(24), order["ref"], order["event_id"], item["category_id"], item["category_name"], seq,
                     order["customer_name"], ev["title"] if ev else "", ev["date"] if ev else "", ev["start_time"] if ev else "",
                     ev["venue"] if ev else "", 0 if complimentary else int(item["unit_price_tzs"]), complimentary, now),
                )
        # Delivery integration points: recorded, never claimed as sent.
        already = conn.execute("SELECT COUNT(*) AS n FROM notifications WHERE order_ref = ?", (order["ref"],)).fetchone()["n"]
        if not already:
            detail = "No email/WhatsApp delivery service is configured. Tickets are available on the confirmation page for download."
            if order["customer_email"]:
                conn.execute(
                    "INSERT INTO notifications (order_ref, channel, recipient, status, detail, created_at) VALUES (?, 'email', ?, 'not_configured', ?, ?)",
                    (order["ref"], order["customer_email"], detail, now),
                )
            conn.execute(
                "INSERT INTO notifications (order_ref, channel, recipient, status, detail, created_at) VALUES (?, 'whatsapp', ?, 'not_configured', ?, ?)",
                (order["ref"], order["customer_phone"], detail, now),
            )
        return seq

    def _ensure_payment_row(self, conn, order: Mapping[str, Any], payment_ref: str, now: str) -> Mapping[str, Any] | None:
        pay = conn.execute("SELECT * FROM payments WHERE order_ref = ?", (order["ref"],)).fetchone()
        if pay:
            return pay
        if not payment_ref:
            return None
        idem = ("wh-" + sha256_hex(payment_ref))[:30]
        # ON CONFLICT DO NOTHING instead of catching IntegrityError: a failed
        # INSERT would abort the surrounding PostgreSQL transaction.
        cur = conn.execute(
            """INSERT INTO payments (reference, order_ref, provider, method, amount_tzs, currency, status, phone, network_hint,
               livemode, idempotency_key, request_hash, created_at, updated_at, raw_json)
               VALUES (?, ?, 'snippe', 'mobile_money', ?, 'TZS', 'pending', ?, ?, ?, ?, '', ?, ?, '{}')
               ON CONFLICT DO NOTHING""",
            (payment_ref, order["ref"], int(order["value_tzs"]), order["payment_phone"], order["network_hint"],
             1 if self.cfg.livemode else 0, idem, now, now),
        )
        if cur.rowcount != 1:
            # The reference is already attached to another order (or the order
            # already has a payment): never double-link.
            return None
        return conn.execute("SELECT * FROM payments WHERE order_ref = ?", (order["ref"],)).fetchone()

    def _apply_state(self, conn, ref: str, target: str, *, payment_ref: str = "", failure_code: str = "",
                     failure_reason: str = "", provider: str = "", livemode: bool | None = None,
                     raw_json: Any = None, completed_at: str = "", expires_at: str = "", source: str = "") -> str:
        """Apply a provider-verified state. MUST be called inside a write transaction.

        Idempotent and safe against out-of-order events (e.g. a late
        ``payment.completed`` after ``payment.failed``). Returns a result tag.
        """
        now = db.now_iso()
        # Row lock: serialises webhook, status-poll, expiry and push transitions
        # for the same order on PostgreSQL (SQLite serialises writers anyway).
        order = conn.execute("SELECT * FROM orders WHERE ref = ? FOR UPDATE", (ref,)).fetchone()
        if not order:
            return "order_not_found"
        pref = payment_ref or s(order["payment_reference"])
        pay = self._ensure_payment_row(conn, order, pref, now)
        if pref and not pay:
            return "payment_reference_conflict"
        if payment_ref and pay and s(pay["reference"]) != payment_ref:
            return "payment_reference_conflict"
        cur = order["status"]
        raw_text = None
        if raw_json is not None:
            try:
                raw_text = json.dumps(raw_json)[:50000]
            except (TypeError, ValueError):
                raw_text = None
        channel_provider = ""
        if isinstance(raw_json, Mapping):
            ch = raw_json.get("channel")
            if isinstance(ch, Mapping):
                channel_provider = s(ch.get("provider"))
                if isinstance(ch.get("type"), str) and not channel_provider:
                    channel_provider = s(ch.get("type"))

        def finish_payment(status_value: str, **extra) -> None:
            nonlocal pay
            if not pay:
                return
            sets = ["status = ?", "updated_at = ?"]
            vals: list[Any] = [status_value, now]
            for col in ("completed_at", "failure_code", "failure_reason", "expires_at"):
                if col in extra and extra[col] is not None:
                    sets.append(f"{col} = ?")
                    vals.append(extra[col])
            if channel_provider:
                sets.append("channel_provider = ?")
                vals.append(channel_provider[:40])
            if raw_text is not None:
                sets.append("raw_json = ?")
                vals.append(raw_text)
            if livemode is not None:
                sets.append("livemode = ?")
                vals.append(1 if livemode else 0)
            vals.append(pay["reference"])
            conn.execute(f"UPDATE payments SET {', '.join(sets)} WHERE reference = ?", tuple(vals))

        # ---------------- completed ----------------------------------------
        if target == "completed":
            if cur == "completed":
                finish_payment("completed", completed_at=completed_at or pay["completed_at"] if pay else None)
                return "already_completed"
            if cur == "reversed":
                return "ignored_order_reversed"
            items = conn.execute("SELECT * FROM order_items WHERE order_id = ? ORDER BY category_id, id", (ref,)).fetchall()
            self._lock_categories(conn, [it["category_id"] for it in items])
            oversold: list[str] = []
            held = int(order["stock_held"])
            for it in items:
                qty = int(it["qty"])
                if held:
                    conn.execute(
                        """UPDATE ticket_categories SET
                           reserved = CASE WHEN reserved >= ? THEN reserved - ? ELSE 0 END,
                           sold = sold + ?, updated_at = ? WHERE id = ?""",
                        (qty, qty, qty, now, it["category_id"]),
                    )
                else:
                    conn.execute("UPDATE ticket_categories SET sold = sold + ?, updated_at = ? WHERE id = ?", (qty, now, it["category_id"]))
                cat = conn.execute("SELECT name, total_qty, sold, reserved FROM ticket_categories WHERE id = ?", (it["category_id"],)).fetchone()
                if cat and int(cat["sold"]) + int(cat["reserved"]) > int(cat["total_qty"]):
                    over = int(cat["sold"]) + int(cat["reserved"]) - int(cat["total_qty"])
                    oversold.append(f"{cat['name']} over by {over}")
            exception = ("Oversold after late payment confirmation: " + "; ".join(oversold)) if oversold else None
            done_at = completed_at or now
            conn.execute(
                """UPDATE orders SET status = 'completed', stock_held = 0, failure_code = NULL, failure_reason = NULL,
                   completed_at = ?, cancelled_at = NULL, stock_exception = COALESCE(stock_exception, ?), updated_at = ? WHERE ref = ?""",
                (done_at, exception, now, ref),
            )
            finish_payment("completed", completed_at=done_at)
            self._issue_tickets(conn, conn.execute("SELECT * FROM orders WHERE ref = ?", (ref,)).fetchone(), now)
            return "completed"

        # ---------------- reversed -----------------------------------------
        if target == "reversed":
            if cur == "reversed":
                finish_payment("reversed")
                return "already_reversed"
            if cur == "completed":
                items = conn.execute("SELECT * FROM order_items WHERE order_id = ? ORDER BY category_id, id", (ref,)).fetchall()
                self._lock_categories(conn, [it["category_id"] for it in items])
                for it in items:
                    conn.execute(
                        """UPDATE ticket_categories SET sold = CASE WHEN sold >= ? THEN sold - ? ELSE 0 END, updated_at = ? WHERE id = ?""",
                        (int(it["qty"]), int(it["qty"]), now, it["category_id"]),
                    )
                conn.execute(
                    "UPDATE tickets SET status = 'cancelled', cancelled_at = ?, cancel_reason = 'Payment reversed' WHERE order_ref = ? AND status = 'valid'",
                    (now, ref),
                )
                conn.execute("UPDATE orders SET status = 'reversed', cancelled_at = ?, updated_at = ? WHERE ref = ?", (now, now, ref))
                finish_payment("reversed")
                return "reversed"
            # Reversal on an order that was never completed: release the hold and close it.
            self._release_hold(conn, order, now)
            conn.execute("UPDATE orders SET status = 'reversed', cancelled_at = ?, updated_at = ? WHERE ref = ?", (now, now, ref))
            finish_payment("reversed")
            return "reversed_uncompleted"

        # ---------------- failed / cancelled / expired ----------------------
        if target in ("failed", "cancelled", "expired"):
            if cur in ("completed", "reversed"):
                return f"ignored_order_{cur}"
            if cur == target:
                if failure_reason:
                    conn.execute("UPDATE orders SET failure_reason = COALESCE(failure_reason, ?), updated_at = ? WHERE ref = ?", (failure_reason[:300], now, ref))
                finish_payment(target)
                return f"already_{target}"
            self._release_hold(conn, order, now)
            cancelled_at = (order["cancelled_at"] or now) if target == "cancelled" else order["cancelled_at"]
            conn.execute(
                """UPDATE orders SET status = ?, stock_held = 0, failure_code = ?, failure_reason = ?, cancelled_at = ?, updated_at = ? WHERE ref = ?""",
                (target, (failure_code or "")[:80] or None, (failure_reason or "")[:300] or None, cancelled_at, now, ref),
            )
            pay_target = "expired" if target == "expired" else target
            finish_payment(pay_target, failure_code=(failure_code or "")[:80] or None, failure_reason=(failure_reason or "")[:300] or None)
            return target

        return "ignored_unknown_target"

    # ======================================================================
    # PROVIDER RECONCILIATION (status polling, cleanup, missed webhooks)
    # ======================================================================
    @staticmethod
    def _extract_amount(data: Mapping[str, Any]) -> tuple[int | None, str]:
        amount = data.get("amount")
        if isinstance(amount, Mapping):
            value = money_int(amount.get("value"))
            currency = s(amount.get("currency") or "TZS").upper()
            return value, currency
        if amount is None:
            return None, ""
        return money_int(amount), "TZS"

    def _apply_from_provider_data(self, ref: str, expected_reference: str, data: Mapping[str, Any], source: str) -> str:
        """Validate and apply a payment object fetched from Snippe."""
        target = self._map_provider_status(s(data.get("status")))
        if target in ("pending", "processing"):
            now = db.now_iso()
            exp = db.parse_iso(data.get("expires_at"))
            with self._conn() as conn:
                with db.write_tx(conn):
                    if exp:
                        conn.execute("UPDATE payments SET last_checked_at = ?, expires_at = ? WHERE reference = ?", (now, db.to_iso(exp), expected_reference))
                    else:
                        conn.execute("UPDATE payments SET last_checked_at = ? WHERE reference = ?", (now, expected_reference))
            return "pending"
        if target not in ("completed", "failed", "cancelled", "reversed", "expired"):
            return "unknown_status"
        with self._conn() as conn:
            order = conn.execute("SELECT * FROM orders WHERE ref = ?", (ref,)).fetchone()
            if not order:
                return "order_not_found"
            value, currency = self._extract_amount(data)
            if value is None or value != int(order["value_tzs"]) or currency != "TZS":
                return "amount_mismatch"
            with db.write_tx(conn):
                return self._apply_state(
                    conn, ref, "cancelled" if target == "expired" else target,
                    payment_ref=expected_reference,
                    failure_code=s(data.get("failure_code"))[:80],
                    failure_reason=s(data.get("failure_reason"))[:300],
                    raw_json=data, completed_at=s(data.get("completed_at")), expires_at=s(data.get("expires_at")),
                    source=source,
                )

    def _reconcile_ref(self, ref: str) -> str:
        """Fetch the authoritative payment status from Snippe for one order.

        Returns ``"ok"`` (provider answered), ``"not_found"`` (provider says the
        payment does not exist), ``"unreachable"`` (network/auth failure) or
        ``"skipped"``.
        """
        with self._reconcile_lock:
            with self._conn() as conn:
                order = conn.execute("SELECT * FROM orders WHERE ref = ?", (ref,)).fetchone()
                if not order or order["status"] not in ("pending", "processing"):
                    return "skipped"
                pref = s(order["payment_reference"])
                if not pref:
                    return "skipped"
            if not self.cfg.payments_enabled:
                return "unreachable"
            try:
                data = self.snippe.get_payment(pref)
            except SnippeError as exc:
                if exc.status == 404:
                    return "not_found"
                return "unreachable"
            except SnippeUnavailable:
                return "unreachable"
            except Exception:  # pragma: no cover - defensive
                return "unreachable"
            if s(data.get("reference")) and s(data.get("reference")) != pref:
                return "unreachable"
            self._apply_from_provider_data(ref, pref, data, "poll")
            return "ok"

    def _expire_if_due(self, ref: str, provider_known: bool) -> bool:
        """Release the hold of an unpaid order once its reservation has expired."""
        with self._conn() as conn:
            order = conn.execute("SELECT * FROM orders WHERE ref = ?", (ref,)).fetchone()
            if not order or order["status"] not in ("pending", "processing"):
                return False
            now_dt = db.now_dt()
            hold_dt = db.parse_iso(order["hold_expires_at"])
            if hold_dt is None:
                return False
            # When the provider could not be reached, keep the hold a little
            # longer so a late webhook/status check cannot oversell the stock.
            hard_dt = hold_dt + timedelta(seconds=STALE_PAYMENT_SECONDS)
            if now_dt < hold_dt:
                return False
            if not provider_known and now_dt < hard_dt:
                return False
            now = db.to_iso(now_dt)
            with db.write_tx(conn):
                fresh = conn.execute("SELECT * FROM orders WHERE ref = ? FOR UPDATE", (ref,)).fetchone()
                if not fresh or fresh["status"] not in ("pending", "processing"):
                    return False
                self._apply_state(
                    conn, ref, "expired",
                    payment_ref=s(fresh["payment_reference"]),
                    failure_code="payment_expired",
                    failure_reason="The payment was not completed before the reservation time ran out. Reserved tickets were released.",
                    source="expire",
                )
            return True

    def _needs_poll(self, order: Mapping[str, Any], now_dt) -> bool:
        with self._conn() as conn:
            pay = conn.execute("SELECT last_checked_at FROM payments WHERE order_ref = ?", (order["ref"],)).fetchone()
        if not pay or not pay["last_checked_at"]:
            return True
        checked = db.parse_iso(pay["last_checked_at"])
        if not checked:
            return True
        return (now_dt - checked).total_seconds() >= 4.0

    def cleanup_expired(self) -> int:
        """Background maintenance: reconcile stale pending orders and expire holds."""
        now_dt = db.now_dt()
        now = db.to_iso(now_dt)
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM orders WHERE status IN ('pending','processing') ORDER BY created_at ASC LIMIT 40"
            ).fetchall()
        changed = 0
        known_status: dict[str, str] = {}
        for order in rows:
            ref = order["ref"]
            hold_dt = db.parse_iso(order["hold_expires_at"])
            hold_expired = bool(hold_dt and hold_dt <= now_dt)
            has_payment = bool(order["payment_reference"])
            created_dt = db.parse_iso(order["created_at"])
            young = bool(created_dt and (now_dt - created_dt).total_seconds() < 2)
            if has_payment and not young and (hold_expired or self._needs_poll(order, now_dt)):
                # Poll so a missed webhook cannot leave stock held or a paid
                # order without tickets.
                known_status[ref] = self._reconcile_ref(ref)
            if hold_expired or (not has_payment and hold_dt and hold_dt + timedelta(seconds=STALE_PAYMENT_SECONDS) <= now_dt):
                if self._expire_if_due(ref, known_status.get(ref) in ("ok", "not_found")):
                    changed += 1
        # If the reconcile itself changed the order (completed/failed), count it.
        return changed

    # ======================================================================
    # WEBHOOKS (Snippe-signed)
    # ======================================================================
    @staticmethod
    def _webhook_order_ref(data: Mapping[str, Any]) -> str:
        meta = data.get("metadata")
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except ValueError:
                meta = {}
        if not isinstance(meta, Mapping):
            return ""
        return s(meta.get("order_id") or meta.get("order_ref") or meta.get("orderId")).strip()

    def handle_webhook(self, headers: Mapping[str, str], raw_body: bytes) -> dict:
        if not self.cfg.webhook_enabled:
            raise ApiError(503, "Webhook signing secret is not configured on this server.", "webhook_not_configured")
        lower = {str(k).lower(): v for k, v in (headers or {}).items()}
        ok, reason = verify_webhook_signature(
            self.cfg.snippe_webhook_secret,
            lower.get("x-webhook-timestamp"),
            lower.get("x-webhook-signature"),
            raw_body,
        )
        if not ok:
            raise ApiError(401, f"Invalid webhook signature ({reason}).", "invalid_signature")
        try:
            envelope = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "Webhook body is not valid JSON.", "invalid_payload")
        if not isinstance(envelope, Mapping):
            raise ApiError(400, "Webhook body must be a JSON object.", "invalid_payload")
        event_id = s(envelope.get("id")).strip()
        event_type = s(envelope.get("type")).strip()
        data = envelope.get("data")
        if not event_id or len(event_id) > 160 or not event_type or not isinstance(data, Mapping):
            raise ApiError(400, "Webhook envelope is missing required fields.", "invalid_payload")
        livemode = envelope.get("livemode")
        if not isinstance(livemode, bool):
            raise ApiError(400, "Webhook 'livemode' must be a boolean.", "invalid_payload")
        now = db.now_iso()
        payload_text = raw_body.decode("utf-8", "replace")[:100000]
        type_map = {
            "payment.completed": "completed", "payment.failed": "failed",
            "payment.cancelled": "cancelled", "payment.reversed": "reversed",
        }
        target = type_map.get(event_type)

        # Sandbox events must never count as live money and vice versa.
        if livemode != self.cfg.livemode:
            with self._conn() as conn:
                with db.write_tx(conn):
                    conn.execute(
                        "INSERT INTO webhook_events (id, type, livemode, received_at, processed, result, payload) VALUES (?, ?, ?, ?, 0, ?, ?) ON CONFLICT (id) DO NOTHING",
                        (event_id, event_type[:60], 1 if livemode else 0, now, "livemode_mismatch", payload_text),
                    )
            return {"received": True, "ignored": "livemode_mismatch"}

        with self._conn() as conn:
            duplicate = conn.execute("SELECT id FROM webhook_events WHERE id = ?", (event_id,)).fetchone()
        if duplicate:
            return {"received": True, "duplicate": True}

        if target is None:
            with self._conn() as conn:
                with db.write_tx(conn):
                    conn.execute(
                        "INSERT INTO webhook_events (id, type, livemode, received_at, processed, result, payload) VALUES (?, ?, ?, ?, 1, ?, ?) ON CONFLICT (id) DO NOTHING",
                        (event_id, event_type[:60], 1 if livemode else 0, now, "ignored_event_type", payload_text),
                    )
            return {"received": True, "ignored": "event_type"}

        reference = s(data.get("reference")).strip()
        if not reference or len(reference) > 200:
            raise ApiError(400, "Webhook payment data has no reference.", "invalid_payload")
        fail_code = s(data.get("failure_code"))[:80]
        fail_reason = s(data.get("failure_reason"))[:300]
        completed_at = s(data.get("completed_at"))
        expires_at = s(data.get("expires_at"))

        outcome: dict[str, Any] = {}
        error_to_raise: ApiError | None = None
        with self._conn() as conn:
            with db.write_tx(conn):
                # Dedupe on the event id: a concurrent duplicate blocks on the
                # primary key, then inserts nothing (rowcount 0).
                cur = conn.execute(
                    "INSERT INTO webhook_events (id, type, livemode, received_at, processed, result, payload) VALUES (?, ?, ?, ?, 0, NULL, ?) ON CONFLICT (id) DO NOTHING",
                    (event_id, event_type[:60], 1 if livemode else 0, now, payload_text),
                )
                if cur.rowcount == 0:
                    outcome = {"received": True, "duplicate": True}
                else:
                    # Lock the order row first so a webhook racing a status poll
                    # or an expiry sweep is applied strictly one after the other.
                    order = conn.execute(
                        "SELECT o.* FROM orders o JOIN payments p ON p.order_ref = o.ref WHERE p.reference = ? FOR UPDATE OF o",
                        (reference,),
                    ).fetchone()
                    if not order:
                        meta_ref = self._webhook_order_ref(data)
                        if meta_ref:
                            order = conn.execute("SELECT * FROM orders WHERE ref = ? FOR UPDATE", (meta_ref,)).fetchone()
                    if not order:
                        conn.execute("UPDATE webhook_events SET processed = 0, result = 'unknown_order' WHERE id = ?", (event_id,))
                        outcome = {"received": True, "ignored": "unknown_order"}
                    else:
                        ref = order["ref"]
                        conflict = bool(order["payment_reference"]) and s(order["payment_reference"]) != reference
                        value, currency = self._extract_amount(data)
                        amount_ok = value is not None and value == int(order["value_tzs"]) and currency == "TZS"
                        if conflict:
                            conn.execute("UPDATE webhook_events SET processed = 0, result = 'payment_reference_conflict' WHERE id = ?", (event_id,))
                            error_to_raise = ApiError(400, "Webhook payment reference does not match the order.", "payment_reference_conflict")
                        elif not amount_ok:
                            conn.execute("UPDATE webhook_events SET processed = 0, result = 'amount_mismatch' WHERE id = ?", (event_id,))
                            error_to_raise = ApiError(400, "Webhook amount does not match the order.", "amount_mismatch")
                        else:
                            if target in ("completed", "reversed"):
                                status_value = self._apply_state(
                                    conn, ref, target, payment_ref=reference, failure_code=fail_code, failure_reason=fail_reason,
                                    livemode=livemode, raw_json=data, completed_at=completed_at, expires_at=expires_at, source="webhook",
                                )
                            elif order["status"] in ("completed", "reversed"):
                                # Out-of-order failure/cancel after completion is ignored.
                                status_value = f"ignored_order_{order['status']}"
                            else:
                                status_value = self._apply_state(
                                    conn, ref, target, payment_ref=reference, failure_code=fail_code, failure_reason=fail_reason,
                                    livemode=livemode, raw_json=data, completed_at=completed_at, expires_at=expires_at, source="webhook",
                                )
                            processed = 1 if not status_value.startswith("ignored") and "conflict" not in status_value else 0
                            conn.execute(
                                "UPDATE webhook_events SET processed = ?, result = ? WHERE id = ?",
                                (processed, status_value[:120], event_id),
                            )
                            outcome = {"received": True, "result": status_value, "orderRef": ref}
        if error_to_raise:
            raise error_to_raise
        return outcome

    # ======================================================================
    # CUSTOMER ORDER ACCESS (reference + opaque order token)
    # ======================================================================
    def _authorize_public_order(self, ref: str, token: str) -> Mapping[str, Any]:
        with self._conn() as conn:
            order = conn.execute("SELECT * FROM orders WHERE ref = ?", (str(ref or "").strip(),)).fetchone()
        expected = s(order["access_token"]) if order else ""
        provided = str(token or "")
        same = bool(expected) and hmac.compare_digest(expected.encode("utf-8"), provided.encode("utf-8"))
        if not order or not same:
            raise ApiError(404, "Order not found. Please check your confirmation link.", "not_found")
        return order

    def _maybe_reconcile_public(self, ref: str) -> None:
        with self._conn() as conn:
            order = conn.execute("SELECT * FROM orders WHERE ref = ?", (ref,)).fetchone()
            if not order or order["status"] not in ("pending", "processing"):
                return
            pref = s(order["payment_reference"])
        if not pref:
            return
        known = self._reconcile_ref(ref)
        self._expire_if_due(ref, known in ("ok", "not_found"))

    def get_public_order(self, ref: str, token: str, base_url: str = "", reconcile: bool = True) -> dict:
        self._authorize_public_order(ref, token)
        if reconcile:
            self._maybe_reconcile_public(ref)
        with self._conn() as conn:
            return self._load_order_public(conn, ref, base_url)

    def push_public_order(self, ref: str, token: str, base_url: str = "") -> dict:
        self._authorize_public_order(ref, token)
        self._push(ref)
        with self._conn() as conn:
            return self._load_order_public(conn, ref, base_url)

    def admin_push_order(self, ref: str, base_url: str = "") -> dict:
        self._push(ref)
        return self.get_admin_order(ref, base_url)

    def _push(self, ref: str) -> None:
        with self._conn() as conn:
            order = conn.execute("SELECT * FROM orders WHERE ref = ?", (ref,)).fetchone()
        if not order:
            raise ApiError(404, "Order not found.", "not_found")
        if order["status"] not in ("pending", "processing"):
            raise ApiError(409, "This payment is no longer waiting for confirmation. Refresh to see its latest status.", "not_pending")
        pref = s(order["payment_reference"])
        if not pref:
            raise ApiError(409, "This order has no mobile-money payment to resend.", "no_payment")
        if not self.cfg.payments_enabled:
            raise ApiError(503, "Online mobile-money payments are not configured.", "payments_unavailable")
        try:
            self.snippe.push_payment(pref)
        except SnippeError as exc:
            if exc.error_code == "VAL_002" or exc.status == 409:
                self._reconcile_ref(ref)
                raise ApiError(409, "This payment is no longer pending. Refresh to see its latest status.", "not_pending")
            if exc.error_code == "PAY_001":
                raise ApiError(409, "The provider could not resend the prompt automatically. Check your phone for the original USSD prompt, or start a new checkout if it has expired.", "push_failed")
            if exc.status == 429:
                raise ApiError(429, "Too many requests to the payment provider. Please wait a moment and try again.", "rate_limited")
            raise ApiError(409, f"Could not resend the USSD prompt: {exc.message}", "push_failed")
        except SnippeUnavailable:
            raise ApiError(502, "Could not reach the payment provider to resend the prompt. Please try again.", "provider_unavailable")
        now = db.now_iso()
        with self._conn() as conn:
            with db.write_tx(conn):
                conn.execute("UPDATE orders SET status = 'processing', updated_at = ? WHERE ref = ? AND status = 'pending'", (now, ref))
                conn.execute("UPDATE payments SET status = 'processing', updated_at = ? WHERE order_ref = ? AND status = 'pending'", (now, ref))

    # ======================================================================
    # ADMIN MANUAL ORDERS (complimentary vs payment-required)
    # ======================================================================
    def admin_create_order(self, payload: Mapping[str, Any], base_url: str = "") -> dict:
        if not isinstance(payload, Mapping):
            raise ApiError(400, "Invalid request body.", "validation_error")
        mode = str(payload.get("mode") or "").strip().lower()
        if mode not in ("complimentary", "payment_required"):
            raise ApiError(400, "Choose whether this is a complimentary order or a payment-required order.", "validation_error")
        event_id = str(payload.get("eventId") or "").strip()
        items = self._clean_items(payload.get("items"))
        customer = self._clean_customer(payload, require_email=(mode == "payment_required"))
        network = self._clean_network(payload.get("network"), customer["phone"])
        if mode == "payment_required" and not self.cfg.payments_enabled:
            raise ApiError(503, "Online mobile-money payments are not configured. A payment-required order cannot be created; use a complimentary order instead.", "payments_unavailable")

        now_dt = db.now_dt()
        now = db.to_iso(now_dt)
        with self._conn() as conn:
            with db.write_tx(conn):
                ev = conn.execute("SELECT * FROM events WHERE id = ? FOR SHARE", (event_id,)).fetchone()
                if not ev:
                    raise ApiError(404, "Event not found.", "not_found")
                # Same lock order as checkout: event -> categories sorted by id.
                locked: dict[str, Any] = {}
                for cid in sorted({item["categoryId"] for item in items}):
                    row = conn.execute(
                        "SELECT * FROM ticket_categories WHERE id = ? AND event_id = ? FOR UPDATE",
                        (cid, event_id),
                    ).fetchone()
                    if row:
                        locked[cid] = row
                lines: list[dict] = []
                total = 0
                for item in items:
                    cat = locked.get(item["categoryId"])
                    if not cat or not cat["active"]:
                        raise ApiError(409, "A selected ticket category is no longer available. Reload the page and try again.", "category_unavailable")
                    remaining = self._category_remaining(cat)
                    if item["qty"] > remaining:
                        raise ApiError(409, f"Only {remaining} ticket(s) of “{cat['name']}” are available.", "insufficient_stock")
                    lines.append({"cat": cat, "qty": item["qty"], "unit": int(cat["price_tzs"])})
                    total += int(cat["price_tzs"]) * item["qty"]
                if mode == "payment_required" and total < MIN_ONLINE_AMOUNT_TZS:
                    raise ApiError(400, f"Mobile-money payment requires a total of at least TZS {MIN_ONLINE_AMOUNT_TZS:,}. Use a complimentary order for free tickets.", "validation_error")
                if mode == "complimentary":
                    for line in lines:
                        cur = conn.execute(
                            """UPDATE ticket_categories SET sold = sold + ?, updated_at = ?
                               WHERE id = ? AND active = 1 AND (total_qty - sold - reserved) >= ?""",
                            (line["qty"], now, line["cat"]["id"], line["qty"]),
                        )
                        if cur.rowcount != 1:
                            raise ApiError(409, f"“{line['cat']['name']}” no longer has enough tickets.", "insufficient_stock")
                else:
                    for line in lines:
                        cur = conn.execute(
                            """UPDATE ticket_categories SET reserved = reserved + ?, updated_at = ?
                               WHERE id = ? AND active = 1 AND (total_qty - sold - reserved) >= ?""",
                            (line["qty"], now, line["cat"]["id"], line["qty"]),
                        )
                        if cur.rowcount != 1:
                            raise ApiError(409, f"“{line['cat']['name']}” no longer has enough tickets.", "insufficient_stock")
                ref = self._unique_order_ref(conn)
                hold_expires = db.iso_after(self.cfg.hold_seconds, now_dt) if mode == "payment_required" else None
                kind = "complimentary" if mode == "complimentary" else "paid"
                status = "completed" if mode == "complimentary" else "pending"
                conn.execute(
                    """INSERT INTO orders (ref, event_id, kind, source, status, customer_name, customer_phone, customer_email,
                       total_tzs, value_tzs, currency, access_token, checkout_key, payment_phone, network_hint, hold_expires_at,
                       stock_held, completed_at, created_at, updated_at)
                       VALUES (?, ?, ?, 'admin', ?, ?, ?, ?, ?, ?, 'TZS', ?, NULL, ?, ?, ?, ?, ?, ?, ?)""",
                    (ref, event_id, kind, status, customer["fullName"], customer["phone"], customer["email"],
                     0 if mode == "complimentary" else total, total, new_token(24), customer["phone"], network,
                     hold_expires, 1 if mode == "payment_required" else 0, now if mode == "complimentary" else None, now, now),
                )
                for line in lines:
                    cat = line["cat"]
                    conn.execute(
                        """INSERT INTO order_items (order_id, category_id, category_name, unit_price_tzs, qty, line_total_tzs)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (ref, cat["id"], cat["name"], line["unit"], line["qty"], line["unit"] * line["qty"]),
                    )
                if mode == "complimentary":
                    order = conn.execute("SELECT * FROM orders WHERE ref = ?", (ref,)).fetchone()
                    self._issue_tickets(conn, order, now)
        if mode == "payment_required":
            # A payment-required order stays pending until Snippe verifies the
            # payment (webhook or authenticated status check). It is never
            # marked paid just because an admin created it.
            self._start_snippe_payment(ref, even_if_provider_disabled=False, base_url=base_url)
        return self.get_admin_order(ref, base_url)

    # ======================================================================
    # STAFF TICKET VERIFICATION / CHECK-IN
    # ======================================================================
    TICKET_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

    def _staff_ticket_payload(self, conn, row: Mapping[str, Any] | None, token: str, base_url: str = "") -> dict:
        if not row:
            return {"status": "invalid", "token": str(token or "")[:80], "ticket": None}
        ticket = self._ticket_json(row, base_url)
        order = conn.execute("SELECT ref, status, kind, event_id FROM orders WHERE ref = ?", (row["order_ref"],)).fetchone()
        order_status = order["status"] if order else ""
        is_test = self._row_is_test(row)
        if row["status"] == "valid":
            state = "valid_test" if is_test else "valid"
        elif row["status"] == "used":
            state = "already_used"
        else:
            state = "cancelled"
        return {
            "status": state,
            "ticket": ticket,
            "orderStatus": order_status,
            "orderKind": order["kind"] if order else "",
            "complimentary": bool(row["complimentary"]),
            "isTest": is_test,
            "test": is_test,
        }

    def staff_lookup_ticket(self, token: Any, base_url: str = "") -> dict:
        token_s = str(token or "").strip()
        with self._conn() as conn:
            row = None
            if self.TICKET_TOKEN_RE.match(token_s):
                row = conn.execute("SELECT * FROM tickets WHERE token = ?", (token_s,)).fetchone()
            return self._staff_ticket_payload(conn, row, token_s, base_url)

    def staff_check_in(self, token: Any, staff_email: str, base_url: str = "") -> dict:
        token_s = str(token or "").strip()
        if not self.TICKET_TOKEN_RE.match(token_s):
            raise ApiError(404, "Invalid ticket code.", "ticket_not_found")
        now = db.now_iso()
        with self._conn() as conn:
            with db.write_tx(conn):
                cur = conn.execute(
                    "UPDATE tickets SET status = 'used', used_at = ?, used_by = ? WHERE token = ? AND status = 'valid'",
                    (now, str(staff_email or "staff")[:160], token_s),
                )
                if cur.rowcount != 1:
                    row = conn.execute("SELECT * FROM tickets WHERE token = ?", (token_s,)).fetchone()
                    if not row:
                        raise ApiError(404, "Invalid ticket code. This ticket does not exist.", "ticket_not_found")
                    if row["status"] == "used":
                        raise ApiError(409, "This ticket has already been checked in. Duplicate entry is not allowed.", "already_used", self._staff_ticket_payload(conn, row, token_s, base_url))
                    raise ApiError(409, "This ticket was cancelled and cannot be checked in.", "ticket_cancelled", self._staff_ticket_payload(conn, row, token_s, base_url))
                row = conn.execute("SELECT * FROM tickets WHERE token = ?", (token_s,)).fetchone()
                payload = self._staff_ticket_payload(conn, row, token_s, base_url)
                payload["status"] = "checked_in"
                payload["checkedIn"] = True
                return payload
