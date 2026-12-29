"""PostgreSQL migration CLI for the Rio de Janeiro ticketing server.

Usage (from the project root):

    python -m server.migrate            # apply pending migrations
    python -m server.migrate --check    # report pending migrations only

The connection string comes from the environment only
(``DATABASE_URL_UNPOOLED`` preferred, else ``DATABASE_URL``); it is never
printed. Migrations live in ``server/migrations/*.sql`` and are applied by
``server.db.migrate_postgres`` in a single advisory-locked transaction, so
running this from several instances at once is safe. Exit codes: 0 = done /
nothing pending, 1 = pending (with ``--check``) or an error, 2 = not
configured for PostgreSQL.
"""
from __future__ import annotations

if __package__ in (None, ""):  # executed as `python server/migrate.py`
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from server import db
    from server.config import ConfigError, load_config
else:
    from . import db
    from .config import ConfigError, load_config

import argparse
import os
import re
import sys


def _safe_error(exc: BaseException, dsn: str) -> str:
    """Exception text with any connection-string material scrubbed out."""
    text = f"{type(exc).__name__}: {exc}"
    if dsn:
        text = text.replace(dsn, "<hidden>")
    text = re.sub(r"password\s*=\s*\S+", "password=<hidden>", text)
    text = re.sub(r"://[^/@\s]+@", "://<hidden>@", text)
    return text


def main(argv=None, environ=None) -> int:
    parser = argparse.ArgumentParser(prog="server.migrate", description="Apply Rio PostgreSQL schema migrations.")
    parser.add_argument("--check", "--dry-run", action="store_true", dest="check",
                        help="only report pending migrations; exit 1 if any are pending")
    args = parser.parse_args(argv)

    env = os.environ if environ is None else environ
    try:
        cfg = load_config(env)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    if not cfg.uses_postgres:
        print("Backend: SQLite. PostgreSQL migrations are not applicable (SQLite schema is created automatically).")
        return 0

    dsn = cfg.migration_dsn
    try:
        if args.check:
            pending = db.pending_migrations(dsn)
            if pending:
                print(f"Backend: PostgreSQL. Pending migrations: {', '.join(pending)}")
                print("Run `python -m server.migrate` to apply them.")
                return 1
            print("Backend: PostgreSQL. Database is up to date; no pending migrations.")
            return 0
        result = db.migrate_postgres(dsn)
    except db.DatabaseError as exc:
        print(f"Migration failed: {_safe_error(exc, dsn)}", file=sys.stderr)
        return 1
    except Exception as exc:  # connection failures etc. — never echo the DSN
        print(f"Migration failed: {_safe_error(exc, dsn)}", file=sys.stderr)
        return 1

    applied = result.get("applied", [])
    already = result.get("already", [])
    if applied:
        print(f"Backend: PostgreSQL. Applied migrations: {', '.join(applied)}")
    if already:
        print(f"Backend: PostgreSQL. Already applied: {', '.join(already)}")
    if not applied and not already:
        print("Backend: PostgreSQL. No migrations found to apply.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
