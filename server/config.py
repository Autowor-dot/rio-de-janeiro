"""Configuration for the Rio de Janeiro ticketing server.

Everything security-sensitive (Snippe keys, webhook signing secret, admin
credentials) is read from environment variables only. Nothing in this file
contains a real credential or merchant detail.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent
ROOT_DIR = SERVER_DIR.parent
DEFAULT_DB_PATH = SERVER_DIR / "data" / "rio.sqlite3"
DEFAULT_SNIPPE_BASE = "https://api.snippe.sh"


class ConfigError(RuntimeError):
    """Raised when an environment variable is present but invalid."""


def _env(env, name, default=""):
    value = env.get(name)
    if value is None:
        return default
    return str(value).strip()


def _int_env(env, name, default, minimum=0, maximum=10_000_000):
    raw = _env(env, name, "")
    if raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer (got {raw!r}).") from exc
    if value < minimum or value > maximum:
        raise ConfigError(f"{name} must be between {minimum} and {maximum} (got {value}).")
    return value


def _bool_env(env, name, default=False):
    raw = _env(env, name, "").lower()
    if raw == "":
        return default
    return raw in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Config:
    root_dir: Path
    db_path: Path
    host: str
    port: int
    snippe_api_key: str
    snippe_webhook_secret: str
    snippe_base_url: str
    snippe_mode: str  # "sandbox" | "live" | "unconfigured"
    public_base_url: str
    admin_email: str
    admin_password: str
    payment_ttl_seconds: int
    reservation_grace_seconds: int
    expiry_grace_seconds: int
    cleanup_interval_seconds: int
    snippe_timeout_seconds: int
    trust_proxy: bool
    # PostgreSQL (Neon) — when database_url is set the SQLite file is ignored.
    database_url: str = field(default="", repr=False)
    database_url_unpooled: str = field(default="", repr=False)
    cron_secret: str = field(default="", repr=False)
    auto_migrate: bool = True

    # ---- derived helpers -------------------------------------------------
    @property
    def uses_postgres(self) -> bool:
        return bool(self.database_url)

    @property
    def backend(self) -> str:
        return "postgresql" if self.database_url else "sqlite"

    @property
    def migration_dsn(self) -> str:
        """Direct (unpooled) connection for migrations/import; never logged."""
        return self.database_url_unpooled or self.database_url

    @property
    def payments_enabled(self) -> bool:
        return bool(self.snippe_api_key) and self.snippe_mode in ("sandbox", "live")

    @property
    def test_checkout_enabled(self) -> bool:
        """Demonstration ticketing is available only while real payments are off.

        Test orders live in the same tables with is_test=1, never touch
        genuine inventory counters or revenue, and are disabled the moment
        Snippe keys are configured (the real checkout takes over).
        """
        return not self.payments_enabled

    @property
    def webhook_enabled(self) -> bool:
        return bool(self.snippe_webhook_secret)

    @property
    def livemode(self) -> bool:
        """True only for a live key. Sandbox/test keys can never be live."""
        return self.snippe_mode == "live"

    @property
    def webhook_url(self) -> str:
        if not self.public_base_url:
            return ""
        return self.public_base_url + "/webhooks/snippe"

    @property
    def hold_seconds(self) -> int:
        """How long stock is held for an unpaid order."""
        return self.payment_ttl_seconds + self.reservation_grace_seconds


def load_config(env=None) -> Config:
    env = os.environ if env is None else env

    api_key = _env(env, "SNIPPE_API_KEY")
    forced_mode = _env(env, "SNIPPE_MODE").lower()
    if forced_mode not in ("", "sandbox", "live"):
        raise ConfigError("SNIPPE_MODE must be 'sandbox' or 'live' when set.")

    # The key prefix is the primary signal. A test key (snp_test_) is ALWAYS
    # treated as sandbox even if SNIPPE_MODE=live was set by mistake, so that
    # sandbox payments can never be counted as real money.
    if api_key.startswith("snp_test_"):
        mode = "sandbox"
    elif api_key.startswith("snp_"):
        mode = "sandbox" if forced_mode == "sandbox" else "live"
    elif api_key:
        mode = "sandbox" if forced_mode != "live" else "live"
    else:
        mode = "unconfigured"

    base = _env(env, "SNIPPE_BASE_URL").rstrip("/") or DEFAULT_SNIPPE_BASE
    if not (base.startswith("https://") or base.startswith("http://")):
        raise ConfigError("SNIPPE_BASE_URL must start with https:// or http://")

    public_base = _env(env, "PUBLIC_BASE_URL").rstrip("/")
    if public_base and not (public_base.startswith("https://") or public_base.startswith("http://")):
        raise ConfigError("PUBLIC_BASE_URL must be a full URL such as https://tickets.example.com")

    db_raw = _env(env, "RIO_DB_PATH")
    db_path = Path(db_raw) if db_raw else DEFAULT_DB_PATH
    if not db_path.is_absolute():
        db_path = (ROOT_DIR / db_path).resolve()

    password = str(env.get("ADMIN_PASSWORD") or "")

    database_url = _env(env, "DATABASE_URL")
    database_url_unpooled = _env(env, "DATABASE_URL_UNPOOLED")
    for name, value in (("DATABASE_URL", database_url), ("DATABASE_URL_UNPOOLED", database_url_unpooled)):
        if value and not (value.startswith("postgres://") or value.startswith("postgresql://")):
            raise ConfigError(f"{name} must be a PostgreSQL connection string (postgres:// or postgresql://).")
    if database_url_unpooled and not database_url:
        # Allow running with only the direct URL (e.g. migrations/tests).
        database_url = database_url_unpooled

    # On Vercel the app sits behind the platform proxy: trust its forwarded
    # headers by default (overridable with RIO_TRUST_PROXY=0).
    default_trust_proxy = bool(_env(env, "VERCEL"))
    trust_proxy = _bool_env(env, "RIO_TRUST_PROXY", default_trust_proxy)

    return Config(
        root_dir=ROOT_DIR,
        db_path=db_path,
        host=_env(env, "RIO_HOST") or "127.0.0.1",
        port=_int_env(env, "RIO_PORT", 8080, minimum=1, maximum=65535),
        snippe_api_key=api_key,
        snippe_webhook_secret=str(env.get("SNIPPE_WEBHOOK_SECRET") or "").strip(),
        snippe_base_url=base,
        snippe_mode=mode,
        public_base_url=public_base,
        admin_email=_env(env, "ADMIN_EMAIL").lower(),
        admin_password=password,
        payment_ttl_seconds=_int_env(env, "PAYMENT_TTL_SECONDS", 600, minimum=5, maximum=86_400),
        reservation_grace_seconds=_int_env(env, "RESERVATION_GRACE_SECONDS", 120, minimum=0, maximum=86_400),
        expiry_grace_seconds=_int_env(env, "EXPIRY_GRACE_SECONDS", 60, minimum=0, maximum=86_400),
        cleanup_interval_seconds=_int_env(env, "CLEANUP_INTERVAL_SECONDS", 5, minimum=1, maximum=3600),
        snippe_timeout_seconds=_int_env(env, "SNIPPE_TIMEOUT_SECONDS", 20, minimum=2, maximum=120),
        trust_proxy=trust_proxy,
        database_url=database_url,
        database_url_unpooled=database_url_unpooled,
        cron_secret=str(env.get("CRON_SECRET") or "").strip(),
        # Auto-apply pending migrations on startup (advisory-locked, safe for
        # concurrent serverless cold starts). Set RIO_AUTO_MIGRATE=0 to require
        # an explicit `python -m server.migrate` instead.
        auto_migrate=_bool_env(env, "RIO_AUTO_MIGRATE", True),
    )
