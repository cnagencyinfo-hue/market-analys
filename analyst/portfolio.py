"""Trendföljning över många marknader med riskbaserad storlek (tidsserie-momentum, TSMOM).

Förhandsfastställda regler (trimmas ALDRIG mot resultatet):
  * Signal per marknad = medelvärdet av tecknet på avkastningen över 63, 126 och 252 handelsdagar (3/6/12 mån), i [-1, +1].
  * Storlek = signal * (mål-volatilitet 10 %) / (EWMA-volatilitet, 60 dagar, fördröjd ett dygn) / antal aktiva marknader, tak 3x per marknad.
  * Ombalansering på sista handelsdagen varje månad, vikterna gäller från NÄSTA handelsdag (ingen framåtblick).
  * Kostnad: 0,05 % av omsatt belopp per sida (≈0,1 % tur och retur). Daglig avkastning över ±25 % behandlas som dataglapp/kontraktsrullning och nollas.
Varianter: A) lång/kort, B) lång/kontant (som en vanlig köpare), C) KONTROLL: alltid lång med samma riskskalning, D) lika vikt köp-och-behåll.
Kontrollen C skiljer trendtimingen från riskskalningen: tillför A/B något utöver C?
"""
from __future__ import annotations

import time

import numpy as np
import pandas as pd

from . import db
from .marketdata import consistent_suffix

LOOKBACKS = (63, 126, 252)
TARGET_VOL = 0.10
VOL_SPAN = 60
MAX_LEV = 3.0
COST_ONE_WAY = 0.0005
OUTLIER = 0.25
TRADING_DAYS = 252


def load_closes(ids: list[str]) -> tuple[pd.DataFrame, dict]:
    cols, notes = {}, {}
    for aid in ids:
        rows = db.q("SELECT ts,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts", (aid,))
        rows, cut = consistent_suffix([{"ts": r["ts"], "c": r["c"]} for r in rows], "1d")
        if len(rows) < 800:
            notes[aid] = f"för kort ({len(rows)} barer)"
            continue
        s = pd.Series([r["c"] for r in rows], index=pd.to_datetime([r["ts"] for r in rows], unit="s").normalize())
        cols[aid] = s[~s.index.duplicated(keep="last")]
        if cut:
            notes[aid] = f"{cut} äldre barer kapade (dataglapp)"
    df = pd.DataFrame(cols).sort_index()
    return df, notes


