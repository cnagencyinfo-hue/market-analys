"""Rangordning av bolag för swing-handel: vilka egenskaper förutsäger faktiskt bättre utveckling de närmaste veckorna?

Metod (förhandsfastställd, trimmas inte mot resultatet):
  * Egenskaper beräknas kausalt per bolag och dag. Mål = avkastning h dagar framåt MINUS mediankursen i samma marknadsgrupp samma dag
    (marknadsjusterat – vi mäter urval av bolag, inte marknadens riktning).
  * IC = rangkorrelation mellan egenskap och marknadsjusterad framtida avkastning, per dag (varje 5:e handelsdag). Konfidens via blockbootstrap.
  * Val av egenskaper sker ENDAST på första halvan av tiden (krav |t| >= 3 pga många tester). Utvärdering sker på andra halvan som de aldrig sett.
  * Träffsäkerhet = andel utvalda bolag (översta decilen) som slår sin marknadsgrupp efter 0,1 % kostnad, mot 50 % för slump.
Varning: universum = dagens storbolag (urvalsbias – överlevare). Relativa jämförelser inom universum dämpar men eliminerar inte det.
"""
from __future__ import annotations

import time

import numpy as np
import pandas as pd

from . import db
from .marketdata import consistent_suffix

HORIZONS = (5, 10, 20)
STEP = 5
COST = 0.001
T_MIN = 3.0
FEATURES = {  # namn -> (beskrivning, naturligt tecken i litteraturen: bara information, inget som används vid val)
    "mom_12_1": "12 mån avkastning, exkl. senaste månaden", "mom_6_1": "6 mån avkastning, exkl. senaste månaden", "mom_3_1": "3 mån avkastning, exkl. senaste månaden",
    "ret_1m": "senaste månadens avkastning (kortsiktig återgång?)", "ret_1w": "senaste veckans avkastning", "high_52w": "avstånd till 52-veckors högsta",
    "trend200": "pris relativt 200-dagars snitt", "trend50": "pris relativt 50-dagars snitt", "ma_cross": "50- relativt 200-dagars snitt", "rsi14": "RSI (14)",
    "vol_60": "volatilitet (60 d)", "vol_surge": "volymökning (20 d mot 120 d)", "pullback_20": "avstånd till 20-dagars högsta", "up_days": "andel uppdagar senaste 20", "ret_5_20": "kortsiktig acceleration (5 d minus 20 d)",
}


def load_panel(ids: list[str]) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    cl, vo, grp = {}, {}, {}
    for aid in ids:
        rows = db.q("SELECT ts,c,v FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts", (aid,))
        rows, _ = consistent_suffix([{"ts": r["ts"], "c": r["c"], "v": r["v"]} for r in rows], "1d")
        if len(rows) < 900:
            continue
        idx = pd.to_datetime([r["ts"] for r in rows], unit="s").normalize()
        s = pd.Series([r["c"] for r in rows], index=idx)
        v = pd.Series([r["v"] for r in rows], index=idx)
        cl[aid], vo[aid] = s[~s.index.duplicated(keep="last")], v[~v.index.duplicated(keep="last")]
        grp[aid] = (db.one("SELECT grp FROM assets WHERE id=?", (aid,)) or {"grp": "?"})["grp"]
    return pd.DataFrame(cl).sort_index(), pd.DataFrame(vo).sort_index(), grp


def features(c: pd.DataFrame, v: pd.DataFrame) -> dict[str, pd.DataFrame]:
    c = c.ffill(limit=5)
    r = c.pct_change(fill_method=None)
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    return {
        "mom_12_1": c.shift(21) / c.shift(252) - 1, "mom_6_1": c.shift(21) / c.shift(126) - 1, "mom_3_1": c.shift(21) / c.shift(63) - 1,
        "ret_1m": c / c.shift(21) - 1, "ret_1w": c / c.shift(5) - 1, "high_52w": c / c.rolling(252).max() - 1,
        "trend200": c / c.rolling(200).mean() - 1, "trend50": c / c.rolling(50).mean() - 1, "ma_cross": c.rolling(50).mean() / c.rolling(200).mean() - 1,
        "rsi14": 100 - 100 / (1 + up / dn), "vol_60": r.rolling(60).std() * np.sqrt(252), "vol_surge": v.rolling(20, min_periods=10).mean() / v.rolling(120, min_periods=60).mean(),
        "pullback_20": c / c.rolling(20).max() - 1, "up_days": (r > 0).rolling(20).mean().where(r.notna()), "ret_5_20": (c / c.shift(5) - 1) - (c / c.shift(20) - 1),
    }


def forward_relative(c: pd.DataFrame, h: int, grp: dict) -> pd.DataFrame:
    fwd = c.shift(-h) / c - 1
    out = fwd.copy()
    for g in set(grp.values()):
        cols = [a for a in c.columns if grp.get(a) == g]
        out[cols] = fwd[cols].sub(fwd[cols].median(axis=1), axis=0)                       # marknadsjusterat inom gruppen
    return out


def _rank_rows(df: pd.DataFrame) -> np.ndarray:
    return df.rank(axis=1, pct=True).values


