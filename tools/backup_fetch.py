"""Hämtar en säkerhetskopia från din Command Center-instans (/api/export) och sparar den som fil.

Används av .github/workflows/backup.yml. Stdlib only. Token tas från miljön (aldrig från argument).

    ANALYST_URL=https://din-app.onrender.com ANALYST_ACCESS_TOKEN=... python3 tools/backup_fetch.py backup.json

Avslutar med kod != 0 om svaret inte är en giltig export (så att ett trasigt backup-jobb syns).
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

REQUIRED = ("positions", "trades", "instruments", "paper_account", "proposals", "plan_versions", "settings", "journal", "events")


def fetch(base: str, token: str, tries: int = 4, timeout: int = 120) -> dict:
    url = base.rstrip("/") + "/api/export"
    last = ""
    for i in range(tries):
        req = urllib.request.Request(url, headers={"Cookie": f"cc_token={token}", "X-Requested-With": "cc", "User-Agent": "cc-backup/1"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
            validate(data)
            return data
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code in (401, 403, 429):  # fel token/spärr: tjata inte
                break
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
            last = type(e).__name__
        time.sleep(15 * (i + 1))  # Render kan ligga i vila och behöva vakna
    raise SystemExit(f"Backup misslyckades ({last})")


def validate(d: dict) -> None:
    if not isinstance(d, dict) or d.get("app") != "trading-command-center":
        raise ValueError("inte en Command Center-export")
    t = d.get("tables")
    if not isinstance(t, dict) or any(k not in t or not isinstance(t[k], list) for k in REQUIRED):
        raise ValueError("exporten saknar tabeller")


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("användning: backup_fetch.py <utfil>", file=sys.stderr)
        return 2
    base, token = os.environ.get("ANALYST_URL", "").strip(), os.environ.get("ANALYST_ACCESS_TOKEN", "").strip()
    if not base.startswith(("http://", "https://")) or not token:
        print("ANALYST_URL och ANALYST_ACCESS_TOKEN måste vara satta", file=sys.stderr)
        return 2
    data = fetch(base, token)
    fd = os.open(argv[1], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    n = {k: len(v) for k, v in data["tables"].items()}
    print("Backup hämtad:", n)  # bara antal rader – aldrig innehåll
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
