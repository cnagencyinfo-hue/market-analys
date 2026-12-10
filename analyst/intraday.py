"""Intradag-pilot (Nasdaq-terminer, 5-minutersdata): opening range breakout och VWAP-trend mot slumpad kontroll.

OBS: gratiskällan ger bara ~60 dagar 5-minutersdata. Det räcker för att bygga och testa maskineriet men INTE för att bevisa en edge:
resultaten ska läsas som en pilot med stora felmarginaler. Dagens regel: en affär per dag och strategi, avslut senast 15:55 NY-tid.
"""
from __future__ import annotations
import gzip, json
from pathlib import Path
import numpy as np
import pandas as pd

STATIC = Path(__file__).resolve().parent / "static_data" / "intraday.json.gz"
COST_PTS = 1.5            # round trip i indexpunkter (spread + avgift, MNQ-liknande). Parameter – justera efter ditt konto.
OR_BARS = 6               # första 30 minuterna (6 x 5 min)
TARGETS = (1.0, 2.0)      # mål i multiplar av risken R (R = avstånd till stop)
_C: dict = {}


def sessions(df: pd.DataFrame, min_bars: int = 70, hourly: bool = False) -> list[dict]:
    """Delar upp i ordinarie handelsdagar 09:30–16:00 New York-tid."""
    t = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert("America/New_York")
    d = df.assign(date=t.dt.date, hm=t.dt.hour * 60 + t.dt.minute)
    d = d[(d.hm >= 9 * 60) & (d.hm < 16 * 60)] if hourly else d[(d.hm >= 9 * 60 + 30) & (d.hm < 16 * 60)]
    out = []
    for day, g in d.groupby("date"):
        if len(g) < min_bars:                                    # ofullständig dag
            continue
        g = g.sort_values("ts")
        out.append({"date": str(day), **{k: g[k].values.astype(float) for k in ("o", "h", "l", "c", "v")}})
    return out


def _vwap(s: dict) -> np.ndarray:
    tp = (s["h"] + s["l"] + s["c"]) / 3
    v = np.maximum(s["v"], 1.0)
    return np.cumsum(tp * v) / np.cumsum(v)


def trade(s: dict, i: int, side: int, stop_dist: float, tgt_r: float, cost: float = COST_PTS) -> float:
    """Entry på stängning av bar i. Stop före mål samma bar. Tidsavslut sista baren. Resultat i R efter kostnad."""
    e = s["c"][i]; stop = e - side * stop_dist; tgt = e + side * tgt_r * stop_dist
    for j in range(i + 1, len(s["c"])):
        hit_stop = s["l"][j] <= stop if side > 0 else s["h"][j] >= stop
        hit_tgt = s["h"][j] >= tgt if side > 0 else s["l"][j] <= tgt
        if hit_stop:
            return (-stop_dist - cost) / stop_dist
        if hit_tgt:
            return (tgt_r * stop_dist - cost) / stop_dist
    x = s["c"][-1]
    return (side * (x - e) - cost) / stop_dist


def signal_orb(s: dict, ob: int = OR_BARS, lag: int = 6):
    """Första stängning efter öppningsintervallet utanför intervallet. Stop = andra sidan (cap 2xATR-liknande ej: intervallet självt)."""
    hi, lo = s["h"][:ob].max(), s["l"][:ob].min()
    rng = hi - lo
    if rng <= 0:
        return None
    for i in range(ob, len(s["c"]) - 2):
        if s["c"][i] > hi:
            return i, 1, rng
        if s["c"][i] < lo:
            return i, -1, rng
    return None


def signal_vwap(s: dict, ob: int = OR_BARS, lag: int = 6):
    """Trendföljande VWAP-pullback: pris över (under) VWAP och VWAP stigande (fallande); köp när priset återtar VWAP efter att ha stängt under."""
    vw = _vwap(s); rng = s["h"][:ob].max() - s["l"][:ob].min()
    if rng <= 0:
        return None
    for i in range(ob + lag, len(s["c"]) - 2):
        up = vw[i] > vw[i - lag] and s["c"][i] > vw[i] and s["c"][i - 1] <= vw[i - 1]
        dn = vw[i] < vw[i - lag] and s["c"][i] < vw[i] and s["c"][i - 1] >= vw[i - 1]
        if up:
            return i, 1, rng
        if dn:
            return i, -1, rng
    return None


STRATS = {"ORB 30 min": signal_orb, "VWAP-trend": signal_vwap}


