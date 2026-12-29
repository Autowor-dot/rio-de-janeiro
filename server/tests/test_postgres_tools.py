"""Tests for the PostgreSQL migration CLI and SQLite importer.

Run from the project root with a Python that has psycopg + pgserver:

    python server/tests/test_postgres_tools.py

When pgserver/psycopg are unavailable (e.g. the stdlib-only system Python),
the PostgreSQL classes are skipped and only the SQLite CLI checks run. The
PostgreSQL tests start an isolated throwaway pgserver instance in a temp
directory; no real database is touched.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from server import db  # noqa: E402
from server import import_sqlite  # noqa: E402

try:
    import pgserver
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - depends on environment
    pgserver = None
    psycopg = None
    dict_row = None

TS = "2026-01-01T00:00:00Z"


def _hash_files(path: Path) -> str:
    digest = hashlib.sha256()
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(path) + suffix)
        if p.is_file():
            digest.update(p.read_bytes())
    return digest.hexdigest()


def make_fixture(path: Path, *, orphan: bool = False, unknown: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    db.init_db(path)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA foreign_keys = OFF")  # fixture may deliberately break FKs
        conn.execute(
            "INSERT INTO admins (id, email, password_hash, created_at, updated_at) VALUES (41, 'rio@gmail.com', 'salt$hash', ?, ?)",
            (TS, TS),
        )
        conn.execute(
            "INSERT INTO admin_sessions (token_hash, admin_id, created_at, expires_at) VALUES ('tokenhash123', 41, ?, '2026-01-02T00:00:00Z')",
            (TS,),
        )
        conn.execute("INSERT INTO settings (key, value) VALUES ('business', ?)", ('{"businessName": "Rio de Janeiro"}',))
        conn.execute(
            """INSERT INTO events (id, title, description, poster, poster_alt, date, start_time, end_time, venue, category,
               status, archive_as_past, payment_json, created_at, updated_at)
               VALUES ('pg-import-night', 'Import Night', 'Imported event.', '', '', '2026-02-01', '21:00', '03:00',
               'Hamugembe, Bukoba', 'Nightlife', 'published', 0, '{}', ?, ?)""",
            (TS, TS),
        )
        conn.execute(
            """INSERT INTO ticket_categories (id, event_id, name, description, price_tzs, total_qty, sold, reserved,
               sales_close_date, sort_order, active, created_at, updated_at)
               VALUES ('cat_0123abcd', 'pg-import-night', 'Normal', 'std', 5000, 5, 2, 0, '', 0, 1, ?, ?)""",
            (TS, TS),
        )
        conn.execute(
            """INSERT INTO orders (ref, event_id, kind, source, status, customer_name, customer_phone, customer_email,
               total_tzs, value_tzs, currency, access_token, checkout_key, payment_reference, payment_phone, network_hint,
               hold_expires_at, stock_held, failure_code, failure_reason, stock_exception, created_at, updated_at,
               completed_at, cancelled_at)
               VALUES ('RJ-TEST001', 'pg-import-night', 'paid', 'online', 'completed', 'Amina Juma', '255740000001',
               'amina@example.com', 10000, 10000, 'TZS', 'token-test-1234567890', 'ck-testfixture1', 'pay_ref_001',
               '255740000001', 'mpesa', NULL, 0, NULL, NULL, NULL, ?, ?, ?, NULL)""",
            (TS, TS, TS),
        )
        conn.execute(
            "INSERT INTO order_items (id, order_id, category_id, category_name, unit_price_tzs, qty, line_total_tzs) "
            "VALUES (101, 'RJ-TEST001', 'cat_0123abcd', 'Normal', 5000, 2, 10000)"
        )
        conn.execute(
            """INSERT INTO payments (reference, order_ref, provider, method, amount_tzs, currency, status, phone, network_hint,
               livemode, channel_provider, idempotency_key, request_hash, expires_at, last_checked_at, created_at, updated_at,
               completed_at, failure_code, failure_reason, raw_json)
               VALUES ('pay_ref_001', 'RJ-TEST001', 'snippe', 'mobile_money', 10000, 'TZS', 'completed', '255740000001',
               'mpesa', 0, NULL, 'rio-RJ-TEST001', '', NULL, ?, ?, ?, ?, NULL, NULL, '{}')""",
            (TS, TS, TS, TS),
        )
        for seq in (1, 2):
            conn.execute(
                """INSERT INTO tickets (id, token, order_ref, event_id, category_id, category_name, seq, customer_name,
                   event_title, event_date, event_start_time, event_venue, price_tzs, complimentary, status, issued_at)
                   VALUES (?, ?, 'RJ-TEST001', 'pg-import-night', 'cat_0123abcd', 'Normal', ?, 'Amina Juma',
                   'Import Night', '2026-02-01', '21:00', 'Hamugembe, Bukoba', 5000, 0, 'valid', ?)""",
                (f"RJ-TEST001-{seq:02d}", f"ticket-token-{seq:032d}", seq, TS),
            )
        conn.execute(
            "INSERT INTO webhook_events (id, type, livemode, received_at, processed, result, payload) "
            "VALUES ('evt_test1', 'payment.completed', 0, ?, 1, 'completed', '{}')",
            (TS,),
        )
        conn.execute(
            "INSERT INTO notifications (id, order_ref, channel, recipient, status, detail, created_at) "
            "VALUES (7, 'RJ-TEST001', 'email', 'amina@example.com', 'not_configured', 'test', ?)",
            (TS,),
        )
        if orphan:
            conn.execute(
                """INSERT INTO orders (ref, event_id, kind, source, status, customer_name, customer_phone, total_tzs,
                   value_tzs, access_token, created_at, updated_at)
                   VALUES ('RJ-ORPHAN1', 'missing-event', 'paid', 'online', 'pending', 'Orphan Case', '255740000009',
                   5000, 5000, 'orphan-token-123456', ?, ?)""",
                (TS, TS),
            )
        if unknown:
            conn.execute("CREATE TABLE mystery_note (x TEXT)")
            conn.execute("INSERT INTO mystery_note (x) VALUES ('do not import me')")
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()


def run_import_main(argv, env):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = import_sqlite.main(argv, env)
    return rc, out.getvalue(), err.getvalue()


def count_rows(uri, table):
    with psycopg.connect(uri, row_factory=dict_row, prepare_threshold=None) as conn:
        return conn.execute(f'SELECT COUNT(*) AS n FROM "{table}"').fetchone()["n"]


def fetch_one(uri, sql, params=()):
    with psycopg.connect(uri, row_factory=dict_row, prepare_threshold=None) as conn:
        return conn.execute(sql, params).fetchone()


@unittest.skipUnless(pgserver is not None and psycopg is not None, "pgserver/psycopg not installed (run under the pgvenv Python)")
class PgToolsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="rio-pg-tools-"))
        try:
            cls.server = pgserver.get_server(cls.tmp / "pgdata", cleanup_mode="stop")
        except Exception as exc:  # pragma: no cover - environment dependent
            raise unittest.SkipTest(f"local pgserver could not start: {type(exc).__name__}: {exc}")
        cls.default_uri = cls.server.get_uri()
        cls._db_seq = 0
        cls.fixture = cls.tmp / "fixture.sqlite3"
        make_fixture(cls.fixture)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.server.cleanup()
        except Exception:
            pass

    @classmethod
    def fresh_db(cls, prefix):
        cls._db_seq += 1
        name = f"{prefix}_{cls._db_seq}"
        with psycopg.connect(cls.default_uri, autocommit=True, prepare_threshold=None) as conn:
            conn.execute(f"CREATE DATABASE {name}")
        return cls.server.get_uri(database=name)

    def cli_env(self, uri):
        env = os.environ.copy()
        env.pop("DATABASE_URL_UNPOOLED", None)
        env["DATABASE_URL"] = uri
        return env

    def run_cli(self, args, env):
        return subprocess.run(
            [sys.executable, "-m", "server.migrate", *args],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120,
        )

    # -- migrate CLI ---------------------------------------------------------
    def test_01_migrate_cli_check_apply_and_idempotent(self):
        uri = self.fresh_db("tools_cli")
        env = self.cli_env(uri)
        proc = self.run_cli(["--check"], env)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("0001_initial", proc.stdout)
        self.assertNotIn(uri, proc.stdout + proc.stderr)
        self.assertNotIn("postgresql://", proc.stdout + proc.stderr)

        proc = self.run_cli([], env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("Applied migrations: 0001_initial", proc.stdout)

        proc = self.run_cli(["--check"], env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("up to date", proc.stdout)

        proc = subprocess.run(
            [sys.executable, str(ROOT / "server" / "migrate.py"), "--check"],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_02_migrate_checksum_tamper_detected(self):
        uri = self.fresh_db("tools_tamper")
        db.migrate_postgres(uri)
        with psycopg.connect(uri, autocommit=True, prepare_threshold=None) as conn:
            conn.execute("UPDATE schema_migrations SET checksum = 'bogus' WHERE version = '0001_initial'")
        with self.assertRaises(db.MigrationError):
            db.pending_migrations(uri)
        proc = self.run_cli(["--check"], self.cli_env(uri))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("Checksum mismatch", proc.stdout + proc.stderr)

    # -- importer ------------------------------------------------------------
    def test_03_import_dry_run_then_real_preserves_data_and_sequences(self):
        uri = self.fresh_db("tools_import")
        db.migrate_postgres(uri)
        env = self.cli_env(uri)
        before_hash = _hash_files(self.fixture)

        rc, out, err = run_import_main(["--source", str(self.fixture), "--dry-run"], env)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("orders: source=1", out)
        self.assertEqual(count_rows(uri, "orders"), 0, "dry-run wrote rows")

        rc, out, err = run_import_main(["--source", str(self.fixture)], env)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(_hash_files(self.fixture), before_hash, "source SQLite file was modified")

        self.assertEqual(count_rows(uri, "events"), 1)
        self.assertEqual(count_rows(uri, "ticket_categories"), 1)
        self.assertEqual(count_rows(uri, "orders"), 1)
        self.assertEqual(count_rows(uri, "order_items"), 1)
        self.assertEqual(count_rows(uri, "payments"), 1)
        self.assertEqual(count_rows(uri, "tickets"), 2)
        self.assertEqual(count_rows(uri, "admins"), 1)
        self.assertEqual(count_rows(uri, "admin_sessions"), 1)
        self.assertEqual(count_rows(uri, "settings"), 1)
        self.assertEqual(count_rows(uri, "webhook_events"), 1)
        self.assertEqual(count_rows(uri, "notifications"), 1)

        ev = fetch_one(uri, "SELECT title, status FROM events WHERE id = 'pg-import-night'")
        self.assertEqual(ev["title"], "Import Night")
        order = fetch_one(
            uri,
            "SELECT o.total_tzs, o.value_tzs, p.reference, p.status AS pay_status FROM orders o "
            "JOIN payments p ON p.order_ref = o.ref WHERE o.ref = 'RJ-TEST001'",
        )
        self.assertEqual((order["total_tzs"], order["value_tzs"], order["reference"], order["pay_status"]),
                         (10000, 10000, "pay_ref_001", "completed"))
        joined = fetch_one(uri, "SELECT COUNT(*) AS n FROM tickets t JOIN orders o ON t.order_ref = o.ref WHERE o.ref = 'RJ-TEST001'")
        self.assertEqual(joined["n"], 2)
        admin = fetch_one(uri, "SELECT id, email FROM admins")
        self.assertEqual((admin["id"], admin["email"]), (41, "rio@gmail.com"))

        # Identity sequences continue after imported maxima.
        with psycopg.connect(uri, row_factory=dict_row, prepare_threshold=None) as conn:
            new_admin = conn.execute(
                "INSERT INTO admins (email, password_hash, created_at, updated_at) VALUES ('second@example.com', 'x$y', %s, %s) RETURNING id",
                (TS, TS),
            ).fetchone()
            self.assertEqual(new_admin["id"], 42)
            new_item = conn.execute(
                "INSERT INTO order_items (order_id, category_id, category_name, unit_price_tzs, qty, line_total_tzs) "
                "VALUES ('RJ-TEST001', 'cat_0123abcd', 'Normal', 5000, 1, 5000) RETURNING id"
            ).fetchone()
            self.assertEqual(new_item["id"], 102)

    def test_04_import_refuses_nonempty_then_truncate_replaces(self):
        uri = self.fresh_db("tools_truncate")
        db.migrate_postgres(uri)
        env = self.cli_env(uri)
        rc, out, err = run_import_main(["--source", str(self.fixture)], env)
        self.assertEqual(rc, 0, out + err)

        rc, out, err = run_import_main(["--source", str(self.fixture)], env)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("not empty", out + err)
        self.assertEqual(count_rows(uri, "orders"), 1, "refused import changed data")

        rc, out, err = run_import_main(["--source", str(self.fixture), "--truncate"], env)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(count_rows(uri, "orders"), 1)
        self.assertEqual(count_rows(uri, "tickets"), 2, "truncate import duplicated/dropped tickets")

    def test_05_import_rejects_orphan_source_and_unknown_table(self):
        for label, kwargs, needle in (
            ("orphan", {"orphan": True}, "foreign_key_check"),
            ("unknown", {"unknown": True}, "unknown non-empty table"),
        ):
            with self.subTest(label=label):
                fixture = self.tmp / f"fixture_{label}.sqlite3"
                make_fixture(fixture, **kwargs)
                uri = self.fresh_db(f"tools_{label}")
                db.migrate_postgres(uri)
                rc, out, err = run_import_main(
                    ["--source", str(fixture)], self.cli_env(uri)
                )
                self.assertEqual(rc, 1, out + err)
                self.assertIn(needle, out + err)
                self.assertEqual(count_rows(uri, "orders"), 0, "rejected import wrote rows")

    def test_06_import_prefers_unpooled_env_and_never_prints_secrets(self):
        uri = self.fresh_db("tools_unpooled")
        db.migrate_postgres(uri)
        bogus = "postgresql://postgres:should-not-appear@127.0.0.1:1/nope"
        env = {"DATABASE_URL": bogus, "DATABASE_URL_UNPOOLED": uri}
        rc, out, err = run_import_main(["--source", str(self.fixture), "--dry-run"], env)
        self.assertEqual(rc, 0, out + err)
        combined = out + err
        self.assertNotIn("should-not-appear", combined)
        self.assertNotIn("127.0.0.1:1", combined)
        self.assertNotIn(uri, combined)

    def test_07_import_older_db_without_login_attempts_table(self):
        # Regression: pre-v2 SQLite databases have no login_attempts table;
        # its identity column must not block the import.
        fixture = self.tmp / "fixture_old.sqlite3"
        make_fixture(fixture)
        conn = sqlite3.connect(str(fixture))
        try:
            conn.execute("DROP TABLE login_attempts")
            conn.commit()
        finally:
            conn.close()
        uri = self.fresh_db("tools_old")
        db.migrate_postgres(uri)
        rc, out, err = run_import_main(["--source", str(fixture)], self.cli_env(uri))
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(count_rows(uri, "orders"), 1)
        self.assertEqual(count_rows(uri, "login_attempts"), 0)


class SqliteCliTests(unittest.TestCase):
    """Checks that need no PostgreSQL driver/server."""

    def test_migrate_sqlite_backend_note(self):
        env = os.environ.copy()
        env.pop("DATABASE_URL", None)
        env.pop("DATABASE_URL_UNPOOLED", None)
        proc = subprocess.run(
            [sys.executable, "-m", "server.migrate", "--check"],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("SQLite", proc.stdout)

    def test_import_requires_postgres_env(self):
        rc, out, err = run_import_main(["--source", "whatever.sqlite3"], {})
        self.assertEqual(rc, 2, out + err)
        self.assertIn("DATABASE_URL", err)


if __name__ == "__main__":
    unittest.main()
