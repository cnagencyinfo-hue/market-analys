"""Läs en BULL/BEAR-produkts egna nyckeltal från Morgan Stanleys produktsida (gratis, ingen nyckel):
Financing Level, Reset Level, Daily Leverage, Ratio, Multiplier, Financing Spread, köp/sälj och status (ombalanserad / uppsagd).

Sidan är facit för produkten – appens egna nivåer är annars uppskattningar (se bull.py). Läsningen är försiktig:
  • bara ISIN som ser ut som ett ISIN (12 tecken) – inget annat kan hamna i adressen,
  • ett värde som inte går att läsa blir None (aldrig en gissning),
  • kort cache så att sidan inte hämtas vid varje kurstick.
"""
from __future__ import annotations

import html as _html
import re
import time
import urllib.request

ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
URL = "https://etp.morganstanley.com/se/en/product-details/{isin}"
CACHE_S = 120
_C: dict[str, tuple[float, dict]] = {}

_NUM = r"(-?[\d][\d,]*(?:\.\d+)?)"
_FIELDS = {
    "financing_level": rf"Financing Level\s*:?\s*{_NUM}\s*([A-Z]{{3}}|Pt)?",
    "reset_level": rf"Reset Level\s*:?\s*{_NUM}\s*([A-Z]{{3}}|Pt)?",
    "daily_leverage": rf"Daily Leverage\s*:?\s*{_NUM}",
    "ratio": rf"Ratio\s*:?\s*{_NUM}",
    "multiplier": rf"Multiplier\s*:?\s*{_NUM}",
    "financing_spread_pct": rf"Financing Spread p\.?a\.?\s*:?\s*{_NUM}\s*%",
    "bid": rf"\bBID\b\s*{_NUM}\s*SEK",
    "ask": rf"\bASK\b\s*{_NUM}\s*SEK",
}


def valid_isin(isin: str) -> bool:
    return bool(ISIN_RE.match((isin or "").strip().upper()))


def _num(s: str | None) -> float | None:
    if s is None:
        return None
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return None


def text_of(page: str) -> str:
    """HTML → en rad text (taggar bort, entiteter avkodade, blanktecken ihop)."""
    page = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", page)
    page = re.sub(r"(?s)<[^>]+>", " ", page)
    return re.sub(r"\s+", " ", _html.unescape(page)).strip()


def parse(page: str) -> dict:
    t = text_of(page)
    out: dict = {}
    for k, rx in _FIELDS.items():
        m = re.search(rx, t)
        out[k] = _num(m.group(1)) if m else None
        if m and k in ("financing_level", "reset_level") and m.lastindex and m.lastindex >= 2:
            out[k.replace("_level", "_ccy")] = m.group(2)
    m = re.search(r"Product Rebalanced - New Values: Ratio: " + _NUM + r", Financing Level: " + _NUM + r"\s*([A-Z]{3}|Pt)?, Reset Level: " + _NUM, t)
    if m:                                                                     # senaste ombalanseringens värden går före tabellen (tabellen kan vara äldre)
        out["ratio"], out["financing_level"], out["reset_level"] = _num(m.group(1)), _num(m.group(2)), _num(m.group(4))
        out["rebalanced"] = True
    nm = re.search(r"\b((?:BULL|BEAR) [A-Z0-9ÅÄÖ .&-]+? X\d+(?:[.,]\d+)? AVA(?: \d+)?)\b", t)
    out["name"] = nm.group(1) if nm else None
    out["direction"] = -1 if (out["name"] or "").startswith("BEAR") else 1
    if out.get("daily_leverage") is None and out["name"]:
        lm = re.search(r" X(\d+(?:[.,]\d+)?) ", out["name"] + " ")
        out["daily_leverage"] = _num(lm.group(1).replace(",", ".")) if lm else None
    out["called"] = bool(re.search(r"Product Called|Issuer Call Date", t))
    out["buffer_pct"] = ((out["reset_level"] / out["financing_level"] - 1) * 100) if (out.get("reset_level") and out.get("financing_level")) else None
    out["ok"] = out.get("financing_level") is not None
    return out


def fetch(isin: str, timeout: float = 8.0) -> dict:
    isin = (isin or "").strip().upper()
    if not valid_isin(isin):
        raise ValueError("ogiltigt ISIN (12 tecken, t.ex. GB00BVZV9K78)")
    hit = _C.get(isin)
    if hit and time.time() - hit[0] < CACHE_S:
        return hit[1]
    url = URL.format(isin=isin.lower())
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (market-analys)", "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=timeout) as r:                  # noqa: S310 – fast värd, validerat ISIN
        page = r.read(2_000_000).decode("utf-8", "replace")
    out = {**parse(page), "isin": isin, "url": url, "fetched_at": int(time.time())}
    if len(_C) > 200:                                                        # begränsat minne även om många olika ISIN efterfrågas
        _C.clear()
    _C[isin] = (time.time(), out)
    return out


def with_underlying(p: dict, u_now: float | None) -> dict:
    """Avstånd till återställningsnivån och effektiv hävstång med en aktuell kurs i underliggande (samma valuta som nivåerna)."""
    from . import bull
    out = dict(p)
    F, R, dr = p.get("financing_level"), p.get("reset_level"), p.get("direction", 1)
    if u_now and F:
        eff = bull.effective_leverage(u_now, F, dr)
        out["effective_leverage"] = eff if eff != float("inf") else None
        out["to_financing_pct"] = (F / u_now - 1) * 100
    if u_now and R:
        out["to_reset_pct"] = (R / u_now - 1) * 100
        out["reset_hit"] = (u_now <= R) if dr == 1 else (u_now >= R)
    return out
