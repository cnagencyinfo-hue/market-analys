"""Framåttest: 3 veckor med alla köplägen, inriktning (index/råvaror/aktier), utvärdering.

Tillståndslöst och därför robust mot att Render startar om: strategierna är deterministiska funktioner av tidigare dagsstaplar,
så vi *spelar upp* vilka köpsignaler som skulle ha utlösts sedan startdatumet och simulerar varje affär med samma regler
(stop/mål/tid, gapmedvetet, kostnader) som backtesten. Inget behöver sparas – bara startdatumet i config.json ("forward").
Affären öppnas på signaldagens stängning (samma som backtesten); verkligt pris nästa öppning loggas separat som slipp.
Ingen order läggs någonsin – detta är en utvärdering av systemets signaler, inte din handel.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

import numpy as np

from . import db, playbook, strategies
from .config import load_config
from .marketdata import consistent_suffix

LEVS = (1, 3, 5, 10)


def window() -> dict:
    f = load_config().get("forward") or {"start": "2026-12-10", "days": 21}
    start = int(datetime.strptime(f["start"], "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    days = int(f.get("days", 21))
    now = int(time.time())
    return {"start_ts": start, "start": f["start"], "days": days, "end_ts": start + days * 86400, "day": max(0, min(days, (now - start) // 86400 + 1)) if now >= start else 0,
            "started": now >= start, "finished": now >= start + days * 86400}


def _simulate(a: dict, e: int, stop_atr: float, tgt_atr: float, hold: int, cfg: dict) -> dict:
    """En affär från signalstapel e. Gapmedveten: öppnar marknaden förbi stop/mål fylls den på öppningen; stop före mål samma dag."""
    n = len(a["c"])
    c, o, h, l, atr = a["c"], a["o"], a["h"], a["l"], a["atr"][e]
    stop, tgt = c[e] - stop_atr * atr, c[e] + tgt_atr * atr
    kx, px, reason, state = None, None, None, "öppen"
    for k in range(1, hold + 1):
        i = e + k
        if i >= n:
            break
        if o[i] <= stop:
            kx, px, reason = k, o[i], "stop (gap)"
        elif o[i] >= tgt:
            kx, px, reason = k, o[i], "mål (gap)"
        elif l[i] <= stop:
            kx, px, reason = k, stop, "stop"
        elif h[i] >= tgt:
            kx, px, reason = k, tgt, "mål"
        elif k == hold:
            kx, px, reason = k, c[i], "tid"
        if kx:
            state = "stängd"
            break
    if not kx:                                           # ännu öppen: värdera på senaste stängning
        kx = n - 1 - e
        if kx < 1:
            return {"state": "ny", "bars": 0}
        px, reason = c[n - 1], "öppen"
    sl = slice(e, e + kx + 1)
    s = {k: a[k][sl] for k in ("ts", "o", "h", "l", "c", "r", "atr")}
    cs = playbook.lev_tables({"r": s["r"]})
    rets = {}
    for L in LEVS:
        rets[L] = float(playbook.product_returns({"c": s["c"], "ts": s["ts"]}, cs[L], L, np.array([0]), np.array([kx]), np.array([px]), cfg)[0])
    nxt = float(o[e + 1]) if e + 1 < n else None
    return {"state": state, "reason": reason, "bars": kx, "exit_px": float(px), "ret": rets, "stop": float(stop), "target": float(tgt),
            "next_open_slip": (float(nxt / c[e] - 1) if nxt else None)}


def trades(since_ts: int | None = None, until_ts: int | None = None) -> list[dict]:
    """Alla affärer som tillgångarnas strategier skulle ha utlöst i fönstret."""
    since = since_ts if since_ts is not None else window()["start_ts"]
    cfg = load_config()["paper"]
    t = strategies.table() or {}
    out = []
    for aid, pk in (t.get("per_asset") or {}).items():
        if not pk.get("validated"):
            continue
        rows = db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts", (aid,))
        rows, _ = consistent_suffix(rows, "1d")
        if len(rows) < 300:
            continue
        a = strategies.arrays(rows)
        p = strategies._prep(a)
        n = len(a["c"])
        for alt in strategies._alts(pk):
            with np.errstate(all="ignore"):
                sig = np.asarray(strategies.STRATS[alt["strategy"]]["fn"](a, p), bool)
            ok = sig.copy()
            ok[:252] = False
            ok &= np.isfinite(a["atr"])
            E = np.where(ok)[0]
            keep, last = [], -10**9
            for e in E:                                    # samma 5-dagars avstånd som i backtesten
                if e - last >= strategies.GAP:
                    keep.append(e)
                    last = e
            for e in keep:
                if a["ts"][e] < since or (until_ts and a["ts"][e] > until_ts):
                    continue
                sim = _simulate(a, e, alt["stop_atr"], alt["target_atr"], alt["hold"], cfg)
                if sim.get("state") == "ny":
                    sim = {"state": "ny", "bars": 0, "ret": {L: 0.0 for L in LEVS}, "reason": "ny", "exit_px": float(a["c"][e]), "next_open_slip": None}
                out.append({"asset_id": aid, "name": pk["name"], "cls": pk["cls"], "strategy": alt["strategy"], "strategy_name": strategies.STRATS[alt["strategy"]]["name"],
                            "signal_ts": int(a["ts"][e]), "entry": float(a["c"][e]), "uptrend": bool(a["c"][e] > a["sma200"][e]) if np.isfinite(a["sma200"][e]) else None,
                            "atr_pct": float(a["atr"][e] / a["c"][e] * 100), "weekday": int(datetime.fromtimestamp(a["ts"][e], timezone.utc).weekday()),
                            "stop_atr": alt["stop_atr"], "target_atr": alt["target_atr"], "hold": alt["hold"], **sim})
    out.sort(key=lambda x: x["signal_ts"])
    return out


def _agg(ts: list[dict], lev: int) -> dict:
    cl = [x for x in ts if x["state"] == "stängd"]
    mt = [x for x in ts if x["state"] in ("stängd", "öppen")]
    r = np.array([x["ret"][lev] for x in cl]) if cl else np.array([])
    m = np.array([x["ret"][lev] for x in mt]) if mt else np.array([])
    return {"signals": len(ts), "days": len({x["signal_ts"] // 86400 for x in ts}), "closed": len(cl), "open": sum(1 for x in ts if x["state"] == "öppen"),
            "win": float((r > 0).mean()) if len(r) else None, "mean": float(r.mean()) if len(r) else None, "median": float(np.median(r)) if len(r) else None,
            "worst": float(r.min()) if len(r) else None, "best": float(r.max()) if len(r) else None, "mean_incl_open": float(m.mean()) if len(m) else None,
            "stops": sum(1 for x in cl if x["reason"].startswith("stop")), "targets": sum(1 for x in cl if x["reason"].startswith("mål")), "timeouts": sum(1 for x in cl if x["reason"] == "tid")}


KNOWN_ISSUES = [
    "Strategierna valdes efter att resultaten setts bland 22 (datasnokning) – bara framåtresultat kan bekräfta dem.",
    "Aktieurvalet är dagens storbolag (överlevnadsbias): historiken är för snäll mot aktier.",
    "Backtesten köper på signaldagens stängning; i verkligheten fylls du oftast nästa dag (slipp redovisas separat).",
    "Gratis Render sover och glömmer lagrade data – därför spelas signalerna upp från marknadsdata i stället för att sparas.",
    "Kursdata från Yahoo kan vara fördröjd/saknas för vissa marknader; dagsstapeln för 'idag' kan ändras före stängning.",
    "Hävstångsprodukter räknas som dagligen ombalanserade med uppskattade kostnader; verkliga certifikat har egen spread/finansiering.",
    "Affärer på samma dag korrelerar (marknaden rör sig tillsammans) – antalet affärer är inte antalet oberoende observationer.",
    "Råvaror saknar bevisad strategi och ger inga signaler; inriktningen blir därför index/aktier.",
]


def report() -> dict:
    w = window()
    ts = trades(w["start_ts"]) if w["started"] else []
    eco = (strategies.table() or {}).get("economics") or {}
    by_cls, by_strat = {}, {}
    for cls in sorted({x["cls"] for x in ts}):
        sub = [x for x in ts if x["cls"] == cls]
        by_cls[cls] = {str(L): _agg(sub, L) for L in LEVS}
    for k in sorted({x["strategy"] for x in ts}):
        sub = [x for x in ts if x["strategy"] == k]
        by_strat[k] = {"name": strategies.STRATS[k]["name"], **{str(L): _agg(sub, L) for L in (1, 5)}}
    vs = []
    for k, v in by_cls.items():
        for key in {x["strategy"] for x in ts if x["cls"] == k}:
            sub = [x for x in ts if x["cls"] == k and x["strategy"] == key]
            ex = eco.get(f"{k}|{key}|5")
            ag = _agg(sub, 5)
            vs.append({"cls": k, "strategy": key, "name": strategies.STRATS[key]["name"], "live_n": ag["closed"], "live_mean": ag["mean"], "live_win": ag["win"],
                       "backtest_mean": ex["mean"] if ex else None, "backtest_win": ex["win"] if ex else None,
                       "signal_days": ag["days"], "enough": ag["closed"] >= 30 and ag["days"] >= 8})
    tot = {str(L): _agg(ts, L) for L in LEVS}
    notes = []
    if not w["started"]:
        notes.append(f"Testet startar {w['start']}.")
    elif not ts:
        notes.append("Inga köpsignaler hittills – det är normalt: strategierna är selektiva (index ca 3 signaler per marknad och år).")
    if ts and any(x["strategy"] == "manadsskifte" for x in ts) and tot["5"]["days"] < 8:
        notes.append(f"Alla affärer kommer från bara {tot['5']['days']} signaldagar – de flesta marknader rör sig likadant samma dag, så antalet oberoende observationer är {tot['5']['days']}, inte {tot['5']['signals']}. Månadsskifte kan i 3 veckor bara bli ett enda test.")
    if ts and tot["5"]["closed"] < 30:
        notes.append(f"Bara {tot['5']['closed']} avslutade affärer – för få för slutsatser (minst ca 30 behövs, och helst fler veckor).")
    return {"window": w, "trades": ts, "total": tot, "by_class": by_cls, "by_strategy": by_strat, "vs_backtest": vs, "notes": notes, "known_issues": KNOWN_ISSUES,
            "by_weekday": {str(d): sum(1 for x in ts if x["weekday"] == d) for d in range(5)}}
