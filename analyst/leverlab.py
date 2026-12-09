"""Lärlabb: samma insats på varje köptillfälle, alla hävstångsnivåer × alla hålltider (ingen stop vs stop). Visar vad som är lönsamt – och vad som sprängs."""
from __future__ import annotations
import gzip, json, collections
from pathlib import Path
import numpy as np
from . import db, playbook, strategies

LEVS = (1, 2, 3, 4, 5, 10, 15, 20)
HOLDS = (1, 2, 3, 5, 10, 20)
STOPS = (None, 2.0)                  # None = ingen stop, bara fast hålltid; 2,0 = stop 2 ATR på underliggande
STATIC = Path(__file__).resolve().parent / "static_data" / "leverlab.json.gz"
_C: dict = {}


def _cs(a: dict, L: int) -> np.ndarray:
    x = 1 + L * a["r"]
    return np.cumsum(np.where(x > 1e-9, np.log(np.maximum(x, 1e-9)), -50.0))


def _stats(x: np.ndarray, stake: float = 5000.0) -> dict:
    x = np.asarray(x, float)
    gl = np.log(np.maximum(1 + x, 0.01))
    w, l = x[x > 0].sum(), -x[x < 0].sum()
    return {"n": int(len(x)), "mean": float(x.mean()), "median": float(np.median(x)), "win": float((x > 0).mean()),
            "p5": float(np.quantile(x, .05)), "wiped": float((x <= -0.9).mean()), "growth": float(gl.mean()),
            "pf": float(w / l) if l > 0 else None, "kr_mean": float(stake * x.mean()), "kr_total": float(stake * x.sum()), "best": float(x.max()), "worst": float(x.min())}


def run(progress=None) -> dict:
    cfg = __import__("analyst.config", fromlist=["load_config"]).load_config()["paper"]
    acc = collections.defaultdict(lambda: {"all": [], "tr": [], "te": []})
    rows = db.q("SELECT id,grp FROM assets")
    maxh = max(HOLDS)
    for k, r in enumerate(rows):
        a = playbook.load_asset(r["id"])
        if a is None:
            continue
        cls = playbook.asset_class(r["grp"]); n = len(a["c"]); cut = int(n * 0.6)
        sets = {"slump": np.zeros(n, bool)}
        sets["slump"][::5] = True
        for key, *_ in strategies.CLASS_STRATS.get(cls, []):
            with np.errstate(all="ignore"):
                sets[key] = np.asarray(strategies.STRATS[key]["fn"](a, strategies._prep(a)), bool)
        css = {L: _cs(a, L) for L in LEVS}
        for sname, sig in sets.items():
            E = strategies._entries(sig, n, a["atr"])
            E = E[E + maxh < n]
            if len(E) < 3:
                continue
            for H in HOLDS:
                for st in STOPS:
                    if st is None:
                        kx = np.full(len(E), H); px = a["c"][E + H]
                    else:
                        kx, px = playbook.exits(a, E, st, 99.0, H)
                    for L in LEVS:
                        ret = playbook.product_returns(a, css[L], L, E, kx, px, cfg)
                        d = acc[(cls, sname, L, H, st)]
                        d["all"].append(ret); d["tr"].append(ret[E < cut]); d["te"].append(ret[E >= cut])
        if progress and k % 25 == 0:
            progress(f"{k}/{len(rows)}")
    cells = {}
    for (cls, sname, L, H, st), d in acc.items():
        if not d["all"]:
            continue
        al = np.concatenate(d["all"])
        if len(al) < 30:
            continue
        te, tr = np.concatenate(d["te"]), np.concatenate(d["tr"])
        cells[f"{cls}|{sname}|{L}|{H}|{'' if st is None else st}"] = {**_stats(al), "mean_tr": float(tr.mean()) if len(tr) else None, "mean_te": float(te.mean()) if len(te) else None,
                                                                  "growth_te": float(np.log(np.maximum(1 + te, 0.01)).mean()) if len(te) else None}
    return {"levs": list(LEVS), "holds": list(HOLDS), "cells": cells,
            "note": "Tillväxt = snitt av ln(1+resultat) per affär med golv vid −99 % – det som händer med ditt kapital när du upprepar samma insats. Samma insats på varje affär. 'slump' = köp var 5:e dag utan strategi (visar bara marknadens drift). Resultat efter spread, avgifter och finansiering. Gamla data – ingen garanti framåt."}


def save_static(out: dict) -> None:
    STATIC.parent.mkdir(exist_ok=True)
    with gzip.open(STATIC, "wt", encoding="utf-8") as f:
        json.dump(out, f)


def table() -> dict | None:
    if "v" not in _C:
        try:
            with gzip.open(STATIC, "rt", encoding="utf-8") as f:
                _C["v"] = json.load(f)
        except Exception:
            _C["v"] = None
    return _C["v"]
