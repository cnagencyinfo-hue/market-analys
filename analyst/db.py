"""SQLite-lagring. Allt som ska överleva omstart ligger här."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS assets(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, grp TEXT NOT NULL DEFAULT 'Övrigt',
  yahoo TEXT, stooq TEXT, csv TEXT, sort INTEGER DEFAULT 100, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS bars(
  asset_id TEXT NOT NULL, tf TEXT NOT NULL, ts INTEGER NOT NULL,
  o REAL, h REAL, l REAL, c REAL, v REAL, source TEXT, fetched_at INTEGER,
  PRIMARY KEY(asset_id, tf, ts));
CREATE TABLE IF NOT EXISTS intraday(
  sym TEXT NOT NULL, ts INTEGER NOT NULL, o REAL, h REAL, l REAL, c REAL, v REAL,
  PRIMARY KEY(sym, ts));
CREATE TABLE IF NOT EXISTS feed_meta(
  asset_id TEXT NOT NULL, tf TEXT NOT NULL, json TEXT, fetched_at INTEGER, source TEXT,
  PRIMARY KEY(asset_id, tf));
CREATE TABLE IF NOT EXISTS analysis_latest(
  asset_id TEXT PRIMARY KEY, bar_ts INTEGER, computed_at INTEGER, json TEXT);
CREATE TABLE IF NOT EXISTS analyses(
  id INTEGER PRIMARY KEY AUTOINCREMENT, asset_id TEXT, ts INTEGER, bar_ts INTEGER,
  status TEXT, score REAL, plan_hash TEXT, json TEXT);
CREATE TABLE IF NOT EXISTS proposals(
  id TEXT PRIMARY KEY, asset_id TEXT NOT NULL, created_at INTEGER, user_state TEXT DEFAULT 'NY',
  engine_state TEXT DEFAULT 'AKTIV', current_version INTEGER DEFAULT 1, strategy TEXT,
  status TEXT, score REAL, closed_at INTEGER, closed_reason TEXT);
CREATE TABLE IF NOT EXISTS plan_versions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, proposal_id TEXT NOT NULL, version INTEGER NOT NULL,
  ts INTEGER, status TEXT, plan_json TEXT, reason TEXT, UNIQUE(proposal_id, version));
CREATE TABLE IF NOT EXISTS instruments(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, ticker TEXT, isin TEXT,
  underlying_asset_id TEXT, type TEXT DEFAULT 'plain', direction INTEGER DEFAULT 1,
  leverage REAL DEFAULT 1, financing_level REAL, knockout_level REAL, ratio REAL DEFAULT 1,
  price_symbol TEXT, currency TEXT DEFAULT 'SEK', created_at INTEGER);
CREATE TABLE IF NOT EXISTS bull_products(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, asset_id TEXT NOT NULL, name TEXT NOT NULL, isin TEXT,
  leverage REAL NOT NULL, bid REAL, ask REAL, spread_pct REAL, note TEXT, UNIQUE(asset_id, name));
CREATE TABLE IF NOT EXISTS instrument_quotes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, instrument_id INTEGER, price REAL, ts INTEGER,
  source TEXT);
CREATE TABLE IF NOT EXISTS paper_account(
  id INTEGER PRIMARY KEY CHECK(id=1), capital REAL, currency TEXT DEFAULT 'SEK', created_at INTEGER);
CREATE TABLE IF NOT EXISTS positions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL CHECK(mode IN ('paper','real')),
  proposal_id TEXT, asset_id TEXT NOT NULL, instrument_id INTEGER, broker TEXT,
  state TEXT NOT NULL, opened_at INTEGER, closed_at INTEGER,
  plan_json TEXT, plan_version INTEGER, pending_version INTEGER,
  order_type TEXT, limit_price REAL, stake REAL, note TEXT,
  underlying_entry REAL, strategy TEXT, model_json TEXT);
CREATE TABLE IF NOT EXISTS trades(
  id INTEGER PRIMARY KEY AUTOINCREMENT, position_id INTEGER NOT NULL, side TEXT NOT NULL,
  qty REAL NOT NULL, price REAL NOT NULL, fees REAL DEFAULT 0, ts INTEGER NOT NULL,
  underlying_price REAL, note TEXT);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, asset_id TEXT, proposal_id TEXT,
  position_id INTEGER, kind TEXT, severity TEXT, message TEXT, dedupe TEXT UNIQUE, ack INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS chat(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, asset_id TEXT, role TEXT, content TEXT, refs TEXT, mode TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS calendar(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, name TEXT NOT NULL, kind TEXT, impact TEXT DEFAULT 'high',
  source TEXT, verified INTEGER DEFAULT 0, UNIQUE(ts, name));
CREATE TABLE IF NOT EXISTS journal(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, position_id INTEGER, proposal_id TEXT, asset_id TEXT, kind TEXT,
  reason TEXT, emotion TEXT, plan_followed INTEGER, text TEXT, lesson TEXT);
CREATE TABLE IF NOT EXISTS research_runs(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, kind TEXT, json TEXT);
CREATE TABLE IF NOT EXISTS notify_log(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, event_id INTEGER, channel TEXT, ok INTEGER, info TEXT);
CREATE TABLE IF NOT EXISTS decisions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, asset_id TEXT NOT NULL, name TEXT, strategy TEXT, profile TEXT, bar_ts INTEGER,
  entry REAL, stop REAL, target REAL, hold INTEGER, lev INTEGER, stake REAL, context TEXT,
  state TEXT DEFAULT 'ÖPPEN', exit_ts INTEGER, exit_price REAL, days INTEGER, ret REAL, lev_ret TEXT, note TEXT,
  UNIQUE(asset_id, bar_ts, strategy, profile));
CREATE INDEX IF NOT EXISTS ix_dec_state ON decisions(state, asset_id);
CREATE TABLE IF NOT EXISTS lessons(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, kind TEXT, asset_id TEXT, decision_id INTEGER, text TEXT NOT NULL, source TEXT DEFAULT 'auto');
CREATE INDEX IF NOT EXISTS ix_pos ON positions(mode, state);
CREATE INDEX IF NOT EXISTS ix_prop ON proposals(asset_id, engine_state);
CREATE INDEX IF NOT EXISTS ix_trades_pos ON trades(position_id);
CREATE INDEX IF NOT EXISTS ix_iq ON instrument_quotes(instrument_id, ts);
CREATE INDEX IF NOT EXISTS ix_notify_ev ON notify_log(event_id);
CREATE INDEX IF NOT EXISTS ix_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS ix_analyses_asset ON analyses(asset_id, ts);
CREATE INDEX IF NOT EXISTS ix_positions_asset ON positions(asset_id);
"""

