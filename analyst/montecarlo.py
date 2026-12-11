"""Monte Carlo / bootstrap: slumpa fram tusentals "år" av affärer ur strategins faktiska utfall (de sista 40 % av historiken).

Visar spridningen – inte bara snittet: andel förlustår, risk att tappa halva kapitalet, drawdown. Gamla data, ingen garanti framåt.
"""
from __future__ import annotations
import gzip, json
from pathlib import Path
import numpy as np
from . import db, playbook, strategies
from .config import load_config

LEVS = (1, 2, 3, 5, 10)
STATIC = Path(__file__).resolve().parent / "static_data" / "mc.json.gz"
MAXN = 6000
_C: dict = {}


def build() -> dict:
    cfg = load_config()["paper"]
    acc: dict = {}
    for r in db.q("SELECT id,grp FROM assets"):
        cls = playbook.asset_class(r["grp"])
        if not strategies.CLASS_STRATS.get(cls):
            continue
        a = playbook.load_asset(r["id"])
        if a is None:
            continue
        n = len(a["c"]); cut = int(n * 0.6)
        css = {L: np.cumsum(np.where(1 + L * a["r"] > 1e-9, np.log(np.maximum(1 + L * a["r"], 1e-9)), -50.0)) for L in LEVS}
        for key, stop, tgt, hold in strategies.CLASS_STRATS[cls]:
            with np.errstate(all="ignore"):
                sig = np.asarray(strategies.STRATS[key]["fn"](a, strategies._prep(a)), bool)
            E = strategies._entries(sig, n, a["atr"])
            E = E[E >= cut]
            if not len(E):
                continue
            kx, px = playbook.exits(a, E, stop, tgt, hold)
            mi = playbook.month_index(a["ts"][E])
            for L in LEVS:
                ret = playbook.product_returns(a, css[L], L, E, kx, px, cfg)
                d = acc.setdefault(f"{cls}|{key}|{L}", {"r": [], "m": []})
                d["r"] += [round(float(x), 4) for x in ret]; d["m"] += [int(x) for x in mi]
    rng = np.random.default_rng(1)
    out = {}
    for k, d in acc.items():
        if len(d["r"]) > MAXN:
            ix = rng.choice(len(d["r"]), MAXN, replace=False)
            d = {"r": [d["r"][i] for i in ix], "m": [d["m"][i] for i in ix]}
        out[k] = d
    return {"samples": out, "note": "Affärsutfall från de sista 40 % av historiken (efter spread, slippage och finansiering, före courtage). Valda strategier – se Bevis."}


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


def options() -> list[dict]:
    t = table() or {}
    return [{"key": k, "n": len(v["r"])} for k, v in (t.get("samples") or {}).items()]


def simulate(ret: np.ndarray, frac: float, n_trades: int, sims: int = 10000, months: np.ndarray | None = None, seed: int = 11) -> dict:
    """Ett år = n_trades affärer i slumpad ordning; varje affär sätter `frac` av aktuellt kapital. months != None => månadsblock (bevarar klustring)."""
    rng = np.random.default_rng(seed)
    ret = np.asarray(ret, float)
    if months is None:
        idx = rng.integers(0, len(ret), size=(sims, n_trades))
    else:
        order = {}
        for i, m in enumerate(months):
            order.setdefault(int(m), []).append(i)
        groups = [np.array(v) for v in order.values()]
        idx = np.empty((sims, n_trades), dtype=int)
        for s in range(sims):
            row = []
            while len(row) < n_trades:
                row += list(groups[rng.integers(0, len(groups))])
            idx[s] = row[:n_trades]
    eq = np.cumprod(1 + frac * ret[idx], axis=1)
    peak = np.maximum.accumulate(np.concatenate([np.ones((sims, 1)), eq], axis=1), axis=1)[:, 1:]
    dd = (eq / peak - 1).min(axis=1)
    fin = eq[:, -1] - 1
    q = lambda x, p: float(np.quantile(x, p))
    return {"sims": sims, "n_trades": n_trades, "frac": frac, "median": q(fin, .5), "p5": q(fin, .05), "p95": q(fin, .95), "mean": float(fin.mean()),
            "loss_years": float((fin < 0).mean()), "lose_half": float((eq.min(axis=1) <= 0.5).mean()), "lose_30": float((dd <= -0.3).mean()),
            "dd_median": q(dd, .5), "dd_p95": q(dd, .05), "ruin": float((eq.min(axis=1) <= 0.1).mean())}
