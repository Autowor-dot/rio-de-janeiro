"""Local development launcher: Rio de Janeiro server + local Snippe-compatible mock.

For trying the booking flow on your own machine WITHOUT a real Snippe account and
WITHOUT taking real money. It starts:

* ``server/mock_snippe.py`` on 127.0.0.1:8099 (fake Snippe API + signed webhooks),
* the real ``server/app.py`` on 127.0.0.1:8080 (or RIO_PORT) with SNIPPE_BASE_URL
  pointed at the mock, SNIPPE_MODE=sandbox and PUBLIC_BASE_URL=http://127.0.0.1:<port>.

Usage (from the project root):

    python server/dev_mock.py

Environment:
    RIO_PORT / RIO_HOST   where the site listens (default 127.0.0.1:8080)
    DEV_MOCK_PORT         where the mock Snippe listens (default 127.0.0.1:8099)
    RIO_DB_PATH           SQLite file (default server/data/rio-dev.sqlite3)
    ADMIN_EMAIL / ADMIN_PASSWORD
                          admin login. If unset, a random local password is generated
                          and printed once; set them yourself for a stable login.

This is a development tool only. It must never be used to serve real customers:
its "Snippe" is a local fake and no real payment can be taken.
"""
from __future__ import annotations

import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.mock_snippe import MockSnippe  # noqa: E402


def main() -> int:
    host = (os.environ.get("RIO_HOST") or "127.0.0.1").strip()
    port = (os.environ.get("RIO_PORT") or "8080").strip()
    if host != "127.0.0.1":
        print("dev_mock.py only binds to 127.0.0.1 so the fake payment API is never exposed.", file=sys.stderr)
        return 2
    mock_host = "127.0.0.1"
    mock_port = int((os.environ.get("DEV_MOCK_PORT") or "8099").strip())
    api_key = "snp_test_local_dev_mock_key"
    webhook_secret = "whsec_local_dev_mock_secret"
    mock = MockSnippe(api_key=api_key, webhook_secret=webhook_secret, host=mock_host, port=mock_port).start()

    env = os.environ.copy()
    env.update({
        "RIO_HOST": host,
        "RIO_PORT": port,
        "RIO_DB_PATH": env.get("RIO_DB_PATH") or str(ROOT / "server" / "data" / "rio-dev.sqlite3"),
        "SNIPPE_API_KEY": api_key,
        "SNIPPE_WEBHOOK_SECRET": webhook_secret,
        "SNIPPE_BASE_URL": mock.base_url,
        "SNIPPE_MODE": "sandbox",
        "PUBLIC_BASE_URL": f"http://{host}:{port}",
    })
    generated = ""
    if not env.get("ADMIN_EMAIL"):
        env["ADMIN_EMAIL"] = "admin@localhost.test"
    if not env.get("ADMIN_PASSWORD"):
        generated = secrets.token_urlsafe(9)
        env["ADMIN_PASSWORD"] = generated

    print("[dev] LOCAL MOCK ONLY — no real Snippe account is contacted and no real money moves.", flush=True)
    print(f"[dev] mock Snippe: {mock.base_url}   site: http://{host}:{port}/", flush=True)
    print(f"[dev] admin login: {env['ADMIN_EMAIL']} / {env['ADMIN_PASSWORD']}" + ("  (generated for this run)" if generated else ""), flush=True)
    if generated:
        print("[dev] set ADMIN_EMAIL and ADMIN_PASSWORD to choose your own login.", flush=True)
    print("[dev] sandbox phone endings: 0 = insufficient balance, 1 = no answer/expires, 2 = cancelled, 3-9 = paid.", flush=True)
    print("[dev] press Ctrl+C to stop.", flush=True)
    proc = subprocess.Popen([sys.executable, str(ROOT / "server" / "app.py")], cwd=str(ROOT), env=env)
    try:
        return proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except Exception:
            proc.kill()
        return 0
    finally:
        try:
            mock.stop()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
