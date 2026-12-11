"""Marknadsdatatjänst: flera källor, reservlösning, cache i SQLite och ärlig färskhetsstatus.

Regler: inget fejkas. Misslyckas alla källor visas senast sparade data tydligt märkta som CACHAD,
och finns ingen cache returneras NO_DATA.
"""
from __future__ import annotations

import io
import json
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import numpy as np
import pandas as pd

from . import db

UA = {"User-Agent": "Mozilla/5.0 (marknadsanalytiker-localhost)"}
# tf -> (yahoo-intervall, yahoo-range, sekunder/bar, cache-TTL sek)
TF = {
    "1m": ("1m", "5d", 60, 15), "5m": ("5m", "1mo", 300, 30), "15m": ("15m", "1mo", 900, 60),
    "1h": ("60m", "6mo", 3600, 120), "1d": ("1d", "10y", 86400, 3600), "1wk": ("1wk", "10y", 604800, 900),
}


class ProviderHealth:
    """Status per källa, visas i UI."""

    def __init__(self):
        self.s: dict[str, dict] = {}
        self.lock = threading.Lock()

    def get(self, name):
        with self.lock:
            return self.s.setdefault(name, {"ok_at": None, "err_at": None, "err": None, "fails": 0, "backoff_until": 0})

    def ok(self, name):
        h = self.get(name)
        h.update(ok_at=int(time.time()), fails=0, backoff_until=0)

    def fail(self, name, err: str, rate_limited=False):
        h = self.get(name)
        h["fails"] += 1
        h.update(err_at=int(time.time()), err=err[:200])
        h["backoff_until"] = int(time.time()) + min(300, (30 if rate_limited else 10) * 2 ** min(h["fails"], 4))

    def blocked(self, name) -> bool:
        return time.time() < self.get(name)["backoff_until"]

    def snapshot(self):
        with self.lock:
            return {k: dict(v) for k, v in self.s.items()}


HEALTH = ProviderHealth()
_HELD_TRY: dict = {}


def _held_bypass(name: str, asset_id: str, tf: str = "") -> bool:
    """Globalt Yahoo-uppehåll (429/många fel) får inte göra att en tillgång du HAR en verklig position i står på gammal kurs i minuter: den får ett
    enskilt försök var 45:e sekund. Övriga tillgångar väntar ut uppehållet."""
    if name != "yahoo":
        return False
    try:
        held = db.one("SELECT 1 x FROM positions WHERE mode='real' AND state='open' AND asset_id=? LIMIT 1", (asset_id,))
    except Exception:  # noqa: BLE001
        return False
    k = (asset_id, tf)                                                         # per tidsram: ett försök på dagsdata får inte äta 5-minutersförsöket (live-kursen)
    if not held or time.time() - _HELD_TRY.get(k, 0) < 45:
        return False
    _HELD_TRY[k] = time.time()
    return True


def _http(url: str, timeout: int = 15) -> bytes:
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()