def clean_returns(closes: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    r = closes.ffill(limit=5).pct_change(fill_method=None)
    bad = (r.abs() > OUTLIER)
    n = int(bad.sum().sum())
    r = r.mask(bad, 0.0)
    return r, n


def ewma_vol(r: pd.DataFrame) -> pd.DataFrame:
    return (r.ewm(span=VOL_SPAN, min_periods=40).std() * np.sqrt(TRADING_DAYS)).shift(1)   # fördröjd: inget dagens-info


def trend_signal(closes: pd.DataFrame, lookbacks=LOOKBACKS) -> pd.DataFrame:
    c = closes.ffill(limit=5)
    parts = [np.sign(c / c.shift(L) - 1.0) for L in lookbacks]
    return sum(parts) / len(parts)                                                           # t.o.m. dag t; används först dag t+1


def _month_end_mask(idx: pd.DatetimeIndex) -> pd.Series:
    s = pd.Series(idx, index=idx)
    return s.groupby([idx.year, idx.month]).transform("max") == s


def target_weights(sig: pd.DataFrame, vol: pd.DataFrame, valid: pd.DataFrame, long_only=False, always_long=False) -> pd.DataFrame:
    s = pd.DataFrame(1.0, index=sig.index, columns=sig.columns) if always_long else sig.copy()
    if long_only and not always_long:
        s = s.clip(lower=0.0)
    ok = valid & vol.notna() & (vol > 0) & s.notna()
    lev = (TARGET_VOL / vol).clip(upper=MAX_LEV)
    n = ok.sum(axis=1).replace(0, np.nan)
    w = (s * lev).where(ok, 0.0).div(n, axis=0).fillna(0.0)
    return w


def run_strategy(r: pd.DataFrame, w_target: pd.DataFrame, rebalance: str = "monthly") -> tuple[pd.Series, dict]:
    mask = _month_end_mask(r.index) if rebalance == "monthly" else pd.Series(True, index=r.index)
    w = w_target.where(mask).ffill().fillna(0.0).shift(1).fillna(0.0)                       # beslut vid stängning, gäller nästa dag
    gross = (w * r.fillna(0.0)).sum(axis=1)
    turnover = w.diff().abs().sum(axis=1).fillna(0.0)
    net = gross - COST_ONE_WAY * turnover
    return net, {"turnover_per_year": float(turnover.sum() / (len(r) / TRADING_DAYS)), "gross_exposure": float(w.abs().sum(axis=1).mean()),
                 "net_exposure": float(w.sum(axis=1).mean())}


def stats(ret: pd.Series, scale_to_vol: float | None = None) -> dict:
    r = ret.dropna()
    if scale_to_vol and r.std() > 0:
        r = r * (scale_to_vol / (r.std() * np.sqrt(TRADING_DAYS)))             # endast för jämförbar visning (efterhandsskalning)
    eq = (1 + r).cumprod()
    yrs = len(r) / TRADING_DAYS
    dd = (eq / eq.cummax() - 1)
    yearly = r.groupby(r.index.year).apply(lambda x: float((1 + x).prod() - 1))
    return {"cagr": float(eq.iloc[-1] ** (1 / yrs) - 1), "vol": float(r.std() * np.sqrt(TRADING_DAYS)),
            "sharpe": float(r.mean() / r.std() * np.sqrt(TRADING_DAYS)) if r.std() > 0 else 0.0, "max_dd": float(dd.min()),
            "calmar": float((eq.iloc[-1] ** (1 / yrs) - 1) / abs(dd.min())) if dd.min() < 0 else None,
            "worst_year": float(yearly.min()), "best_year": float(yearly.max()), "pos_years": float((yearly > 0).mean()), "years": round(yrs, 1)}


def block_bootstrap_diff(a: np.ndarray, b: np.ndarray, n_boot: int = 2000, block: int = 20, seed: int = 11) -> dict:
    """Parat blockbootstrap av skillnaden i Sharpe (a minus b). Bevarar autokorrelation/volatilitetskluster inom block."""
    rng = np.random.default_rng(seed)
    n = len(a)
    nb = -(-n // block)
    diffs = np.empty(n_boot)
    for k in range(n_boot):
        st = rng.integers(0, n - block, size=nb)
        idx = (st[:, None] + np.arange(block)).ravel()[:n]
        x, y = a[idx], b[idx]
        diffs[k] = (x.mean() / x.std() - y.mean() / y.std()) * np.sqrt(TRADING_DAYS)
    obs = (a.mean() / a.std() - b.mean() / b.std()) * np.sqrt(TRADING_DAYS)
    return {"diff": float(obs), "ci95": [float(np.quantile(diffs, .025)), float(np.quantile(diffs, .975))], "p_one_sided": float((diffs <= 0).mean())}


def evaluate(closes: pd.DataFrame, lookbacks=LOOKBACKS, label: str = "") -> dict:
    r, n_out = clean_returns(closes)
    valid = closes.notna() & closes.shift(max(lookbacks)).notna()
    vol = ewma_vol(r)
    sig = trend_signal(closes, lookbacks)
    A, ia = run_strategy(r, target_weights(sig, vol, valid))
    B, ib = run_strategy(r, target_weights(sig, vol, valid, long_only=True))
    C, ic = run_strategy(r, target_weights(sig, vol, valid, always_long=True))
    nvalid = valid.sum(axis=1).replace(0, np.nan)
    D, idd = run_strategy(r, (valid.astype(float).div(nvalid, axis=0)).fillna(0.0))
    start = A.index[(A != 0).values.argmax()]
    per = {"A_lang_kort": A, "B_lang_kontant": B, "C_kontroll_alltid_lang_riskskalad": C, "D_lika_vikt_kop_och_behall": D}
    per = {k: v[v.index >= start] for k, v in per.items()}
    out = {"label": label, "start": str(start.date()), "end": str(A.index[-1].date()), "markets": list(closes.columns), "n_markets": closes.shape[1], "outliers_zeroed": n_out,
           "lookbacks": list(lookbacks), "variants": {}, "info": {"A": ia, "B": ib, "C": ic, "D": idd}}
    for k, v in per.items():
        out["variants"][k] = {"raw": stats(v), "at_10pct_vol": stats(v, 0.10)}
    a, b, c_ = per["A_lang_kort"].values, per["B_lang_kontant"].values, per["C_kontroll_alltid_lang_riskskalad"].values
    out["tests"] = {"A_vs_kontroll": block_bootstrap_diff(a, c_), "B_vs_kontroll": block_bootstrap_diff(b, c_)}
    mid = per["A_lang_kort"].index[len(per["A_lang_kort"]) // 2]
    out["halves"] = {k: {"first": stats(v[v.index < mid])["sharpe"], "second": stats(v[v.index >= mid])["sharpe"]} for k, v in per.items()}
    out["split_date"] = str(mid.date())
    out["episodes"] = {}
    for name, (lo, hi) in {"2008 krisen (okt 2007–mar 2009)": ("2007-10-01", "2009-03-09"), "2020 covid (feb–mar)": ("2020-02-18", "2020-03-23"),
                           "2022 (hela året)": ("2022-01-01", "2022-12-31"), "2000–2002 teknikraschen": ("2000-03-01", "2002-10-09")}.items():
        res = {}
        for k, v in per.items():
            seg = v[(v.index >= lo) & (v.index <= hi)]
            if len(seg) > 20:
                eq = (1 + seg * (0.10 / (v.std() * np.sqrt(TRADING_DAYS)))).cumprod()
                res[k] = {"return": float(eq.iloc[-1] - 1), "max_dd": float((eq / eq.cummax() - 1).min())}
        if res:
            out["episodes"][name] = res
    return out


def sensitivity(closes: pd.DataFrame) -> dict:
    """Alla förhandsvalda lookbacks redovisas – ingen väljs ut."""
    res = {}
    for name, lb in {"3 mån (63)": (63,), "6 mån (126)": (126,), "12 mån (252)": (252,), "blandning 3/6/12": LOOKBACKS}.items():
        e = evaluate(closes, lb)
        res[name] = {"A_sharpe": e["variants"]["A_lang_kort"]["raw"]["sharpe"], "B_sharpe": e["variants"]["B_lang_kontant"]["raw"]["sharpe"],
                     "C_sharpe": e["variants"]["C_kontroll_alltid_lang_riskskalad"]["raw"]["sharpe"], "p_A": e["tests"]["A_vs_kontroll"]["p_one_sided"], "p_B": e["tests"]["B_vs_kontroll"]["p_one_sided"]}
    return res


def run(ids: list[str], subsets: dict[str, list[str]] | None = None) -> dict:
    closes, notes = load_closes(ids)
    out = {"ok": True, "ts": int(time.time()), "notes": notes, "full": evaluate(closes, label="alla marknader"), "sensitivity": sensitivity(closes), "subsets": {}}
    for name, sub in (subsets or {}).items():
        cols = [c for c in sub if c in closes.columns]
        if len(cols) >= 2:
            out["subsets"][name] = evaluate(closes[cols], label=name)
    db.x("INSERT INTO research_runs(ts,kind,json) VALUES(?,?,?)", (out["ts"], "portfolio", db.dumps(out)))
    return out
