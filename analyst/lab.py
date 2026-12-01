"""Strategilabb: prövar flera kandidatstrategier på samma strikta sätt.

Regler för att undvika självbedrägeri:
  * Parametrar (utgångar, hålltid) är fastställda i förväg per strategi – de trimmas aldrig mot resultatet.
  * Signal på stängning t => entry på ÖPPNING t+1 (gap ingår). Stopp/mål är gapmedvetna (fyllning på öppning vid gap).
  * Tidsuppdelning: första 60 % = in-sample (visas, används inte för beslut), sista 40 % = out-of-sample (avgör).
  * Jämförelse mot slumpmässiga entries med SAMMA utgångsregel på samma tillgångar/period (permutationstest).
  * Bonferroni-korrigering: p-värdet multipliceras med antalet testade strategier.
Kostnad: round-trip `cost_pct` av priset (underliggande), dras från R.
"""
from __future__ import annotations

import time
import zlib

import numpy as np

from . import db
from .analysis import MIN_BARS
from .config import load_config
from .engine import _df
from .indicators import add_indicators, rsi

# namn: (beskrivning, stop_ATR, mål_ATR, max_hållda_barer, entry: "next_open" | "same_open")
STRATS = {
    "TREND_PULLBACK": ("Upptrend (>SMA200) + RSI14<40: köp dippen", 2.0, 3.0, 20, "next_open"),
    "BREAKOUT20": ("Stängning över 20-dagars högsta i upptrend", 2.0, 3.0, 20, "next_open"),
    "DONCHIAN55": ("Stängning över 55-dagars högsta (trendföljning)", 2.5, 5.0, 40, "next_open"),
    "RSI2_REVERSION": ("Upptrend + RSI(2)<10: kortsiktig återgång", 3.0, 1.5, 5, "next_open"),
    "GOLDEN_CROSS": ("SMA50 korsar över SMA200", 3.0, 6.0, 60, "next_open"),
    "GAP_DOWN_BUY": ("Gap ned >0,75 ATR i upptrend: köp på öppningen", 2.0, 2.0, 5, "same_open"),
    "WEEKEND_HOLD": ("Fredag, stark stängning (CLV>0,5), upptrend: håll över helgen", 3.0, 10.0, 1, "next_open"),
    "TREND_ONLY": ("Kontroll: alltid lång när pris>SMA200 (inget timing-krav)", 3.0, 6.0, 20, "next_open"),
}


def signals(d) -> dict[str, np.ndarray]:
    """Kausala signaler: sig[i] bygger enbart på data t.o.m. stängning i (undantag GAP_DOWN_BUY: även öppning i)."""
    c, h, l, o = (d[k].values for k in ("close", "high", "low", "open"))
    n = len(d)
    sma50, sma200, atr = d["sma50"].values, d["sma200"].values, d["atr"].values
    up = c > sma200
    r14 = d["rsi"].values
    r2 = rsi(d["close"], 2).values
    hh20 = d["high"].rolling(20).max().shift(1).values
    hh55 = d["high"].rolling(55).max().shift(1).values
    prev_c = np.r_[np.nan, c[:-1]]
    prev_atr = np.r_[np.nan, atr[:-1]]
    prev_up = np.r_[False, up[:-1]]
    clv = np.nan_to_num(((c - l) - (h - c)) / np.where(h - l > 0, h - l, np.nan), nan=0.0)
    fri = np.array([t.weekday() == 4 for t in d.index])
    gap = (o - prev_c) / np.where(prev_atr > 0, prev_atr, np.nan)
    cross = (sma50 > sma200) & (np.r_[np.nan, sma50[:-1]] <= np.r_[np.nan, sma200[:-1]])
    s = {
        "TREND_PULLBACK": up & (r14 < 40),
        "BREAKOUT20": up & (c > hh20),
        "DONCHIAN55": c > hh55,
        "RSI2_REVERSION": up & (r2 < 10),
        "GOLDEN_CROSS": cross,
        "GAP_DOWN_BUY": prev_up & (gap < -0.75),
        "WEEKEND_HOLD": fri & up & (clv > 0.5),
        "TREND_ONLY": up,
    }
    return {k: np.nan_to_num(v.astype(float)).astype(bool) for k, v in s.items()}


def _prod_ret(o, c, ts, j0, jend, exit_price, L, cfg) -> float:
    """Dagligen ombalanserad produkt från entry på öppning j0 till utgång: kedjad avkastning, spread, finansiering."""
    idx, prev = 1.0, float(o[j0])
    for k in range(j0, jend):
        idx *= max(0.0, 1 + L * (c[k] / prev - 1))
        prev = float(c[k])
    idx *= max(0.0, 1 + L * (exit_price / prev - 1))
    days = max(1.0, (ts[jend] - ts[j0]) / 86400)
    rt = ((cfg["lev_spread_pct"] if L > 1 else cfg["spread_pct"]) + 2 * cfg["slippage_pct"]) / 100
    return idx * (1 - rt) * (1 - ((L - 1) * cfg["financing_rate_pct"] + (cfg["product_fee_pct"] if L > 1 else 0)) / 100 / 365 * days) - 1