_local = threading.local()
_lock = threading.RLock()


def conn() -> sqlite3.Connection:
    c = getattr(_local, "c", None)
    if c is None or getattr(_local, "path", None) != str(config.DB_PATH):
        config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(config.DB_PATH, timeout=30, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA foreign_keys=ON")
        _local.c, _local.path = c, str(config.DB_PATH)
    return c


_DEDUPED = None


def init() -> None:
    with _lock:
        c = conn()
        c.executescript(SCHEMA)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(events)")}
        if "notified" not in cols:  # migration
            c.execute("ALTER TABLE events ADD COLUMN notified INTEGER DEFAULT 0")
        global _DEDUPED
        if _DEDUPED != str(config.DB_PATH):                                    # tar ~1 s på stora databaser och init() körs två gånger vid start
            dedupe_daily_bars(c)
            _DEDUPED = str(config.DB_PATH)


def dedupe_daily_bars(c) -> int:
    """Städa dagsstaplar som lagrats två gånger under olika tidsstämplar (Yahoo öppningstid + Stooq 00:00 UTC). Behåller den senast hämtade."""
    try:
        cur = c.execute("""DELETE FROM bars WHERE tf IN ('1d','1wk') AND EXISTS (
            SELECT 1 FROM bars b2 WHERE b2.asset_id=bars.asset_id AND b2.tf=bars.tf AND b2.ts>=bars.ts/86400*86400 AND b2.ts<bars.ts/86400*86400+86400
              AND b2.ts<>bars.ts AND (b2.fetched_at>bars.fetched_at OR (b2.fetched_at=bars.fetched_at AND b2.ts>bars.ts)))""")
        return cur.rowcount
    except Exception:  # noqa: BLE001
        return 0


def setting(key: str, default=None):
    r = one("SELECT value FROM settings WHERE key=?", (key,))
    return json.loads(r["value"]) if r else default


def set_setting(key: str, value) -> None:
    x("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (key, json.dumps(value)))


@contextmanager
def tx():
    c = conn()
    with _lock:
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise


def q(sql: str, params=()) -> list[dict]:
    return [dict(r) for r in conn().execute(sql, params).fetchall()]


def one(sql: str, params=()) -> dict | None:
    r = conn().execute(sql, params).fetchone()
    return dict(r) if r else None


def x(sql: str, params=()) -> int:
    with _lock:
        cur = conn().execute(sql, params)
        return cur.lastrowid


def now() -> int:
    return int(time.time())


def _finite(o):
    """NaN/Infinity är inte giltig JSON (webbläsarens JSON.parse kastar fel) – ersätts med null."""
    if isinstance(o, float):
        return o if o == o and o not in (float("inf"), float("-inf")) else None
    if isinstance(o, dict):
        return {k: _finite(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_finite(v) for v in o]
    try:
        import numpy as np
        if isinstance(o, np.ndarray):
            return _finite(o.tolist())
        if isinstance(o, np.floating):
            return _finite(float(o))
    except Exception:  # noqa: BLE001
        pass
    return o


def prune(now: float | None = None) -> dict:
    """Håller databasen liten (gratis-disk): gamla analyser, notislogg, chatt, produktkurser och händelser. Marknadsdata, affärer, positioner,
    förslag och inställningar rörs aldrig."""
    now = int(now or time.time())
    day = 86400
    out = {}
    for tab, col, keep_days in (("analyses", "ts", 45), ("notify_log", "ts", 60), ("chat", "ts", 60), ("instrument_quotes", "ts", 45), ("events", "ts", 150)):
        try:
            with _lock:
                out[tab] = conn().execute(f"DELETE FROM {tab} WHERE {col} < ?" + (" AND id NOT IN (SELECT MAX(id) FROM instrument_quotes GROUP BY instrument_id)" if tab == "instrument_quotes" else ""),      # senaste produktkursen per instrument behålls alltid
                               (now - keep_days * day,)).rowcount
        except Exception as e:  # noqa: BLE001 – tabellen kan saknas i äldre databaser
            out[tab] = f"fel: {type(e).__name__}"
    try:                                                                       # 5-/15-minutersstaplar äldre än 120 dagar (dagsdata rörs aldrig): annars växer disken ~50 MB/månad och snabbkurslässningen blir långsammare
        with _lock:
            out["bars_intraday"] = conn().execute("DELETE FROM bars WHERE tf IN ('1m','5m','15m') AND ts < ?", (now - 120 * day,)).rowcount
    except Exception as e:  # noqa: BLE001
        out["bars_intraday"] = f"fel: {type(e).__name__}"
    try:
        with _lock:
            conn().execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    except Exception:  # noqa: BLE001
        pass
    return out


def dumps(o) -> str:
    try:
        return json.dumps(o, ensure_ascii=False, default=_default, allow_nan=False)
    except ValueError:
        return json.dumps(_finite(o), ensure_ascii=False, default=_default, allow_nan=False)


def _default(o):
    try:
        import numpy as np
        import pandas as pd
        if isinstance(o, (np.integer,)):
            return int(o)
        if isinstance(o, (np.floating,)):
            return None if np.isnan(o) else float(o)
        if isinstance(o, (np.bool_,)):
            return bool(o)
        if isinstance(o, pd.Timestamp):
            return int(o.timestamp())
        if isinstance(o, np.ndarray):
            return _finite(o.tolist())
    except ImportError:
        pass
    raise TypeError(f"ej serialiserbar: {type(o)}")


def event(kind: str, message: str, severity: str = "info", asset_id=None, proposal_id=None,
          position_id=None, dedupe: str | None = None) -> int | None:
    """Skriv händelse. `dedupe` hindrar dubbletter (t.ex. samma varning samma dag)."""
    try:
        return x("INSERT INTO events(ts,asset_id,proposal_id,position_id,kind,severity,message,dedupe) VALUES(?,?,?,?,?,?,?,?)",
                 (now(), asset_id, proposal_id, position_id, kind, severity, message, dedupe))
    except sqlite3.IntegrityError:
        return None
