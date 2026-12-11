"""Bevis: walk-forward-test, slumpjämförelse och produktnivå. Svarar på frågan "har reglerna en fördel – eller är det tur?".

Förhandsbestämt godkännandekriterium (ändras inte efter att resultatet setts):
  n(out-of-sample) >= 30  OCH  snitt-R > 0 efter kostnader  OCH  p <= 0.10 mot slumpmässiga entries med samma plan-generering.
Annars är beskedet 'EJ BEVISAD' eller 'OTILLRÄCKLIGT UNDERLAG'. Resultatet är ett test mot historik, inte en garanti.
"""
from __future__ import annotations

import time
import zlib

import numpy as np

from . import db
from .analysis import ENTRY, MIN_BARS, _plan, _simulate, classify, evaluate, prepare
from .config import load_config
from .engine import _df

LEVS = (1, 2, 5, 10, 15)
GRID = [{"score_entry": s, "rr_entry": r} for s in (55.0, 65.0, 75.0) for r in (1.5, 2.0, 2.5)]
CRIT = {"min_n": 30, "max_p": 0.10}
STATE = {"running": False, "progress": "", "error": None}


def _product_ret(closes, ts, i, j, exit_price, L, cfg) -> float:
    idx, prev = 1.0, closes[i]
    for k in range(i + 1, j):
        idx *= max(0.0, 1 + L * (closes[k] / prev - 1))
        prev = closes[k]
    idx *= max(0.0, 1 + L * (exit_price / prev - 1))
    days = max(1.0, (ts[j] - ts[i]) / 86400)
    rt = (cfg["lev_spread_pct"] + 2 * cfg["slippage_pct"]) / 100 if L > 1 else (cfg["spread_pct"] + 2 * cfg["slippage_pct"]) / 100
    idx *= (1 - rt) * (1 - ((L - 1) * cfg["financing_rate_pct"] + (cfg["product_fee_pct"] if L > 1 else 0)) / 100 / 365 * days)
    return idx - 1