def check_granularity(ts, tf: str) -> None:
    """Källor kan tyst svara med grövre intervall (t.ex. månadsstaplar vid range=max). Det får aldrig blandas in som dagsdata."""
    ts = list(ts)
    if len(ts) < 5:
        return
    d = sorted(b - a for a, b in zip(ts, ts[1:]))
    med = d[len(d) // 2]
    if med > TF[tf][2] * 2.5:
        raise RuntimeError(f"källan returnerade grövre intervall än {tf} (median {med / 86400:.1f} dagar mellan staplar)")


def consistent_suffix(rows: list[dict], tf: str) -> tuple[list[dict], int]:
    """Kapar bort allt före det sista stora dataglappet (dagsdata: >20 dagar; veckodata: >60). Läker redan blandad/skadad data."""
    limit = {"1d": 20 * 86400, "1wk": 60 * 86400}.get(tf)
    if not limit or len(rows) < 2:
        return rows, 0
    cut = 0
    for k in range(1, len(rows)):
        if rows[k]["ts"] - rows[k - 1]["ts"] > limit:
            cut = k
    return rows[cut:], cut


SYM_FAIL: dict = {}      # (symbol, tf) -> (antal fel i rad, pausad till)
NET_FAIL: dict = {}      # symbol -> tid för senaste nät-/timeoutfel


def _sym_fail(symbol: str, tf: str = "1d", net: bool = False) -> None:
    k = (symbol, tf)                                                      # ett fel på 5-minutersdata ska inte pausa dagsdatat för samma symbol
    n = SYM_FAIL.get(k, (0, 0))[0] + 1
    if len(SYM_FAIL) > 2000:
        SYM_FAIL.clear()
    # nät-/timeoutfel är oftast övergående: kort paus (≤ 2 min) så att bevakningen är tillbaka direkt när nätet är det; 400/404/tomt svar = trasig symbol: lång paus
    SYM_FAIL[k] = (n, time.time() + (min(120, 20 * 2 ** min(n - 1, 3)) if net else min(6 * 3600, 600 * 2 ** min(n - 1, 5))))
    if net:                                                               # nätfel: eget glidande fönster (10 olika symboler på 5 min), oberoende av hur kort pausen är
        now_ = time.time()
        NET_FAIL[symbol] = now_
        for k_ in [k_ for k_, t_ in list(NET_FAIL.items()) if now_ - t_ > 300]:
            NET_FAIL.pop(k_, None)
        if len(NET_FAIL) >= 10:
            HEALTH.fail("yahoo", "många symboler svarar inte samtidigt (nätfel/timeout)")
    if len({k_[0] for k_, v in list(SYM_FAIL.items()) if v[1] > time.time()}) >= 10:     # många olika symboler samtidigt = källan har ändrats/ligger nere, inte enskilda dåliga symboler
        HEALTH.fail("yahoo", "många symboler svarar inte samtidigt (nät/404/tomt)")


def fetch_yahoo(symbol: str, tf: str, rng: str | None = None):
    """En trasig symbol (404/tomt svar) pausas för sig – den ska inte sätta hela Yahoo i väntläge och svälta övriga tillgångar."""
    until = SYM_FAIL.get((symbol, tf), (0, 0))[1]
    if time.time() < until:
        raise RuntimeError(f"Yahoo: {symbol} pausad efter upprepade fel (försöker igen om {int((until - time.time()) / 60) + 1} min)")
    itv, dflt, _, _ = TF[tf]
    span = f"period1=0&period2={int(time.time()) + 86400}" if rng == "max" else f"range={rng or dflt}"   # range=max ger tyst grövre intervall
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(symbol, safe="")
           + f"?{span}&interval={itv}&includePrePost=false")
    try:
        j = json.loads(_http(url))
    except urllib.error.HTTPError as e:
        if e.code in (400, 404):
            _sym_fail(symbol, tf)
        else:
            HEALTH.fail("yahoo", f"HTTP {e.code}", rate_limited=e.code == 429)
        raise
    except Exception as e:  # noqa: BLE001
        _sym_fail(symbol, tf, net=True)                                # timeout/nätfel för EN symbol pausar den symbolen kort; hela Yahoo flaggas när många olika symboler fallerar (_sym_fail)
        raise
    res = (j.get("chart", {}).get("result") or [None])[0]
    if not res or not res.get("timestamp"):
        _sym_fail(symbol, tf)
        raise RuntimeError(f"Yahoo: inget resultat för {symbol}")
    q = res["indicators"]["quote"][0]
    try:
        check_granularity(res["timestamp"], tf)
    except RuntimeError as e:
        HEALTH.fail("yahoo", str(e))
        raise
    df = pd.DataFrame({"ts": res["timestamp"], "o": q["open"], "h": q["high"], "l": q["low"], "c": q["close"], "v": q["volume"]})
    df = df.dropna(subset=["h", "l", "c"]).copy()
    df["v"] = df["v"].fillna(0)
    m = res.get("meta", {})
    reg = (m.get("currentTradingPeriod") or {}).get("regular") or {}
    mp = m.get("regularMarketPrice")
    if not (isinstance(mp, (int, float)) and math.isfinite(mp) and mp > 0):          # NaN/0/negativ kurs får aldrig användas (och inte heller dess tidsstämpel)
        mp = None
    meta = {"price": mp, "price_ts": m.get("regularMarketTime") if mp is not None else None, "currency": m.get("currency"),
            "exchange": m.get("exchangeName"), "itype": m.get("instrumentType"), "tz": m.get("exchangeTimezoneName"),
            "reg_start": reg.get("start"), "reg_end": reg.get("end"), "delay_s": m.get("exchangeDataDelayedBy")}
    HEALTH.ok("yahoo")
    SYM_FAIL.pop((symbol, tf), None)
    NET_FAIL.pop(symbol, None)                                            # återhämtad symbol räknas inte längre som nätfel
    return df, meta


