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


def sessions(df: pd.DataFrame) -> list[dict]:
    """Delar upp i ordinarie handelsdagar 09:30–16:00 New York-tid."""
    t = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert("America/New_York")
    d = df.assign(date=t.dt.date, hm=t.dt.hour * 60 + t.dt.minute)
    d = d[(d.hm >= 9 * 60 + 30) & (d.hm < 16 * 60)]
    out = []
    for day, g in d.groupby("date"):
        if len(g) < 70:                                          # ofullständig dag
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


def signal_orb(s: dict):
    """Första stängning efter öppningsintervallet utanför intervallet. Stop = andra sidan (cap 2xATR-liknande ej: intervallet självt)."""
    hi, lo = s["h"][:OR_BARS].max(), s["l"][:OR_BARS].min()
    rng = hi - lo
    if rng <= 0:
        return None
    for i in range(OR_BARS, len(s["c"]) - 2):
        if s["c"][i] > hi:
            return i, 1, rng
        if s["c"][i] < lo:
            return i, -1, rng
    return None


def signal_vwap(s: dict):
    """Trendföljande VWAP-pullback: pris över (under) VWAP och VWAP stigande (fallande); köp när priset återtar VWAP efter att ha stängt under."""
    vw = _vwap(s); rng = s["h"][:OR_BARS].max() - s["l"][:OR_BARS].min()
    if rng <= 0:
        return None
    for i in range(OR_BARS + 6, len(s["c"]) - 2):
        up = vw[i] > vw[i - 6] and s["c"][i] > vw[i] and s["c"][i - 1] <= vw[i - 1]
        dn = vw[i] < vw[i - 6] and s["c"][i] < vw[i] and s["c"][i - 1] >= vw[i - 1]
        if up:
            return i, 1, rng
        if dn:
            return i, -1, rng
    return None


STRATS = {"ORB 30 min": signal_orb, "VWAP-trend": signal_vwap}


def _control(s: dict, side: int | None, stop_dist: float, tgt: float, rng_: np.random.Generator, k: int = 60) -> float:
    n = len(s["c"]); vals = []
    for _ in range(k):
        i = int(rng_.integers(OR_BARS, n - 2)); sd = side if side is not None else int(rng_.choice([-1, 1]))
        vals.append(trade(s, i, sd, stop_dist, tgt))
    return float(np.mean(vals))


def evaluate(days: list[dict], seed: int = 3) -> dict:
    rng = np.random.default_rng(seed)
    out = {}
    for name, fn in STRATS.items():
        for tgt in TARGETS:
            for dirn in ("båda", "lång", "kort"):
                rows = []
                for k, s in enumerate(days):
                    sg = fn(s)
                    if not sg:
                        continue
                    i, side, rg = sg
                    if dirn == "lång" and side < 0 or dirn == "kort" and side > 0:
                        continue
                    r = trade(s, i, side, rg, tgt)
                    ctl = _control(s, side if dirn != "båda" else None, rg, tgt, rng)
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
