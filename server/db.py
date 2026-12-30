"""Storage layer for the Rio de Janeiro ticketing server.

Two backends share one interface:

* **SQLite** (local development / single-process hosting) — one WAL-mode file.
  ``BEGIN IMMEDIATE`` write transactions serialise writers, so two customers
  racing for the last ticket cannot both succeed.
* **PostgreSQL** (production, e.g. Neon) — selected when ``DATABASE_URL`` is
  set. Uses ``psycopg`` 3 with a small connection pool (``psycopg_pool``),
  autocommit connections and explicit ``BEGIN``/``COMMIT`` blocks. Inventory
  correctness relies on ``SELECT ... FOR UPDATE`` row locks taken in a fixed
  order (event -> order -> ticket_categories by id) plus conditional UPDATEs.

The service layer writes one dialect of SQL: ``?`` placeholders and
``SELECT ... FOR UPDATE`` scope clauses.  ``SqliteConnection`` strips the
locking clauses (SQLite already serialises writers); ``PgConnection`` rewrites
``?`` to ``%s``.

Both backends store timestamps as UTC ISO-8601 TEXT ("YYYY-MM-DDTHH:MM:SSZ"),
which sort lexicographically, and flags as INTEGER 0/1.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

EAT = timezone(timedelta(hours=3))  # Africa/Dar_es_Salaam (no DST)

_UTC = timezone.utc

SERVER_DIR = Path(__file__).resolve().parent
MIGRATIONS_DIR = SERVER_DIR / "migrations"


class DatabaseError(RuntimeError):
    """Raised when the database is misconfigured or unreachable."""


class MigrationError(DatabaseError):
    """Raised when schema migrations are missing, pending or inconsistent."""


SCHEMA = """
CREATE TABLE IF NOT EXISTS admins (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS admin_sessions (
  token_hash TEXT PRIMARY KEY,
  admin_id INTEGER NOT NULL REFERENCES admins(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  description TEXT NOT NULL,
  poster TEXT NOT NULL DEFAULT '',
  poster_alt TEXT NOT NULL DEFAULT '',
  date TEXT NOT NULL DEFAULT '',
  start_time TEXT NOT NULL DEFAULT '',
  end_time TEXT NOT NULL DEFAULT '',
  venue TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL DEFAULT 'Event',
  status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published')),
  archive_as_past INTEGER NOT NULL DEFAULT 0,
  payment_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ticket_categories (
  id TEXT PRIMARY KEY,
  event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  price_tzs INTEGER NOT NULL CHECK (price_tzs >= 0),
  total_qty INTEGER NOT NULL CHECK (total_qty >= 0),
  sold INTEGER NOT NULL DEFAULT 0 CHECK (sold >= 0),
  reserved INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0),
  sales_close_date TEXT NOT NULL DEFAULT '',
  sort_order INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_categories_event ON ticket_categories(event_id, sort_order);

CREATE TABLE IF NOT EXISTS orders (
  ref TEXT PRIMARY KEY,
  event_id TEXT NOT NULL REFERENCES events(id),
  kind TEXT NOT NULL CHECK (kind IN ('paid', 'complimentary')),
  source TEXT NOT NULL DEFAULT 'online' CHECK (source IN ('online', 'admin')),
  status TEXT NOT NULL CHECK (status IN ('pending', 'processing', 'completed', 'failed', 'cancelled', 'expired', 'reversed')),
  customer_name TEXT NOT NULL,
  customer_phone TEXT NOT NULL,
  customer_email TEXT NOT NULL DEFAULT '',
  total_tzs INTEGER NOT NULL DEFAULT 0,
  value_tzs INTEGER NOT NULL DEFAULT 0,
  currency TEXT NOT NULL DEFAULT 'TZS',
  access_token TEXT NOT NULL,
  checkout_key TEXT UNIQUE,
  payment_reference TEXT,
  payment_phone TEXT,
  network_hint TEXT NOT NULL DEFAULT '',
  hold_expires_at TEXT,
  stock_held INTEGER NOT NULL DEFAULT 0 CHECK (stock_held IN (0, 1)),
  is_test INTEGER NOT NULL DEFAULT 0 CHECK (is_test IN (0, 1)),
  failure_code TEXT,
  failure_reason TEXT,
  stock_exception TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  completed_at TEXT,
  cancelled_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_payment_ref ON orders(payment_reference) WHERE payment_reference IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_orders_created ON orders(created_at);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);

CREATE TABLE IF NOT EXISTS order_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  order_id TEXT NOT NULL REFERENCES orders(ref) ON DELETE CASCADE,
  category_id TEXT NOT NULL REFERENCES ticket_categories(id),
  category_name TEXT NOT NULL,
  unit_price_tzs INTEGER NOT NULL CHECK (unit_price_tzs >= 0),
  qty INTEGER NOT NULL CHECK (qty > 0),
  line_total_tzs INTEGER NOT NULL CHECK (line_total_tzs >= 0)
);
CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items(order_id);
CREATE INDEX IF NOT EXISTS idx_order_items_category ON order_items(category_id);

CREATE TABLE IF NOT EXISTS payments (
  reference TEXT PRIMARY KEY,
  order_ref TEXT NOT NULL UNIQUE REFERENCES orders(ref) ON DELETE CASCADE,
  provider TEXT NOT NULL DEFAULT 'snippe',
  method TEXT NOT NULL DEFAULT 'mobile_money',
  amount_tzs INTEGER NOT NULL CHECK (amount_tzs >= 0),
  currency TEXT NOT NULL DEFAULT 'TZS',
  status TEXT NOT NULL CHECK (status IN ('pending', 'processing', 'completed', 'failed', 'cancelled', 'expired', 'reversed')),
  phone TEXT NOT NULL,
  network_hint TEXT NOT NULL DEFAULT '',
  livemode INTEGER,
  is_test INTEGER NOT NULL DEFAULT 0 CHECK (is_test IN (0, 1)),
  channel_provider TEXT,
  idempotency_key TEXT NOT NULL UNIQUE,
  request_hash TEXT NOT NULL DEFAULT '',
  expires_at TEXT,
  last_checked_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  completed_at TEXT,
  failure_code TEXT,
  failure_reason TEXT,
  raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS tickets (
  id TEXT PRIMARY KEY,
  token TEXT NOT NULL UNIQUE,
  order_ref TEXT NOT NULL REFERENCES orders(ref) ON DELETE CASCADE,
  event_id TEXT NOT NULL,
  category_id TEXT NOT NULL,
  category_name TEXT NOT NULL,
  seq INTEGER NOT NULL,
  customer_name TEXT NOT NULL,
  event_title TEXT NOT NULL,
  event_date TEXT NOT NULL DEFAULT '',
  event_start_time TEXT NOT NULL DEFAULT '',
  event_venue TEXT NOT NULL DEFAULT '',
  price_tzs INTEGER NOT NULL DEFAULT 0,
  complimentary INTEGER NOT NULL DEFAULT 0 CHECK (complimentary IN (0, 1)),
  is_test INTEGER NOT NULL DEFAULT 0 CHECK (is_test IN (0, 1)),
  status TEXT NOT NULL DEFAULT 'valid' CHECK (status IN ('valid', 'used', 'cancelled')),
  issued_at TEXT NOT NULL,
  used_at TEXT,
  used_by TEXT,
  cancelled_at TEXT,
  cancel_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_tickets_order ON tickets(order_ref);
CREATE INDEX IF NOT EXISTS idx_tickets_event ON tickets(event_id);

CREATE TABLE IF NOT EXISTS webhook_events (
  id TEXT PRIMARY KEY,
  type TEXT NOT NULL,
  livemode INTEGER,
  received_at TEXT NOT NULL,
  processed INTEGER NOT NULL DEFAULT 0,
  result TEXT,
  payload TEXT NOT NULL
);

-- Outbox for future email / WhatsApp delivery integrations. Nothing is sent
-- by this server; rows are created as 'not_configured' for auditability.
CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  order_ref TEXT NOT NULL REFERENCES orders(ref) ON DELETE CASCADE,
  channel TEXT NOT NULL,
  recipient TEXT NOT NULL,
  status TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_notifications_order ON notifications(order_ref);

-- Failed admin sign-in attempts (DB-backed so the limit also holds across
-- serverless instances).
CREATE TABLE IF NOT EXISTS login_attempts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ip TEXT NOT NULL,
  attempted_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_login_attempts_ip ON login_attempts(ip, attempted_at);
"""

SQLITE_SCHEMA_VERSION = 3

# Tables in foreign-key order (parents first). Used by the SQLite importer,
# the PostgreSQL migrator's validators and tests.
TABLES_IN_FK_ORDER = [
    "admins",
    "admin_sessions",
    "settings",
    "events",
    "ticket_categories",
    "orders",
    "order_items",
    "payments",
    "tickets",
    "webhook_events",
    "notifications",
]
ALL_TABLES = TABLES_IN_FK_ORDER + ["login_attempts"]
IDENTITY_TABLES = {"admins": "id", "order_items": "id", "notifications": "id", "login_attempts": "id"}

_PG_PREFIXES = ("postgres://", "postgresql://")
_FOR_LOCK_RE = re.compile(r"\s+FOR\s+(?:UPDATE|NO\s+KEY\s+UPDATE|SHARE|KEY\s+SHARE)(?:\s+OF\s+[A-Za-z_][A-Za-z0-9_]*)?", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Target resolution helpers
# ---------------------------------------------------------------------------
def is_postgres_target(target: Any) -> bool:
    """True when ``target`` is a PostgreSQL DSN or a Config with DATABASE_URL."""
    if target is None:
        return False
    if hasattr(target, "database_url"):
        return bool(getattr(target, "database_url"))
    return isinstance(target, str) and target.startswith(_PG_PREFIXES)


def _dsn_for(target: Any, *, migration: bool = False) -> str:
    if hasattr(target, "database_url"):
        if migration:
            return str(getattr(target, "database_url_unpooled", "") or getattr(target, "database_url", ""))
        return str(getattr(target, "database_url", ""))
    return str(target)


# ---------------------------------------------------------------------------
# SQLite backend
# ---------------------------------------------------------------------------
def connect(db_path) -> sqlite3.Connection:
    """Open a connection with explicit transaction control and a busy timeout."""
    conn = sqlite3.connect(str(db_path), timeout=20.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 20000")
    return conn


class SqliteConnection:
    """Thin wrapper that lets PostgreSQL-style locking clauses parse on SQLite.

    SQLite serialises writers with ``BEGIN IMMEDIATE`` so row-level ``FOR
    UPDATE`` / ``FOR SHARE`` clauses are redundant; they are stripped here.
    """

    dialect = "sqlite"

    def __init__(self, raw: sqlite3.Connection):
        self.raw = raw

    def execute(self, sql: str, params: Iterable[Any] | None = None):
        text = _FOR_LOCK_RE.sub("", sql)
        if params is None:
            return self.raw.execute(text)
        return self.raw.execute(text, tuple(params))

    def __getattr__(self, name):
        return getattr(self.raw, name)


def init_db(db_path) -> None:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.executescript(SCHEMA)
        # Additive columns for existing databases (3 adds is_test isolation flags).
        for table in ("orders", "payments", "tickets"):
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
            if "is_test" not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN is_test INTEGER NOT NULL DEFAULT 0 CHECK (is_test IN (0, 1))")
        # Schema version hook (2 adds login_attempts; 3 adds is_test; additive only).
        conn.execute(f"PRAGMA user_version = {SQLITE_SCHEMA_VERSION}")
    finally:
        conn.close()


@contextmanager
def _sqlite_write_tx(conn: SqliteConnection):
    """Serialised write transaction. Raises if the block raises (rollback)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    else:
        conn.execute("COMMIT")


@contextmanager
def _sqlite_open(db_path):
    conn = SqliteConnection(connect(db_path))
    try:
        yield conn
    finally:
        conn.raw.close()


# ---------------------------------------------------------------------------
# PostgreSQL backend (psycopg 3 + psycopg_pool)
# ---------------------------------------------------------------------------
_PG_POOLS: dict[str, Any] = {}
_PG_POOL_LOCK = threading.Lock()


def _import_psycopg():
    try:
        import psycopg  # noqa: F401
        from psycopg.rows import dict_row  # noqa: F401
        from psycopg_pool import ConnectionPool  # noqa: F401
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise DatabaseError(
            "DATABASE_URL is set but the PostgreSQL driver is not installed. "
            "Install it with: pip install \"psycopg[binary,pool]==3.3.11\""
        ) from exc
    return psycopg, dict_row, ConnectionPool


def _pool_max_size() -> int:
    raw = str(__import__("os").environ.get("RIO_PG_POOL_MAX", "") or "").strip()
    try:
        value = int(raw)
    except ValueError:
        return 4
    return max(1, min(value, 20))


def _get_pool(dsn: str):
    psycopg, dict_row, ConnectionPool = _import_psycopg()
    key = hashlib.sha256(dsn.encode("utf-8")).hexdigest()[:20]
    pool = _PG_POOLS.get(key)
    if pool is not None:
        return pool
    with _PG_POOL_LOCK:
        pool = _PG_POOLS.get(key)
        if pool is None:
            if not dsn.startswith(_PG_PREFIXES):
                raise DatabaseError("DATABASE_URL must start with postgres:// or postgresql://")
            pool = ConnectionPool(
                conninfo=dsn,
                min_size=0,
                max_size=_pool_max_size(),
                timeout=20.0,
                open=True,
                name="rio-pg",
                # autocommit: transactions are explicit (BEGIN/COMMIT) so the
                # same write_tx code path works for both backends.
                # prepare_threshold=None: no server-side prepared statements,
                # required for PgBouncer/Neon pooler transaction mode.
                kwargs={
                    "autocommit": True,
                    "row_factory": dict_row,
                    "prepare_threshold": None,
                    "connect_timeout": 15,
                },
            )
            _PG_POOLS[key] = pool
    return pool


def _pg_sql(sql: str, params) -> str:
    if params is None:
        return sql
    # psycopg uses %s placeholders and treats a lone % as a format marker when
    # parameters are passed, so escape literal percent signs first.
    return sql.replace("%", "%%").replace("?", "%s")


class PgConnection:
    """Adapter giving a pooled psycopg connection the sqlite-style API."""

    dialect = "postgresql"

    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql: str, params: Iterable[Any] | None = None):
        cur = self.raw.cursor()
        if params is None:
            cur.execute(sql)
        else:
            cur.execute(_pg_sql(sql, params), tuple(params))
        return cur

    def __getattr__(self, name):
        return getattr(self.raw, name)


@contextmanager
def _pg_write_tx(conn: PgConnection):
    raw = conn.raw
    raw.execute("BEGIN")
    try:
        yield conn
    except BaseException:
        try:
            raw.execute("ROLLBACK")
        except Exception:
            pass
        raise
    else:
        try:
            raw.execute("COMMIT")
        except BaseException:
            try:
                raw.execute("ROLLBACK")
            except Exception:
                pass
            raise


@contextmanager
def _pg_open(dsn: str):
    pool = _get_pool(dsn)
    with pool.connection(timeout=20.0) as raw:
        conn = PgConnection(raw)
        try:
            yield conn
        except BaseException:
            # If a caller crashed in the middle of an explicit transaction,
            # make sure the connection goes back to the pool idle.
            try:
                if raw.info.transaction_status != 0:  # 0 == IDLE
                    raw.execute("ROLLBACK")
            except Exception:
                pass
            raise


def _connect_admin(dsn: str):
    """Direct (non-pooled) autocommit connection for migrations and import."""
    psycopg, _, _ = _import_psycopg()
    if not dsn or not dsn.startswith(_PG_PREFIXES):
        raise DatabaseError("A PostgreSQL connection string is required.")
    return psycopg.connect(dsn, autocommit=True, prepare_threshold=None, connect_timeout=20)


def connect_admin(dsn: str):
    """Public wrapper for direct (non-pooled) connections (migrate/import CLIs)."""
    return _connect_admin(dsn)


# ---------------------------------------------------------------------------
# Migrations (PostgreSQL)
# ---------------------------------------------------------------------------
def _checksum(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def migration_files(migrations_dir=None) -> list[tuple[str, Path]]:
    directory = Path(migrations_dir or MIGRATIONS_DIR)
    files = sorted(p for p in directory.glob("*.sql") if p.is_file())
    return [(p.stem, p) for p in files]


def _read_migrations(migrations_dir=None) -> list[tuple[str, str, str]]:
    out = []
    for version, path in migration_files(migrations_dir):
        sql = path.read_text(encoding="utf-8")
        out.append((version, sql, _checksum(sql)))
    return out


def _applied_migrations(raw) -> dict[str, str]:
    row = raw.execute("SELECT to_regclass('public.schema_migrations') IS NOT NULL AS present").fetchone()
    present = row["present"] if isinstance(row, dict) else row[0]
    if not present:
        return {}
    rows = raw.execute("SELECT version, checksum FROM schema_migrations ORDER BY version").fetchall()
    out = {}
    for r in rows:
        out[r["version"] if isinstance(r, dict) else r[0]] = r["checksum"] if isinstance(r, dict) else r[1]
    return out


def pending_migrations(dsn: str, migrations_dir=None) -> list[str]:
    """Versions on disk that are not applied yet (also validates checksums)."""
    files = _read_migrations(migrations_dir)
    raw = _connect_admin(dsn)
    try:
        applied = _applied_migrations(raw)
    finally:
        raw.close()
    unknown = sorted(set(applied) - {v for v, _, _ in files})
    if unknown:
        raise MigrationError("Database has migrations that are not in this checkout: " + ", ".join(unknown))
    pending = []
    for version, _, checksum in files:
        if version in applied:
            if applied[version] != checksum:
                raise MigrationError(f"Checksum mismatch for applied migration {version}; the file was edited after it was applied.")
            continue
        pending.append(version)
    return pending


def migrate_postgres(dsn: str, migrations_dir=None) -> dict:
    """Apply pending migrations in one transaction under an advisory lock.

    Safe to run concurrently from several instances: the second runner waits
    on the lock and then sees the migrations as already applied.
    """
    files = _read_migrations(migrations_dir)
    if not files:
        raise MigrationError("No migration files found in " + str(migrations_dir or MIGRATIONS_DIR))
    raw = _connect_admin(dsn)
    applied_now: list[str] = []
    already: list[str] = []
    try:
        raw.execute("BEGIN")
        try:
            raw.execute("SELECT pg_advisory_xact_lock(hashtext('rio_schema_migrations'))")
            raw.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL, checksum TEXT NOT NULL)"
            )
            rows = raw.execute("SELECT version, checksum FROM schema_migrations ORDER BY version").fetchall()
            applied = {r[0]: r[1] for r in rows}
            known = {v for v, _, _ in files}
            unknown = sorted(set(applied) - known)
            if unknown:
                raise MigrationError("Database has migrations that are not in this checkout: " + ", ".join(unknown))
            for version, _, checksum in files:
                if version in applied:
                    if applied[version] != checksum:
                        raise MigrationError(
                            f"Checksum mismatch for applied migration {version}; the file was edited after it was applied."
                        )
                    already.append(version)
            for version, sql, checksum in files:
                if version in applied:
                    continue
                raw.execute(sql)  # multiple statements, no parameters -> simple protocol
                raw.execute(
                    "INSERT INTO schema_migrations (version, applied_at, checksum) VALUES (%s, %s, %s)",
                    (version, now_iso(), checksum),
                )
                applied_now.append(version)
            raw.execute("COMMIT")
        except BaseException:
            try:
                raw.execute("ROLLBACK")
            except Exception:
                pass
            raise
    finally:
        raw.close()
    return {"applied": applied_now, "already": already}


# ---------------------------------------------------------------------------
# Public facade used by the service and HTTP layers
# ---------------------------------------------------------------------------
@contextmanager
def open_db(target: Any):
    """Open a connection for ``target`` (Config, SQLite path or PostgreSQL DSN)."""
    if is_postgres_target(target):
        with _pg_open(_dsn_for(target)) as conn:
            yield conn
    else:
        path = getattr(target, "db_path", target)
        with _sqlite_open(path) as conn:
            yield conn


@contextmanager
def write_tx(conn):
    """Write transaction. Raises (and rolls back) if the block raises."""
    if isinstance(conn, PgConnection):
        with _pg_write_tx(conn) as c:
            yield c
    else:
        with _sqlite_write_tx(conn) as c:
            yield c


def xact_lock(conn, name: str) -> None:
    """Transaction-scoped advisory lock on PostgreSQL; no-op on SQLite."""
    if isinstance(conn, PgConnection):
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (name,))


def init_database(cfg) -> None:
    """Prepare the configured database (create SQLite schema / migrate PG)."""
    if is_postgres_target(cfg):
        dsn = _dsn_for(cfg, migration=True)
        if getattr(cfg, "auto_migrate", True):
            migrate_postgres(dsn)
        else:
            pending = pending_migrations(dsn)
            if pending:
                raise MigrationError(
                    "Pending database migrations: " + ", ".join(pending) + ". Run `python -m server.migrate` first."
                )
    else:
        init_db(cfg.db_path)


def describe_target(target: Any) -> str:
    """Human-readable backend description that never reveals credentials."""
    if is_postgres_target(target):
        return "PostgreSQL"
    return "SQLite"


def close_pools() -> None:
    """Close pooled connections (tests / graceful shutdown)."""
    with _PG_POOL_LOCK:
        pools = list(_PG_POOLS.values())
        _PG_POOLS.clear()
    for pool in pools:
        try:
            pool.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------
def now_dt() -> datetime:
    return datetime.now(_UTC)


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_UTC)
    return dt.astimezone(_UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_iso() -> str:
    return to_iso(now_dt())


def iso_after(seconds: float, base: datetime | None = None) -> str:
    return to_iso((base or now_dt()) + timedelta(seconds=float(seconds)))


def parse_iso(value) -> datetime | None:
    """Parse ISO-8601 timestamps (with Z, offsets, or fractional seconds)."""
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    # Python accepts at most 6 fractional digits; trim longer fractions.
    if "." in text:
        head, _, tail = text.partition(".")
        frac = ""
        rest = ""
        for i, ch in enumerate(tail):
            if ch.isdigit():
                frac += ch
            else:
                rest = tail[i:]
                break
        text = head + ("." + frac[:6] if frac else "") + rest
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_UTC)
    return dt.astimezone(_UTC)


def today_eat() -> str:
    """Current calendar date in Tanzania (Africa/Dar_es_Salaam, UTC+3)."""
    return datetime.now(EAT).strftime("%Y-%m-%d")


def valid_date(value) -> bool:
    if not isinstance(value, str) or len(value) != 10:
        return False
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def valid_time(value) -> bool:
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
        return False
    try:
        datetime.strptime(value, "%H:%M")
    except ValueError:
        return False
    return True