def _control(s: dict, side: int | None, stop_dist: float, tgt: float, rng_: np.random.Generator, k: int = 60, lo: int = OR_BARS, cost: float = COST_PTS) -> float:
    n = len(s["c"]); vals = []
    for _ in range(k):
        i = int(rng_.integers(lo, n - 2)); sd = side if side is not None else int(rng_.choice([-1, 1]))
        vals.append(trade(s, i, sd, stop_dist, tgt, cost))
    return float(np.mean(vals))


def evaluate(days: list[dict], seed: int = 3, ob: int = OR_BARS, lag: int = 6, cost: float = COST_PTS) -> dict:
    rng = np.random.default_rng(seed)
    out = {}
    for name, fn in STRATS.items():
        for tgt in TARGETS:
            for dirn in ("båda", "lång", "kort"):
                rows = []
                for k, s in enumerate(days):
                    sg = fn(s, ob, lag)
                    if not sg:
                        continue
                    i, side, rg = sg
                    if dirn == "lång" and side < 0 or dirn == "kort" and side > 0:
                        continue
                    r = trade(s, i, side, rg, tgt, cost)
                    ctl = _control(s, side if dirn != "båda" else None, rg, tgt, rng, 60, ob, cost)
                    rows.append((k, r, ctl))
                if len(rows) < 5:
                    continue
                r = np.array([x[1] for x in rows]); c = np.array([x[2] for x in rows]); ex = r - c
                h = len(rows) // 2
                tt = lambda x: float(x.mean() / (x.std(ddof=1) / np.sqrt(len(x)))) if len(x) > 3 and x.std() > 0 else None
                w, l = r[r > 0].sum(), -r[r < 0].sum()
                out[f"{name}|{tgt}|{dirn}"] = {"n": len(r), "mean_r": float(r.mean()), "win": float((r > 0).mean()), "pf": float(w / l) if l > 0 else None,
                                              "control_r": float(c.mean()), "excess_r": float(ex.mean()), "t_excess": tt(ex), "excess_first": float(ex[:h].mean()), "excess_second": float(ex[h:].mean()),
                                              "ci95_r": [float(r.mean() - 1.96 * r.std(ddof=1) / np.sqrt(len(r))), float(r.mean() + 1.96 * r.std(ddof=1) / np.sqrt(len(r)))]}
    return out


def run(symbol: str = "NQ=F", rng_: str = "60d") -> dict:
    from . import marketdata
    df, _ = marketdata.fetch_yahoo(symbol, "5m", rng_)
    days = sessions(df)
    res = evaluate(days)
    return {"symbol": symbol, "days": len(days), "from": days[0]["date"], "to": days[-1]["date"], "cost_pts": COST_PTS, "results": res,
            "move": {"first": float(days[0]["o"][0]), "last": float(days[-1]["c"][-1])},
            "note": f"PILOT: bara {len(days)} handelsdagar 5-minutersdata (gratiskällans gräns). Felmarginalerna är stora; ingen slutsats om edge. Alla siffror i R (risk) efter {COST_PTS} punkters kostnad."}


def save_static(o: dict) -> None:
    STATIC.parent.mkdir(exist_ok=True)
    with gzip.open(STATIC, "wt", encoding="utf-8") as f:
        json.dump(o, f)


def table() -> dict | None:
    if "v" not in _C:
        try:
            with gzip.open(STATIC, "rt", encoding="utf-8") as f:
                _C["v"] = json.load(f)
        except Exception:
            _C["v"] = None
    return _C["v"]


# ------------------------------------------------------------------ insamling: spara 5-minutersdata varje dag så att evidensen växer
import time
from . import config, db

SYMS = {"NQ=F": "Nasdaq-100 (terminer)", "ES=F": "S&P 500 (terminer)"}
TARGET_DAYS = {"preliminärt": 120, "användbart": 250, "bra": 750}
_EVAL: dict = {}


def collect(symbols=None) -> dict:
    """Hämtar senaste 5-minutersdata och sparar nya staplar (idempotent). Första gången / efter lucka: 60 dagar bakåt, annars 5 dagar."""
    from . import marketdata
    out = {}
    import_seed()
    for sym in (symbols or SYMS):
        last = db.one("SELECT MAX(ts) AS t, COUNT(*) AS n FROM intraday WHERE sym=?", (sym,))
        gap = (not last or not last["t"]) or time.time() - last["t"] > 4 * 86400
        try:
            df, _ = marketdata.fetch_yahoo(sym, "5m", "60d" if gap else "5d")
        except Exception as e:  # noqa: BLE001
            out[sym] = f"fel: {type(e).__name__}: {e}"
            continue
        df = df[(df["ts"] % 300 == 0)]                                   # hoppa över ofullständiga staplar
        rows = [(sym, int(r.ts), float(r.o), float(r.h), float(r.l), float(r.c), float(r.v)) for r in df.itertuples()]
        before = db.one("SELECT COUNT(*) AS n FROM intraday WHERE sym=?", (sym,))["n"]
        with db.tx() as c:
            c.executemany("INSERT OR IGNORE INTO intraday(sym,ts,o,h,l,c,v) VALUES(?,?,?,?,?,?,?)", rows)
        out[sym] = db.one("SELECT COUNT(*) AS n FROM intraday WHERE sym=?", (sym,))["n"] - before
        time.sleep(1.0)
    _EVAL.clear()
    return out


