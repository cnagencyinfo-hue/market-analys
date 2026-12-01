"""Konfiguration: sökvägar, .env, riskinställningar."""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("ANALYST_DATA_DIR", ROOT / "data"))
DB_PATH = Path(os.environ.get("ANALYST_DB", DATA_DIR / "command_center.db"))
CONFIG_PATH = Path(os.environ.get("ANALYST_CONFIG", ROOT / "config.json"))
HOST = "127.0.0.1"  # lokalt läge binder aldrig mot något annat. Publikt läge (Render) styrs av is_public() i main()
FRIENDLY_HOST = "trading.localhost"  # Chrome/Firefox/Safari löser *.localhost till din egen dator – ingen domän behövs
PORT = int(os.environ.get("ANALYST_PORT", "8765"))


def is_public() -> bool:
    """Hostad (t.ex. Render): lyssnar på alla nätverkskort, kräver ANALYST_ACCESS_TOKEN och tillåtna värdnamn."""
    return bool(os.environ.get("RENDER") or os.environ.get("ANALYST_PUBLIC"))


def allowed_hosts() -> set[str]:
    extra = os.environ.get("ANALYST_ALLOWED_HOSTS", "").split(",")
    return {h.strip().lower() for h in [os.environ.get("RENDER_EXTERNAL_HOSTNAME", ""), *extra] if h.strip()}


def access_token() -> str | None:
    t = os.environ.get("ANALYST_ACCESS_TOKEN")
    return t.strip() if t and t.strip() else None


def _dotenv() -> dict:
    p = ROOT / ".env"
    out = {}
    if p.exists():
        for line in p.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


_ENV = _dotenv()


def env(key: str, default: str | None = None) -> str | None:
    return os.environ.get(key) or _ENV.get(key) or default


def load_config() -> dict:
    cfg = json.loads(CONFIG_PATH.read_text())
    cfg.setdefault("risk", {})
    cfg.setdefault("paper", {})
    for k, v in {"capital": 100000, "risk_pct": 1.0, "cost_pct": 0.10, "max_age_days": 5}.items():
        cfg["risk"].setdefault(k, v)
    # Antaganden för pappershandel – ALLA är uppskattningar, redovisas som sådana i UI.
    for k, v in {"spread_pct": 0.05, "slippage_pct": 0.03, "fee_pct": 0.069, "min_fee": 1.0,
                 "lev_spread_pct": 0.30, "financing_rate_pct": 4.0, "product_fee_pct": 0.5,
                 "default_capital": 100000}.items():
        cfg["paper"].setdefault(k, v)
    return cfg