def simulate(o, h, l, c, j0: int, entry: float, atr: float, ks: float, kt: float, H: int, cost_pct: float):
    """Handel som startar i bar j0 med entry-pris `entry`. Returnerar (R, utgång, sista bar, utgångspris) eller None (ofullständig)."""
    stop, tgt = entry - ks * atr, entry + kt * atr
    risk = entry - stop
    if risk <= 0 or j0 + H - 1 >= len(c):
        return None
    cost_r = entry * cost_pct / 100 / risk
    for k in range(H):
        j = j0 + k
        if k > 0:                                    # gap vid öppning (inte första baren: där är entry = öppningen/stängningen)
            if o[j] <= stop:
                return (o[j] - entry) / risk - cost_r, "STOP_GAP", j, float(o[j])
            if o[j] >= tgt:
                return (o[j] - entry) / risk - cost_r, "T_GAP", j, float(o[j])
        if l[j] <= stop:                             # stop först vid samma bar (konservativt)
            return -1.0 - cost_r, "STOP", j, float(stop)
        if h[j] >= tgt:
            return (tgt - entry) / risk - cost_r, "TARGET", j, float(tgt)
    return (c[j0 + H - 1] - entry) / risk - cost_r, "TIME", j0 + H - 1, float(c[j0 + H - 1])


def trades_for(d, name: str, sig: np.ndarray, cost_pct: float, cooldown: bool = True, cfg_paper: dict | None = None) -> list[dict]:
    cfg_paper = cfg_paper or load_config()["paper"]
    desc, ks, kt, H, mode = STRATS[name]
    o, h, l, c = (d[k].values for k in ("open", "high", "low", "close"))
    atr = d["atr"].values
    ts = np.array([int(t.timestamp()) for t in d.index])
    out, free_at = [], 0
    for i in range(MIN_BARS, len(d) - 1):
        if not sig[i]:
            continue
        j0 = i if mode == "same_open" else i + 1
        if j0 < free_at or not np.isfinite(atr[i if mode == "next_open" else i - 1]):
            continue
        a = atr[i - 1] if mode == "same_open" else atr[i]
        r = simulate(o, h, l, c, j0, float(o[j0]), float(a), ks, kt, H, cost_pct)
        if r is None:
            continue
        R, why, jend, xp = r
        prod = {L: _prod_ret(o, c, ts, j0, jend, xp, L, cfg_paper) for L in (1, 5, 10, 15)}
        out.append({"i": j0, "jend": int(jend), "t": int(ts[j0]), "R": R, "out": why, "ret": xp / o[j0] - 1, "year": int(d.index[j0].year), "prod": prod})
        if cooldown:
            free_at = jend + 1
    return out


def random_trades(d, name: str, cost_pct: float, rng, n_sample: int, lo_t: int, stride: int = 3) -> list[tuple]:
    """Baslinje: entries på ALLA (glesade, deterministiskt var `stride`:e) dagar med samma utgångsregel. Ingen slump => stabila p-värden."""
    desc, ks, kt, H, mode = STRATS[name]
    o, h, l, c = (d[k].values for k in ("open", "high", "low", "close"))
    atr = d["atr"].values
    ts = np.array([int(t.timestamp()) for t in d.index])
    out = []
    for i in range(MIN_BARS, len(d) - H - 2, stride):
        if ts[i] < lo_t or not np.isfinite(atr[i]):
            continue
        j0 = i if mode == "same_open" else i + 1
        a = atr[i - 1] if mode == "same_open" else atr[i]
        r = simulate(o, h, l, c, j0, float(o[j0]), float(a), ks, kt, H, cost_pct)
        if r:
            out.append((r[0], int(d.index[j0].year)))
    return out