def fetch_stooq(symbol: str, tf: str):
    if tf not in ("1d", "1wk"):
        raise RuntimeError("Stooq stöder bara dag/vecka")
    try:
        raw = _http(f"https://stooq.com/q/d/l/?s={urllib.parse.quote(symbol, safe="")}&i={'d' if tf == '1d' else 'w'}").decode("utf-8", "replace")
        if "Date" not in raw.splitlines()[0]:
            raise RuntimeError("ogiltigt svar")
        d = pd.read_csv(io.StringIO(raw), parse_dates=["Date"])
    except Exception as e:  # noqa: BLE001
        HEALTH.fail("stooq", f"{type(e).__name__}: {e}")
        raise
    d.columns = [c.lower() for c in d.columns]
    df = pd.DataFrame({"ts": _epoch(d["date"].dt.tz_localize("UTC")), "o": d["open"], "h": d["high"],
                       "l": d["low"], "c": d["close"], "v": d.get("volume", 0)})
    HEALTH.ok("stooq")
    return df.dropna(subset=["h", "l", "c"]), {"price": None, "price_ts": None}


def _epoch(x):
    """Sekunder sedan 1970, oberoende av pandas tidsupplösning (ns/us/s)."""
    x = pd.DatetimeIndex(x) if not isinstance(x, pd.Series) else x
    base = pd.Timestamp("1970-01-01", tz="UTC")
    return ((x - base) // pd.Timedelta(seconds=1)).astype("int64")


def load_csv(path: str):
    d = pd.read_csv(path, parse_dates=[0], index_col=0)
    d.columns = [c.lower() for c in d.columns]
    idx = d.index.tz_localize("UTC") if d.index.tz is None else d.index
    df = pd.DataFrame({"ts": _epoch(idx), "o": d["open"].values, "h": d["high"].values, "l": d["low"].values,
                       "c": d["close"].values, "v": d["volume"].values if "volume" in d else 0.0})
    return df.dropna(subset=["h", "l", "c"]), {"price": None, "price_ts": None}


def _sane_mask(d: pd.DataFrame) -> pd.Series:
    """True för rader som kan vara riktiga priser. Kräver ändliga positiva h/l/c, h ≥ l, stängning högst 5 % utanför dagens spann
    och ett rimligt spann (låg ≥ 30 % och hög ≤ 300 % av stängningen: mer är datafel, t.ex. felaktig splitjustering eller en spik; verkliga krascher på upp till −67 % under dagen släpps igenom)."""
    base = (d.h > 0) & (d.l > 0) & (d.c > 0) & (d.h >= d.l) & (d.c <= d.h * 1.05) & (d.c >= d.l * 0.95)
    return base & np.isfinite(d.h) & np.isfinite(d.l) & np.isfinite(d.c) & (d.l >= d.c * 0.3) & (d.h <= d.c * 3.0)


def _num(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    for k in ("o", "h", "l", "c"):
        d[k] = pd.to_numeric(d[k], errors="coerce")
    return d


def sane_rows(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Kastar rader som inte kan vara riktiga priser (se _sane_mask). Terminers avräkningskurs ligger ibland strax utanför dagens spann: spannet vidgas.
    Öppningskursen saknas/≤ 0/utanför spannet ersätts av stängningen resp. kläms in i spannet. Returnerar (rena rader, antal bortkastade)."""
    n0 = len(df)
    d = _num(df)
    d = d[d[["h", "l", "c"]].notna().all(axis=1)]
    d = d[_sane_mask(d)].copy()
    d["h"] = np.maximum(d.h, d.c)
    d["l"] = np.minimum(d.l, d.c)
    o = d.o.where(d.o > 0)                              # 0 / negativ / saknad öppning → NaN (ersätts av stängningen i _store)
    d["o"] = o.clip(lower=d.l, upper=d.h)               # öppning utanför dagens spann kläms in (annars blir gap/stop-simuleringen fel)
    return d, n0 - len(d)


def purge_insane() -> int:
    """Engångsrensning av rader som redan ligger i databasen men inte klarar dagens regler (sane_rows hindrar bara nya rader). Körs vid start i delar
    (en tillgång och tidsram i taget, så minnet hålls litet på en liten server); returnerar antal raderade."""
    total = 0
    for g in db.q("SELECT DISTINCT asset_id,tf FROM bars"):
        rows = db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf=?", (g["asset_id"], g["tf"]))
        if not rows:
            continue
        d = _num(pd.DataFrame(rows))
        ok = d[["h", "l", "c"]].notna().all(axis=1)
        ok &= _sane_mask(d).fillna(False)
        bad = d[~ok]
        fix = d[ok]
        o_bad = fix[~(fix.o > 0) | (fix.o < fix.l) | (fix.o > fix.h)]
        if bad.empty and o_bad.empty:
            continue
        with db.tx() as c:
            c.executemany("DELETE FROM bars WHERE asset_id=? AND tf=? AND ts=?", [(g["asset_id"], g["tf"], int(t_)) for t_ in bad.ts])
            c.executemany("UPDATE bars SET o=? WHERE asset_id=? AND tf=? AND ts=?",
                          [(float(min(max(r.o, r.l), r.h)) if r.o > 0 else float(r.c), g["asset_id"], g["tf"], int(r.ts)) for r in o_bad.itertuples()])
        total += len(bad)
    return total


def _store(asset_id: str, tf: str, df: pd.DataFrame, meta: dict, source: str):
    t = int(time.time())
    raw_ts = {int(x) for x in pd.to_numeric(df["ts"], errors="coerce").dropna()}
    df, rejected = sane_rows(df)
    if rejected:
        meta = {**meta, "rejected_rows": rejected}
        bad_ts = raw_ts - {int(x) for x in df["ts"]}
        if bad_ts:                                         # en dålig rad som redan ligger lagrad ska bort (annars levererar Yahoo samma fel vid varje hämtning)
            with db.tx() as c:
                c.executemany("DELETE FROM bars WHERE asset_id=? AND tf=? AND ts=?", [(asset_id, tf, t_) for t_ in bad_ts])
    if tf in ("5m", "15m") and len(df):                    # den pågående 5-minutersstapeln kan komma med en 'live'-stämpel: sådana rader skulle ligga kvar för alltid
        step = 300 if tf == "5m" else 900
        df = df[df["ts"] % step == 0]
    rows = [(asset_id, tf, int(r.ts), float(r.o) if pd.notna(r.o) else float(r.c), float(r.h), float(r.l), float(r.c), float(r.v), source, t)
            for r in df.itertuples()]
    with db.tx() as c:
        if tf in ("1d", "1wk") and rows:
            # en källa kan lägga dagsstapeln på öppningstid, en annan på 00:00 UTC: samma dag får aldrig finnas två gånger (förgiftar SMA/ATR)
            # "samma dag" = handelsdag (UTC + 4 h): ASX/NZX-staplar stämplas ibland kvällen före, och Yahoos live-stämpel (t.ex. 06:14) ska ersättas av den omstämplade
            c.executemany("DELETE FROM bars WHERE asset_id=? AND tf=? AND ts>=? AND ts<? AND ts<>?",
                          [(asset_id, tf, (r[2] + 14400) // 86400 * 86400 - 14400, (r[2] + 14400) // 86400 * 86400 + 86400 - 14400, r[2]) for r in rows])
        c.executemany("INSERT OR REPLACE INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES(?,?,?,?,?,?,?,?,?,?)", rows)
        c.execute("INSERT OR REPLACE INTO feed_meta(asset_id,tf,json,fetched_at,source) VALUES(?,?,?,?,?)",
                  (asset_id, tf, json.dumps(meta), t, source))


def _read(asset_id: str, tf: str, limit: int):
    rows = db.q("SELECT ts,o,h,l,c,v,source FROM bars WHERE asset_id=? AND tf=? ORDER BY ts DESC LIMIT ?", (asset_id, tf, limit))
    return rows[::-1]


def freshness(tf: str, source: str, meta: dict, last_ts: int | None, fetched_at: int | None, served_from_cache: bool, now: float | None = None) -> dict:
    """Ärlig statusetikett. 'LIVE' används endast när kurstiden är ny och inget fördröjningsflagga finns."""
    now = now or time.time()
    secs = TF[tf][2]
    qts = meta.get("price_ts") or last_ts
    age = None if qts is None else max(0, int(now - qts))
    rs, re_ = meta.get("reg_start"), meta.get("reg_end")
    market_open = (rs <= now < re_) if (rs and re_) else None
    delay = meta.get("delay_s")
    if source.startswith("csv"):
        state, label = "FIL", "LOKAL FIL (ej live)"
    elif last_ts is None:
        state, label = "NO_DATA", "INGEN DATA"
    elif served_from_cache:
        state, label = "CACHAD", "CACHAD – källan svarar inte"
    elif market_open is False and (age is None or age < 5 * 86400):
        state, label = "STÄNGD", "MARKNAD STÄNGD"
    elif market_open is False:                                    # sessionstiderna är från en gammal hämtning: det är inte "stängd", det är inaktuellt
        state, label = "CACHAD", f"INAKTUELL – senaste kurs {(age or 0) // 86400} d gammal"
    elif delay:
        state, label = "FÖRDRÖJD", f"FÖRDRÖJD ~{int(delay) // 60} min"
    elif age is not None and age <= 180:  # kursens verkliga ålder, oberoende av tidsintervall
        state, label = "LIVE", "NÄRA REALTID"
    else:
        state, label = "FÖRSENAD", f"FÖRSENAD ~{(age or 0) // 60} min"
    return {"state": state, "label": label, "age_s": age, "quote_ts": qts, "fetched_at": fetched_at, "source": source,
            "market_open": market_open, "delay_s": delay,
            "note": "Gratiskällor garanterar inte realtid; kontrollera kursen hos mäklaren före handel."}


class MarketData:
    def __init__(self):
        self._locks: dict[tuple, threading.Lock] = {}
        self._glock = threading.Lock()

    def _lock(self, key):
        with self._glock:
            return self._locks.setdefault(key, threading.Lock())

    def asset(self, asset_id: str) -> dict | None:
        return db.one("SELECT * FROM assets WHERE id=?", (asset_id,))

    def get_bars(self, asset_id: str, tf: str = "1d", force: bool = False, limit: int | None = None, rng: str | None = None, cache_only: bool = False) -> dict:
        if tf not in TF:
            raise ValueError(f"okänt tidsintervall {tf}")
        a = self.asset(asset_id)
        if not a:
            raise KeyError(asset_id)
        ttl = TF[tf][3]
        limit = limit or {"1m": 2500, "5m": 2500, "15m": 2500, "1h": 3000, "1d": 3200, "1wk": 800}[tf]
        import contextlib
        with (contextlib.nullcontext() if cache_only else self._lock((asset_id, tf))):
            fm = db.one("SELECT * FROM feed_meta WHERE asset_id=? AND tf=?", (asset_id, tf))
            fresh = cache_only or (fm and (time.time() - fm["fetched_at"] < ttl) and not force and not fm["source"].startswith("csv"))
            from_cache, errors = False, []
            if not fresh and not (fm and fm["source"].startswith("csv")):
                ok = False
                srcs = []
                if a["csv"]:
                    srcs.append(("csv", lambda: load_csv(a["csv"])))
                else:
                    if a["yahoo"]:
                        srcs.append(("yahoo", lambda: fetch_yahoo(a["yahoo"], tf, rng)))
                    if a["stooq"] and tf in ("1d", "1wk"):
                        srcs.append(("stooq", lambda: fetch_stooq(a["stooq"], tf)))
                for name, fn in srcs:
                    if name != "csv" and HEALTH.blocked(name) and not _held_bypass(name, asset_id, tf):
                        errors.append(f"{name}: pausad efter fel")
                        continue
                    try:
                        df, meta = fn()
                        _store(asset_id, tf, df, meta, f"{name}:{a['yahoo'] if name == 'yahoo' else a['stooq'] or a['csv']}")
                        ok = True
                        break
                    except Exception as e:  # noqa: BLE001
                        errors.append(f"{name}: {type(e).__name__} {e}")
                from_cache = not ok
                fm = db.one("SELECT * FROM feed_meta WHERE asset_id=? AND tf=?", (asset_id, tf))
            elif not fm:
                fm = None
            rows = _read(asset_id, tf, limit)
            rows, trimmed = consistent_suffix(rows, tf)
        meta = json.loads(fm["json"]) if fm else {}
        src = fm["source"] if fm else "ingen"
        last_ts = rows[-1]["ts"] if rows else None
        fr = freshness(tf, src, meta, last_ts, fm["fetched_at"] if fm else None, from_cache and bool(rows))
        if trimmed:
            fr["trimmed_bars"] = trimmed
            errors.append(f"{trimmed} äldre staplar kapades pga dataglapp (blandad/skadad historik)")
        if errors:
            fr["errors"] = errors
        if not rows:
            fr.update(state="NO_DATA", label="INGEN DATA")
        # pågående (ofullständig) sista bar?
        partial = False
        if rows:
            rs, re_ = meta.get("reg_start"), meta.get("reg_end")
            if tf in ("1d", "1wk") and rs and re_:
                partial = rs <= time.time() < re_ and rows[-1]["ts"] >= rs - 3600
            elif tf not in ("1d", "1wk"):
                partial = time.time() < rows[-1]["ts"] + TF[tf][2]
            elif fr["market_open"] is None:
                partial = time.time() - rows[-1]["ts"] < 86400 and pd.Timestamp(rows[-1]["ts"], unit="s").date() >= pd.Timestamp.now("UTC").date()
        return {"asset_id": asset_id, "tf": tf, "bars": rows, "partial_last": partial, "meta": meta, "freshness": fr}

    def quote(self, asset_id: str, force: bool = False, cache_only: bool = False) -> dict:
        """Senaste pris + dagsförändring mot förra stängda dagskursen. Hämtar små 1d/5m-anrop."""
        d = self.get_bars(asset_id, "1d", cache_only=cache_only, limit=5)
        b5 = self.get_bars(asset_id, "5m", force=force, rng="1d", cache_only=cache_only, limit=5)
        use = b5 if b5["bars"] else d
        rows = use["bars"]
        if not rows:
            return {"asset_id": asset_id, "price": None, "freshness": use["freshness"]}
        meta = use["meta"]
        drows = d["bars"]
        ref = drows[-1]["c"] if drows else None                      # senaste lagrade dagsstängning: en kurs utanför ×0,1…×10 är datafel (en verklig krasch på upp till −90 % ska fortfarande larma)

        def plausible(x):
            return isinstance(x, (int, float)) and math.isfinite(x) and x > 0 and (not ref or 0.1 <= x / ref <= 10)
        mp = meta.get("price")
        if plausible(mp):
            price, ts = mp, meta.get("price_ts") or rows[-1]["ts"]
        elif plausible(rows[-1]["c"]):
            price, ts = rows[-1]["c"], rows[-1]["ts"]                  # tidsstämpeln följer med kursen: en gammal stapelkurs blir inte "färsk"
        else:                                                          # ingen trovärdig kurs: hellre INGEN kurs (bevakningen varnar "kan inte följa stop") än gårdagens kurs märkt LIVE
            raw = mp if (isinstance(mp, (int, float)) and math.isfinite(mp) and mp > 0) else (rows[-1]["c"] if rows[-1]["c"] > 0 else None)
            return {"asset_id": asset_id, "price": None, "raw_price": raw, "ref_price": ref, "freshness": {**use["freshness"], "state": "NO_DATA", "label": "OTROVÄRDIG KURS"}}
        prev = None
        if drows:
            rs = meta.get("reg_start") or d["meta"].get("reg_start")
            before = [r for r in drows if rs and r["ts"] < rs - 3600]           # senaste stängda dagen före den senaste sessionens start (även om dagens stapel hämtades före stängning)
            if before:
                prev = before[-1]["c"]
            else:
                prev = drows[-2]["c"] if (d["partial_last"] and len(drows) > 1) else drows[-1]["c"]
                if not d["partial_last"] and math.isclose(drows[-1]["c"], price, rel_tol=1e-5) and len(drows) > 1 and use is b5:
                    prev = drows[-2]["c"]
        chg = (price / prev - 1) * 100 if prev else None
        fr = dict(use["freshness"])
        return {"asset_id": asset_id, "price": float(price), "ts": ts, "prev_close": prev, "change_pct": chg,
                "currency": meta.get("currency") or d["meta"].get("currency"), "freshness": fr}

    def symbol_quote(self, symbol: str) -> dict | None:
        """Pris för en godtycklig Yahoo-symbol (t.ex. en börshandlad produkt). None om otillgänglig."""
        if HEALTH.blocked("yahoo"):
            return None
        try:
            df, meta = fetch_yahoo(symbol, "5m", "1d")
        except Exception:  # noqa: BLE001
            return None
        p = meta.get("price") or float(df["c"].iloc[-1])
        return {"price": float(p), "ts": meta.get("price_ts") or int(df["ts"].iloc[-1]), "source": f"yahoo:{symbol}"}
