"""Konfiguration: sökvägar, .env, riskinställningar."""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
def _writable(p: Path) -> bool:
    try:
        p.mkdir(parents=True, exist_ok=True)
        t = p / ".write-test"
        t.write_text("x")
        t.unlink()
        return True
    except OSError:
        return False


_REQ = Path(os.environ.get("ANALYST_DATA_DIR", ROOT / "data"))
STORAGE_WARNING = None
if _writable(_REQ):
    DATA_DIR = _REQ
else:  # t.ex. Render utan monterad disk: starta ändå, men säg tydligt att data inte sparas permanent
    import tempfile
    DATA_DIR = Path(tempfile.gettempdir()) / "analyst-data"
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STORAGE_WARNING = (f"Lagringsmappen {_REQ} är inte skrivbar – data sparas TILLFÄLLIGT i {DATA_DIR} och försvinner vid omstart/ny version. "
                       "Montera en persistent disk (betald plan) och sätt ANALYST_DATA_DIR till dess sökväg.")
    print("VARNING:", STORAGE_WARNING, flush=True)
DB_PATH = Path(os.environ.get("ANALYST_DB") or DATA_DIR / "command_center.db")
if STORAGE_WARNING is None and os.environ.get("RENDER"):      # Render: skrivbar mapp betyder inte persistent – bara en monterad disk överlever omstart
    def _mounted(p: Path) -> bool:
        p = p.resolve()
        while True:
            if os.path.ismount(p) and str(p) != "/":
                return True
            if p.parent == p:
                return False
            p = p.parent
    if not _mounted(DATA_DIR):
        STORAGE_WARNING = (f"Lagringsmappen {DATA_DIR} ligger inte på en monterad disk – dina registrerade affärer försvinner vid omstart/ny version. "
                           "Lägg till en persistent disk i Render och sätt ANALYST_DATA_DIR till dess sökväg, eller ladda ner säkerhetskopia (Händelser) efter varje affär.")
        print("VARNING:", STORAGE_WARNING, flush=True)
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
