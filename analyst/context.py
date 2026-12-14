"""Föregående dagar och gap (natt/helg). Allt kausalt: använder bara barer t.o.m. bar i.

Gap_t = öppning_t / stängning_(t-1) - 1. Stängningsläge (CLV) = ((C-L)-(H-C))/(H-L) i [-1,1]:
nära +1 = stängde vid dagens högsta, nära -1 = vid dagens lägsta.
Statistiken är empirisk för tillgången själv (inga antaganden om normalfördelning).
"""
from __future__ import annotations

import numpy as np


def _clv(h, l, c):
    rng = np.where(h - l > 0, h - l, np.nan)
    return np.nan_to_num(((c - l) - (h - c)) / rng, nan=0.0)


def build(d, i: int, lookback: int = 1000) -> dict:
    idx = d.index
    o, h, l, c = (d[k].values for k in ("open", "high", "low", "close"))
    lo = max(1, i - lookback)
    gaps = o[lo:i + 1] / c[lo - 1:i] - 1
    clv_all = _clv(h, l, c)
    clv_prev = clv_all[lo - 1:i]                               # föregående dags stängningsläge
    weekend = np.asarray((idx[lo:i + 1] - idx[lo - 1:i]).days) >= 3   # första sessionen efter helg
    ok = np.isfinite(gaps)
    gaps, clv_prev, weekend = gaps[ok], clv_prev[ok], weekend[ok]

    def pct(a, q):
        return float(np.quantile(a, q) * 100) if len(a) >= 20 else None

    def bucket(v):
        return "stark" if v > 0.4 else "svag" if v < -0.4 else "neutral"

    today_clv = float(clv_all[i])
    b = bucket(today_clv)
    in_b = np.array([bucket(v) == b for v in clv_prev])
    sel = gaps[in_b]
    wk = gaps[weekend]
    is_fri = idx[i].weekday() == 4
    last_days = []
    for k in range(max(1, i - 2), i + 1):
        last_days.append({"t": int(idx[k].timestamp()), "date": f"{idx[k]:%Y-%m-%d}", "o": float(o[k]), "h": float(h[k]), "l": float(l[k]), "c": float(c[k]),
                          "ret_pct": float((c[k] / c[k - 1] - 1) * 100), "gap_pct": float((o[k] / c[k - 1] - 1) * 100), "clv": float(clv_all[k])})
    return {
        "last_days": last_days, "today_clv": today_clv, "close_type": b, "next_is_weekend": bool(is_fri),
        "next_gap": {
            "bucket_mean_pct": float(sel.mean() * 100) if len(sel) >= 30 else None, "bucket_n": int(len(sel)),
            "bucket_p5_pct": pct(sel, 0.05),
            "weekend_mean_pct": float(wk.mean() * 100) if len(wk) >= 20 else None, "weekend_p5_pct": pct(wk, 0.05), "weekend_p95_pct": pct(wk, 0.95), "weekend_n": int(len(wk)),
            "all_p5_pct": pct(gaps, 0.05), "all_p95_pct": pct(gaps, 0.95), "all_n": int(len(gaps)),
        },
        "_gaps": gaps, "_weekend": weekend,
    }


def stop_gap_prob(ctx: dict, stop_dist: float) -> dict:
    """Empirisk sannolikhet att nästa öppning gappar förbi stop-avståndet (andel historiska gap ≤ -avstånd)."""
    g, w = ctx["_gaps"], ctx["_weekend"]
    return {"all": float((g <= -stop_dist).mean()) if len(g) >= 20 else None,
            "weekend": float((g[w] <= -stop_dist).mean()) if w.sum() >= 20 else None}


def public(ctx: dict) -> dict:
    return {k: v for k, v in ctx.items() if not k.startswith("_")}