def _ic_series(feat: pd.DataFrame, target: pd.DataFrame, dates, grp: dict) -> pd.Series:
    """Spearman-IC per datum, medelvärde över grupper (viktat efter antal bolag)."""
    ics, ws = [], []
    for g in sorted(set(grp.values())):
        cols = [a for a in feat.columns if grp.get(a) == g]
        if len(cols) < 8:
            continue
        f, t = feat.loc[dates, cols], target.loc[dates, cols]
        ok = f.notna() & t.notna()
        f, t = f.where(ok), t.where(ok)
        rf, rt = f.rank(axis=1), t.rank(axis=1)
        rf = rf.sub(rf.mean(axis=1), axis=0)
        rt = rt.sub(rt.mean(axis=1), axis=0)
        ic = (rf * rt).sum(axis=1) / np.sqrt((rf ** 2).sum(axis=1) * (rt ** 2).sum(axis=1))
        n = ok.sum(axis=1)
        ic[n < 8] = np.nan
        ics.append(ic)
        ws.append(n)
    if not ics:
        return pd.Series(dtype=float)
    W = pd.concat(ws, axis=1).fillna(0)
    I = pd.concat(ics, axis=1)
    return (I.fillna(0) * W).sum(axis=1) / W.where(I.notna()).sum(axis=1)


def _boot_mean(x: np.ndarray, block: int, n_boot: int = 1500, seed: int = 3) -> tuple[float, float, float]:
    x = x[np.isfinite(x)]
    n = len(x)
    if n < 20:
        return float("nan"), float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    nb = -(-n // block)
    m = np.empty(n_boot)
    for k in range(n_boot):
        st = rng.integers(0, max(1, n - block), size=nb)
        m[k] = x[(st[:, None] + np.arange(block)).ravel()[:n]].mean()
    se = m.std()
    return float(x.mean()), float(x.mean() / se) if se > 0 else float("nan"), float(se)


def study(ids: list[str]) -> dict:
    c, v, grp = load_panel(ids)
    F = features(c, v)
    dates_all = c.index[260::STEP]
    mid = dates_all[len(dates_all) // 2]
    is_dates = dates_all[dates_all < mid]
    oos_dates = dates_all[dates_all >= mid]
    out = {"ok": True, "ts": int(time.time()), "n_stocks": c.shape[1], "groups": {g: sum(1 for x in grp.values() if x == g) for g in set(grp.values())},
           "from": str(c.index[0].date()), "to": str(c.index[-1].date()), "split": str(mid.date()), "n_dates": len(dates_all), "table": {}, "selected": {}}
    targets = {h: forward_relative(c, h, grp) for h in HORIZONS}
    for h in HORIZONS:
        blk = max(2, -(-h // STEP) + 2)
        rows = {}
        for name in FEATURES:
            ic_is = _ic_series(F[name], targets[h], is_dates, grp).values
            ic_oo = _ic_series(F[name], targets[h], oos_dates, grp).values
            m1, t1, _ = _boot_mean(ic_is, blk)
            m2, t2, _ = _boot_mean(ic_oo, blk)
            rows[name] = {"ic_is": m1, "t_is": t1, "ic_oos": m2, "t_oos": t2}
        out["table"][str(h)] = rows
        sel = {n: (1.0 if r["ic_is"] > 0 else -1.0) for n, r in rows.items() if np.isfinite(r["t_is"]) and abs(r["t_is"]) >= T_MIN}
        out["selected"][str(h)] = sel
    # sammansatt poäng per horisont: bara egenskaper valda på första halvan; utvärderas på andra halvan
    out["composite"] = {}
    for h in HORIZONS:
        sel = out["selected"][str(h)]
        res = {"features": sel, "n_features": len(sel)}
        if sel:
            score = None
            for n, sgn in sel.items():
                z = F[n].rank(axis=1, pct=True) * sgn
                score = z if score is None else score + z
            score = score / len(sel)
            tgt = targets[h]
            recs = []
            for dts in oos_dates:
                for g in sorted(set(grp.values())):
                    cols = [a for a in c.columns if grp.get(a) == g]
                    s, t = score.loc[dts, cols].dropna(), tgt.loc[dts, cols]
                    t = t.reindex(s.index).dropna()
                    s = s.reindex(t.index)
                    if len(s) < 20 or np.isnan(t).all():
                        continue
                    k = max(2, int(len(s) * 0.10))
                    top, bot = s.nlargest(k).index, s.nsmallest(k).index
                    recs.append({"date": dts, "top": float(t[top].mean()), "bot": float(t[bot].mean()), "top_hit": float((t[top] - COST > 0).mean()), "n": len(s)})
            if recs:
                R = pd.DataFrame(recs).groupby("date").mean(numeric_only=True)
                blk = max(2, -(-h // STEP) + 2)
                mt, tt, _ = _boot_mean(R["top"].values - COST, blk)
                mh, th, _ = _boot_mean(R["top_hit"].values - 0.5, blk)
                ms, ts_, _ = _boot_mean((R["top"] - R["bot"]).values - 2 * COST, blk)
                res.update({"oos_dates": len(R), "top_rel_return_net": mt, "t_top": tt, "hit_rate": mh + 0.5, "t_hit": th, "spread_net": ms, "t_spread": ts_,
                            "hit_ci95": [mh + 0.5 - 1.96 * (abs(mh) / abs(th) if th and np.isfinite(th) else 0), mh + 0.5 + 1.96 * (abs(mh) / abs(th) if th and np.isfinite(th) else 0)]})
        out["composite"][str(h)] = res
    verdict = "INGEN BEVISAD FÖRDEL"
    for h, r in out["composite"].items():
        if r.get("t_top") is not None and r["t_top"] >= 2.0 and r["top_rel_return_net"] > 0 and r.get("hit_rate", 0) > 0.52:
            verdict = "FÖRDEL (preliminär)"
    out["verdict"] = verdict
    db.x("INSERT INTO research_runs(ts,kind,json) VALUES(?,?,?)", (out["ts"], "ranker", db.dumps(out)))
    return out