def features(d, cost_pct: float, cfg: dict, horizon: int = 30) -> list[dict]:
    closes = d["close"].values
    ts = (d.index.astype("int64") // 10**9).values if hasattr(d.index, "astype") else None
    ts = np.array([int(t.timestamp()) for t in d.index])
    rows = []
    for i in range(MIN_BARS, len(d) - 1):
        a = evaluate(d, i, cost_pct)
        # alla jämförelser går in vid dagens stängning (annars fylls limit-planer under marknaden "gratis" i baslinjen)
        pl = a["plan"] if a["confirmed"] else _plan(a["close"], a["atr"], a["supports"], a["resistances"], True, cost_pct, 0.0, 1.0)
        o = _simulate(d, i, pl, horizon)
        if o is None:
            continue
        row = {"i": i, "t": int(ts[i]), "score": a["score"], "conf": a["confirmed"], "down": a["downtrend"], "rr": pl["rr_net"], "rsi": a["raw_rsi"],
               "R": o["R"], "out": o["out"], "gap": bool(o.get("gap"))}
        if a["score"] >= 50 and a["confirmed"] and not a["downtrend"]:
            row["prod"] = {L: _product_ret(closes, ts, i, o["j"], o["exit"], L, cfg) for L in LEVS}
        rows.append(row)
    return rows


def _select(rows: list[dict], params: dict, cooldown: int = 10) -> list[dict]:
    P = {"score_watch": 45.0, **params}
    out, last = [], -10**9
    for r in sorted(rows, key=lambda r: r["i"]):
        if classify(r["score"], r["conf"], r["rr"], r["down"], r["rsi"], P) == ENTRY and r["i"] - last >= cooldown:
            out.append(r)
            last = r["i"]
    return out


def _mean(x):
    return float(np.mean(x)) if len(x) else None


def run(md, asset_ids: list[str] | None = None, horizon: int = 30, deep: bool = False) -> dict:
    cfg_all = load_config()
    cost, cfg = cfg_all["risk"]["cost_pct"], cfg_all["paper"]
    ids = asset_ids or [a["id"] for a in db.q("SELECT id FROM assets WHERE active=1 ORDER BY sort")]
    per, skipped = {}, {}
    for n, aid in enumerate(ids):
        STATE["progress"] = f"{aid} ({n + 1}/{len(ids)})"
        try:
            res = md.get_bars(aid, "1d", force=True, rng="max", limit=14000) if deep else md.get_bars(aid, "1d")
            rows = res["bars"][:-1] if res["partial_last"] else res["bars"]
            if len(rows) < MIN_BARS + 300:
                skipped[aid] = f"för kort historik ({len(rows)} barer)"
                continue
            per[aid] = features(prepare(_df(rows)), cost, cfg, horizon)
        except Exception as e:  # noqa: BLE001
            skipped[aid] = f"{type(e).__name__}: {e}"
    if not per:
        return {"ok": False, "error": "ingen tillgång med tillräcklig historik", "skipped": skipped}
    allt = [r["t"] for rs in per.values() for r in rs]
    t0, t1 = min(allt), max(allt)
    edges = np.linspace(t0, t1 + 1, 7)                                   # 6 tidsblock; expanderande träning, nästa block test
    fold_res, oos, oos_pop = [], [], []
    for k in range(2, 6):
        tr_lo, tr_hi, te_lo, te_hi = edges[0], edges[k], edges[k], edges[k + 1]
        best, best_avg = None, -1e9
        for P in GRID:
            tr = [r for rs in per.values() for r in _select([x for x in rs if tr_lo <= x["t"] < tr_hi], P)]
            if len(tr) >= 15 and _mean([r["R"] for r in tr]) > best_avg:
                best, best_avg = P, _mean([r["R"] for r in tr])
        chosen = best or {"score_entry": 65.0, "rr_entry": 2.0}
        te, pop = [], []
        for rs in per.values():
            seg = [x for x in rs if te_lo <= x["t"] < te_hi]
            te += _select(seg, chosen)
            pop += [x for x in seg[::10]]                               # glesad population (undvik överlapp)
        fold_res.append({"fold": k, "params": chosen, "train_avg_R": None if best is None else best_avg, "test_n": len(te), "test_avg_R": _mean([r["R"] for r in te]),
                         "from": int(te_lo), "to": int(te_hi), "params_fallback": best is None})
        oos += te
        oos_pop += pop
    n = len(oos)
    Rs = np.array([r["R"] for r in oos]) if n else np.array([])
    rng = np.random.default_rng(zlib.crc32(b"research"))
    out = {"ok": True, "ts": int(time.time()), "assets": list(per), "skipped": skipped, "n_oos": n, "horizon_days": horizon, "folds": fold_res,
           "deep": deep, "criteria": CRIT, "history_from": int(t0), "history_to": int(t1), "n_population": len(oos_pop)}
    if n:
        boot = [rng.choice(Rs, n).mean() for _ in range(3000)]
        pop = np.array([r["R"] for r in oos_pop])
        perm = [rng.choice(pop, n).mean() for _ in range(5000)] if len(pop) else []
        p = float((np.array(perm) >= Rs.mean()).mean()) if perm else None
        out.update(avg_R=float(Rs.mean()), ci95=[float(np.quantile(boot, 0.025)), float(np.quantile(boot, 0.975))],
                   hit_t1=sum(r["out"] == "T1" for r in oos) / n, stopped=sum(r["out"] == "STOP" for r in oos) / n,
                   gap_through_stop=sum(r["out"] == "STOP" and r["gap"] for r in oos) / n,
                   baseline_avg_R=float(pop.mean()) if len(pop) else None, p_value=p, edge_vs_baseline=float(Rs.mean() - pop.mean()) if len(pop) else None)
        prod = {}
        for L in LEVS:
            v = np.array([r["prod"][L] for r in oos if "prod" in r])
            if len(v):
                prod[str(L)] = {"n": len(v), "mean_pct": float(v.mean() * 100), "median_pct": float(np.median(v) * 100), "win_rate": float((v > 0).mean()),
                                "p_loss_50": float((v <= -0.5).mean()), "worst_pct": float(v.min() * 100)}
        out["product"] = prod
    ok_n = n >= CRIT["min_n"]
    if not ok_n:
        out["verdict"], out["verdict_text"] = "OTILLRÄCKLIGT", f"Bara {n} out-of-sample-affärer (krav ≥ {CRIT['min_n']}). Inga slutsatser kan dras."
    elif out["avg_R"] > 0 and out.get("p_value") is not None and out["p_value"] <= CRIT["max_p"]:
        out["verdict"], out["verdict_text"] = "PRELIMINÄRT_OK", (f"Snitt {out['avg_R']:+.2f}R out-of-sample (p={out['p_value']:.2f} mot slumpad entry). Preliminärt – historik är ingen garanti.")
    else:
        out["verdict"], out["verdict_text"] = "EJ_BEVISAD", (f"Ingen statistiskt säkerställd fördel: snitt {out['avg_R']:+.2f}R, p={out.get('p_value')}. Handla inte med riktiga pengar på dessa regler.")
    db.x("INSERT INTO research_runs(ts,kind,json) VALUES(?,?,?)", (out["ts"], "walkforward", db.dumps(out)))
    return out


def latest() -> dict | None:
    import json
    r = db.one("SELECT json FROM research_runs WHERE kind='walkforward' ORDER BY id DESC LIMIT 1")
    return json.loads(r["json"]) if r else None


def readiness(md, fwd: dict | None = None) -> dict:
    """Checklista innan riktiga pengar. Alla kriterier bestäms i förväg. Pappershandel går inte längre att göra i appen: Framåttestet (live-signaler sedan teststart,
    utvärderade utan efterhandsurval) och beviskortet (överskott mot slumpköp) ersätter den."""
    from . import positions, risk
    res = latest()
    tot = ((fwd or {}).get("total") or {}).get("1") or {}
    n_closed = int(tot.get("closed") or 0)
    sv = db.setting("edge_cache", None)
    rows = (sv or {}).get("rows") or []
    holm = [r for r in rows if r.get("holm")]
    checks = [
        {"id": "research", "label": "Walk-forward-test: fördel out-of-sample (n≥30, snitt-R>0, p≤0,10)", "ok": bool(res and res.get("verdict") == "PRELIMINÄRT_OK"),
         "detail": (res or {}).get("verdict_text", "Inget test körts ännu.")},
        {"id": "fwd_n", "label": "Framåttest: minst 30 avslutade live-affärer (utan hävstång)", "ok": n_closed >= 30, "detail": f"{n_closed} avslutade"},
        {"id": "edge", "label": "Beviskortet: minst en strategi klarar korrigering för många tester mot slumpköp", "ok": bool(holm),
         "detail": ("klarar: " + ", ".join(f"{r['cls']}/{r['name']}" for r in holm)) if holm else ("ingen klarar än" if rows else "bevisprövningen har inte körts")},
    ]
    return {"ready": all(c["ok"] for c in checks), "checks": checks,
            "note": "Kriterierna är förhandsbestämda. 'Redo' betyder inte att förlust är osannolik – börja med små belopp och låg hävstång."}
