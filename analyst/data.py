"""Datalager. Principen: aldrig hitta på data.

Källor prövas i ordning (Yahoo -> Stooq -> lokal CSV). Alla barer har tidsstämpel,
och för gammal data gör att analysen avvisas i stället för att gissa.
"""
from __future__ import annotations

import io
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

import pandas as pd

CACHE_DIR = Path(__file__).resolve().parent.parent / ".cache"
CACHE_TTL_S = 3600
UA = {"User-Agent": "Mozilla/5.0 (marknadsanalytiker)"}
COLS = ["open", "high", "low", "close", "volume"]


class DataError(RuntimeError):
    pass


def _http(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    df = df[COLS].astype(float)
    df = df.dropna(subset=["high", "low", "close"])
    df["volume"] = df["volume"].fillna(0.0)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    if len(df) < 30:
        raise DataError("för få datapunkter")
    return df


def fetch_yahoo(symbol: str, rng: str = "3y") -> pd.DataFrame:
    url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{urllib.parse.quote(symbol, safe="")}?range={rng}&interval=1d&includeAdjustedClose=true"
    )
    j = json.loads(_http(url))
    res = (j.get("chart", {}).get("result") or [None])[0]
    if not res or "timestamp" not in res:
        raise DataError(f"Yahoo: inget resultat för {symbol}")
    q = res["indicators"]["quote"][0]
    idx = pd.to_datetime(res["timestamp"], unit="s", utc=True)
    df = pd.DataFrame({c: q.get(c) for c in COLS}, index=idx)
    return _clean(df)


def fetch_stooq(symbol: str) -> pd.DataFrame:
    url = f"https://stooq.com/q/d/l/?s={urllib.parse.quote(symbol, safe="")}&i=d"
    raw = _http(url).decode("utf-8", "replace")
    if "Date" not in raw.splitlines()[0]:
        raise DataError(f"Stooq: ogiltigt svar för {symbol}")
    df = pd.read_csv(io.StringIO(raw), parse_dates=["Date"], index_col="Date")
    df.columns = [c.lower() for c in df.columns]
    if "volume" not in df:
        df["volume"] = 0.0
    df.index = df.index.tz_localize("UTC")
    return _clean(df)


def load_csv(path: str | Path) -> pd.DataFrame:
    df = pd.read_csv(path, parse_dates=[0], index_col=0)
    df.columns = [c.lower() for c in df.columns]
    if "volume" not in df:
        df["volume"] = 0.0
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    return _clean(df)


def _cache_path(key: str) -> Path:
    return CACHE_DIR / (urllib.parse.quote(key, safe="") + ".csv")


def get_prices(item: dict, use_cache: bool = True) -> tuple[pd.DataFrame, str]:
    """Returnerar (df, källa). Kastar DataError om ingen källa fungerar."""
    errors = []
    if item.get("csv"):
        return load_csv(item["csv"]), f"csv:{item['csv']}"
    key = item.get("yahoo") or item.get("stooq") or item["name"]
    cp = _cache_path(key)
    if use_cache and cp.exists() and time.time() - cp.stat().st_mtime < CACHE_TTL_S:
        return load_csv(cp), "cache"
    for src, fn, sym in (("yahoo", fetch_yahoo, item.get("yahoo")), ("stooq", fetch_stooq, item.get("stooq"))):
        if not sym:
            continue
        try:
            df = fn(sym)
            CACHE_DIR.mkdir(exist_ok=True)
            df.to_csv(cp)
            return df, f"{src}:{sym}"
        except Exception as e:  # noqa: BLE001 - vi vill samla alla källfel
            errors.append(f"{src}:{sym} -> {type(e).__name__}: {e}")
    raise DataError("; ".join(errors) or "ingen datakälla konfigurerad")
