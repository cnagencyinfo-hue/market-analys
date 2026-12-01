"""Prognosmotor. Alla siffror kommer från historiska data via bootstrap – aldrig från en språkmodell.

Två separata saker visas och märks tydligt:
  1. Osäkerhetskon: kvantiler (10/50/90) från block-bootstrap av historiska avkastningar (neutral drift).
  2. Scenarier: SCHEMATISKA banor mellan verifierade nivåer (nuvarande kurs -> mål / stop).
     Sannolikheterna är modellens andel bootstrap-banor som når målet före stop (stängningsbaserat, approximation).
Ingen av dem är en prisprognos med säkerhet.
"""
from __future__ import annotations

import zlib
from datetime import datetime, timedelta, timezone

import numpy as np

N_PATHS = 3000
BLOCK = 5


def _future_times(last_ts: int, n: int) -> list[int]:
    t = datetime.fromtimestamp(last_ts, tz=timezone.utc)
    out = []
    while len(out) < n:
        t += timedelta(days=1)
        if t.weekday() < 5:
            out.append(int(t.timestamp()))
    return out


def build(d, a: dict, asset_id: str) -> dict:
    close = d["close"].values
    last_ts = int(d.index[-1].timestamp())
    price = float(close[-1])
    plan = a["plan"]
    active = a["status"] in ("MÖJLIG ENTRY", "BEVAKA")
    H = int(min(max(plan["horizon_bars"], 10), 40)) if active else 15
    r = np.diff(np.log(close[-751:]))
    wd = np.array([t.weekday() for t in d.index[-len(r):]])
    fin = np.isfinite(r)
    r, wd = r[fin], wd[fin]
    if len(r) < 100:
        return {"asset_id": asset_id, "available": False, "reason": "för kort historik för bootstrap"}
    r = r - r.mean()  # neutral drift: ingen inbyggd riktning
    # skala mot senaste volatilitet (EWMA) så konen speglar nuläget
    lam = 0.94
    w = lam ** np.arange(len(r))[::-1]
    ew = np.sqrt((w * r ** 2).sum() / w.sum())
    r = r * np.clip(ew / r.std(), 0.6, 1.6)
    rng = np.random.default_rng(zlib.crc32(asset_id.encode()) ^ last_ts)
    nb = -(-H // BLOCK)
    starts = rng.integers(0, len(r) - BLOCK, size=(N_PATHS, nb))
    idx = (starts[:, :, None] + np.arange(BLOCK)).reshape(N_PATHS, -1)[:, :H]
    rr = r[idx]
    # första steget: dag-av-veckan-betingat (t.ex. måndag efter fredagsstängning inkluderar helggapet)
    nxt_wd = datetime.fromtimestamp(_future_times(last_ts, 1)[0], tz=timezone.utc).weekday()
    cand = r[wd == nxt_wd]
    first_cond = len(cand) >= 30
    if first_cond:
        rr[:, 0] = rng.choice(cand, size=N_PATHS)
    paths = price * np.exp(np.cumsum(rr, axis=1))
    q10, q50, q90 = (np.quantile(paths, q, axis=0) for q in (0.10, 0.50, 0.90))
    times = _future_times(last_ts, H)
    out = {
        "asset_id": asset_id, "available": True, "base_ts": last_ts, "base_price": price, "horizon_bars": H,
        "times": times,
        "cone": {"p10": q10.tolist(), "p50": q50.tolist(), "p90": q90.tolist()},
        "scenarios": [], "probabilities": None, "confirm": [], "invalidate": [],
        "method": f"Block-bootstrap ({N_PATHS} banor, block {BLOCK} dagar) på historiska dagsavkastningar, neutral drift, "
                  "volatilitet skalad mot senaste EWMA. Stängningsbaserad approximation; ignorerar gap, nyheter och regimskiften.",
        "disclaimer": "Sannolikhetsbaserade scenarier – inte säkra prisprognoser.",
        "first_step_weekday_conditional": bool(first_cond), "first_step_weekday": int(nxt_wd),
    }
    if not active:
        out["note"] = "Inget aktivt handelsscenario (status " + a["status"] + "). Endast osäkerhetskon visas."
        return out
    t1, stop = plan["t1"], plan["stop"]
    hit_t1 = (paths >= t1)
    hit_st = (paths <= stop)
    f_t1 = np.where(hit_t1.any(1), hit_t1.argmax(1), 10**6)
    f_st = np.where(hit_st.any(1), hit_st.argmax(1), 10**6)
    p_t1 = float(((f_t1 < f_st) & (f_t1 < 10**6)).mean())
    p_st = float(((f_st < f_t1) & (f_st < 10**6)).mean())
    out["probabilities"] = {"t1_first": p_t1, "stop_first": p_st, "neither": 1 - p_t1 - p_st,
                            "basis": "bootstrap-modell från dagens kurs (inte från entry-nivån), stängningsbaserat"}
    k_up = int(np.clip(np.ceil((t1 - price) / (0.5 * a["atr"])), 3, H)) if t1 > price else 3
    k_dn = int(np.clip(np.ceil((price - stop) / (0.5 * a["atr"])), 3, H)) if stop < price else 3

    def path(target, k):
        pts = [{"t": last_ts, "p": price}]
        for s in range(1, k + 1):
            pts.append({"t": times[s - 1], "p": float(price + (target - price) * s / k)})
        return pts

    out["scenarios"] = [
        {"id": "main", "label": "Huvudscenario: uppgång mot Target 1", "color": "#2ecc8f", "points": path(t1, k_up),
         "probability": p_t1, "kind": "schematic",
         "note": "Schematisk bana, inte en prognos av exakt väg. Sannolikhet = bootstrap-modell."},
        {"id": "alt", "label": "Alternativt scenario: fortsatt nedgång mot stop", "color": "#ff5c6c", "points": path(stop, k_dn),
         "probability": p_st, "kind": "schematic", "note": "Schematisk bana mot stop-nivån."},
    ]
    if a["status"] == "BEVAKA":
        out["confirm"].append({"id": "confirm", "label": "Bekräftas om stängning över", "price": float(d["high"].iloc[-1])})
    if a["resistances"]:
        out["confirm"].append({"id": "breakout", "label": "Utbrott över motstånd", "price": a["resistances"][0][0]})
    out["invalidate"].append({"id": "stop", "label": "Analysen ogiltig vid stängning under", "price": float(stop)})
    if a["supports"]:
        out["invalidate"].append({"id": "support_1", "label": "Brott av stöd", "price": a["supports"][0][0]})
    return out