SEED = Path(__file__).parent / "static_data" / "intraday_seed.csv.gz"


def import_seed() -> int:
    """Läser in den incheckade datahistoriken (idempotent). Gör att insamlingen överlever omstarter även utan persistent disk."""
    if not SEED.exists():
        return 0
    df = pd.read_csv(SEED)
    rows = [(r.sym, int(r.ts), float(r.o), float(r.h), float(r.l), float(r.c), float(r.v)) for r in df.itertuples()]
    before = db.one("SELECT COUNT(*) AS n FROM intraday")["n"]
    with db.tx() as c:
        c.executemany("INSERT OR IGNORE INTO intraday(sym,ts,o,h,l,c,v) VALUES(?,?,?,?,?,?,?)", rows)
    return db.one("SELECT COUNT(*) AS n FROM intraday")["n"] - before


def export_seed() -> int:
    rows = db.q("SELECT sym,ts,o,h,l,c,v FROM intraday ORDER BY sym,ts")
    import gzip
    import io
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as g:         # mtime=0: samma innehåll ger samma bytes (ingen tom commit varje kväll)
        g.write(pd.DataFrame(rows).to_csv(index=False).encode())
    SEED.write_bytes(buf.getvalue())
    return len(rows)


def stored_days(sym: str) -> list[dict]:
    rows = db.q("SELECT ts,o,h,l,c,v FROM intraday WHERE sym=? ORDER BY ts", (sym,))
    if not rows:
        return []
    return sessions(pd.DataFrame(rows))


def status() -> dict:
    items = []
    for sym, name in SYMS.items():
        d = stored_days(sym)
        n = len(d)
        nxt = next(((k, v) for k, v in TARGET_DAYS.items() if n < v), None)
        items.append({"sym": sym, "name": name, "days": n, "from": d[0]["date"] if d else None, "to": d[-1]["date"] if d else None,
                      "next_goal": {"label": nxt[0], "days": nxt[1], "left": nxt[1] - n} if nxt else None})
    return {"items": items, "persistent": not config.STORAGE_WARNING, "warning": config.STORAGE_WARNING,
            "goals": TARGET_DAYS, "note": "Gratiskällan lämnar ca 60 dagar bakåt. Historiken ligger incheckad i repot och fylls på dagligen av ett GitHub-jobb, så den växer även utan persistent disk."}


def evaluate_stored(sym: str = "NQ=F") -> dict | None:
    """Utvärdering på all sparad data (cachad tills nya staplar kommer). None om < 20 dagar."""
    if sym in _EVAL:
        return _EVAL[sym]
    d = stored_days(sym)
    if len(d) < 20:
        return None
    res = {"symbol": sym, "days": len(d), "from": d[0]["date"], "to": d[-1]["date"], "cost_pts": COST_PTS, "results": evaluate(d),
           "note": f"{len(d)} sparade handelsdagar. {'Tillräckligt för en preliminär bild.' if len(d) >= TARGET_DAYS['preliminärt'] else 'Fortfarande för få dagar för slutsatser.'} R = risk per affär, efter {COST_PTS} punkters kostnad."}
    _EVAL[sym] = res
    return res


def run_hourly(symbol: str = "NQ=F") -> dict:
    """Timstaplar ger ca 2 år (≈ 590 handelsdagar) från gratiskällan. Grövre upplösning: 'första timmen' (09–10 NY) som öppningsintervall."""
    from . import marketdata
    df, _ = marketdata.fetch_yahoo(symbol, "1h", "730d")
    days = sessions(df, min_bars=6, hourly=True)
    res = evaluate(days, ob=1, lag=2)
    return {"symbol": symbol, "days": len(days), "from": days[0]["date"], "to": days[-1]["date"], "cost_pts": COST_PTS, "results": res,
            "note": f"Timstaplar, {len(days)} handelsdagar (≈2 år). 'Öppningsintervall' = första timmens stapel. Grövre än 5-minutersdata men över {len(days)//48}x fler dagar än pilotens 48."}