def run(md, asset_ids=None, split: float = 0.6, progress=None, deep: bool = False) -> dict:
    """deep=True hämtar maximal historik (Yahoo range=max) – större urval, flera marknadsregimer."""
    cfg = load_config()
    cost = cfg["risk"]["cost_pct"]
    ids = asset_ids or [a["id"] for a in db.q("SELECT id FROM assets WHERE active=1 ORDER BY sort")]
    frames, skipped = {}, {}
    for aid in ids:
        res = md.get_bars(aid, "1d", force=True, rng="max", limit=14000) if deep else md.get_bars(aid, "1d")
        rows = res["bars"][:-1] if res["partial_last"] else res["bars"]
        if len(rows) < MIN_BARS + 500:
            skipped[aid] = f"för kort historik ({len(rows)})"
            continue
        frames[aid] = add_indicators(_df(rows))
    if not frames:
        return {"ok": False, "error": "ingen tillgång med tillräcklig historik", "skipped": skipped}
    t_all = [int(t.timestamp()) for d in frames.values() for t in d.index[MIN_BARS:]]
    t_split = int(np.quantile(t_all, split))
    rng = np.random.default_rng(zlib.crc32(b"lab"))
    n_tests = len(STRATS)
    rows = []
    for name, (desc, ks, kt, H, mode) in STRATS.items():
        if progress:
            progress(name)
        ins, oos, base, all_tr, all_base = [], [], [], [], []
        per_asset = {}
        for aid, d in frames.items():
            tr = trades_for(d, name, signals(d)[name], cost)
            a_ins = [t for t in tr if t["t"] < t_split]
            a_oos = [t for t in tr if t["t"] >= t_split]
            ins += a_ins
            oos += a_oos
            if a_oos:
                per_asset[aid] = float(np.mean([t["R"] for t in a_oos]))
            base += random_trades(d, name, cost, rng, max(40, len(a_oos) * 3), t_split)
            alltr = [dict(t, asset=aid) for t in tr]
            all_tr += alltr
            rb = random_trades(d, name, cost, rng, 0, 0, stride=5)
            all_base += [(R, y, aid) for R, y in rb]
        R_in = np.array([t["R"] for t in ins])
        R_oo = np.array([t["R"] for t in oos])
        row = {"name": name, "desc": desc, "exit": {"stop_atr": ks, "target_atr": kt, "max_bars": H, "entry": mode},
               "n_in": len(R_in), "avg_R_in": float(R_in.mean()) if len(R_in) else None, "n_oos": len(R_oo)}
        if len(R_oo) >= 10 and base:
            base = [b[0] if isinstance(b, tuple) else b for b in base]
            B = np.array(base)
            boot = [rng.choice(R_oo, len(R_oo)).mean() for _ in range(2000)]
            perm = np.array([rng.choice(B, len(R_oo)).mean() for _ in range(4000)])
            p = float((perm >= R_oo.mean()).mean())
            row.update(avg_R_oos=float(R_oo.mean()), ci95=[float(np.quantile(boot, .025)), float(np.quantile(boot, .975))], baseline_R=float(B.mean()),
                       p_raw=p, p_bonf=min(1.0, p * n_tests), win_rate=float((R_oo > 0).mean()),
                       target_rate=float(np.mean([t["out"] in ("TARGET", "T_GAP") for t in oos])),
                       stop_rate=float(np.mean([t["out"] in ("STOP", "STOP_GAP") for t in oos])),
                       gap_stop_rate=float(np.mean([t["out"] == "STOP_GAP" for t in oos])),
                       median_ret_pct=float(np.median([t["ret"] for t in oos]) * 100),
                       assets_positive=int(sum(v > 0 for v in per_asset.values())), assets_n=len(per_asset))
            years = sorted({t["year"] for t in all_tr})
            row["by_year"] = {str(y): {"n": sum(1 for t in all_tr if t["year"] == y), "R": float(np.mean([t["R"] for t in all_tr if t["year"] == y])),
                                       "baseline_R": float(np.mean([b[0] for b in all_base if b[1] == y])) if any(b[1] == y for b in all_base) else None}
                              for y in years if sum(1 for t in all_tr if t["year"] == y) >= 3}
            groups = {}
            for aid in frames:
                g = db.one("SELECT grp FROM assets WHERE id=?", (aid,))["grp"]
                groups.setdefault(g, []).append(aid)
            row["by_group"] = {g: {"n": sum(1 for t in oos_all if t["asset"] in ids_), "R": float(np.mean([t["R"] for t in oos_all if t["asset"] in ids_]))}
                               for g, ids_ in groups.items() for oos_all in [[t for t in all_tr if t["t"] >= t_split]] if any(t["asset"] in ids_ for t in oos_all)}
            row["product_oos"] = {str(L): {"mean_pct": float(np.mean([t["prod"][L] for t in oos]) * 100), "median_pct": float(np.median([t["prod"][L] for t in oos]) * 100),
                                           "p_loss_50": float(np.mean([t["prod"][L] <= -0.5 for t in oos])), "worst_pct": float(np.min([t["prod"][L] for t in oos]) * 100)} for L in (1, 5, 10, 15)}
        rows.append(row)
    for r in rows:
        r["verdict"] = ("OTILLRÄCKLIGT" if r.get("p_bonf") is None else
                        "FÖRDEL (preliminär)" if r["avg_R_oos"] > 0 and r["p_bonf"] <= 0.10 and r["n_oos"] >= 30 else "INGEN BEVISAD FÖRDEL")
    out = {"ok": True, "ts": int(time.time()), "assets": list(frames), "skipped": skipped, "split_ts": t_split, "n_tests": n_tests, "strategies": rows,
           "deep": deep, "rules": "Parametrar fasta i förväg; entry nästa öppning; gapmedvetna utgångar; OOS = sista 40 %; Bonferroni över antalet strategier; jämförelse mot slumpade entries."}
    db.x("INSERT INTO research_runs(ts,kind,json) VALUES(?,?,?)", (out["ts"], "lab", db.dumps(out)))
    return out


def latest() -> dict | None:
    import json
    r = db.one("SELECT json FROM research_runs WHERE kind='lab' ORDER BY id DESC LIMIT 1")
    return json.loads(r["json"]) if r else None
