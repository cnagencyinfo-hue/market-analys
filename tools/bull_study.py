"""Studie: volatilitetsstyrd hävstång för dagliga BULL-certifikat (FÖRHANDSREGISTRERAD 2026-12-12, innan någon data kördes).

FRÅGA
  Om du håller en daglig BULL och väljer hävstång efter hur orolig marknaden är (lägre hävstång när den väntade volatiliteten är hög,
  högre när den är låg) – växer kapitalet mer än med samma hävstång hela tiden, efter byteskostnader, på data som reglerna aldrig sett?
  Bakgrund: Moreira & Muir (2017) "Volatility-Managed Portfolios"; för dagligt ombalanserade produkter minskar dessutom nötningen
  L(L−1)/2·σ² mest just när σ är hög.

METOD (låst)
  • Dagliga stängningskurser per tillgång (index, råvaror, aktier i appens universum). |r| > 35 % räknas som dataglapp (0).
  • Väntad volatilitet σ̂_t = EWMA (λ = 0,94) av avkastningar t.o.m. dagen FÖRE (ingen framtidsläckage).
  • Träning: allt före 2013-01-01. Test: 2013-01-01 → slut. Krav: ≥ 750 dagar i varje del.
  • Konstant: L_c varje dag (L_c ∈ {2, 3, 5}).
  • Styrd: L_t = min(k·L_c·σ*/σ̂_t, 2·L_c), avrundad till närmaste produkt i menyn {0, 1, 1.5, 2, 3, 4, 5, 7, 10, 15}; σ* = median σ̂ i träningen;
    k väljs i TRÄNINGEN så att snitthävstången där = L_c (rättvis jämförelse: samma genomsnittliga risk).
  • Kontroll "blandad": samma hävstångsnivåer som Styrd men med månadsblocken i slumpad ordning (testar om det är TIMINGEN som ger effekten).
  • Kostnader: finansiering ((L−1)·ränta + avgift)/365·1,4 per handelsdag; byte av produkt = lev_spread + 2·slippage (config); in/ut ur kassa hälften.
    Bytesband (tillagt 2026-12-12 efter prov på SYNTETISK data, före riktig data): produkten byts bara när målhävstången avviker ×1,5
    från nuvarande (eller till/från kassa) – utan band blev det 20–25 byten/år och spreaden åt upp allt.
    Kassa ger 0 % (försiktigt). Dagsförlust golvas vid −99 %. Intradagsåterställning modelleras inte (dagsdata).
  • Mått i testperioden: årlig log-tillväxt (det kapitalet faktiskt gör), Sharpe, största nedgång, byten per år.

BESLUTSREGEL (låst): volatilitetsstyrning räknas som en förbättring för en tillgångsklass vid L_c om, i testperioden,
  (a) Styrd har högre log-tillväxt än Konstant i ≥ 70 % av tillgångarna, OCH
  (b) klassens likaviktade årliga skillnad (Styrd − Konstant) har ett 95 %-bootstrapintervall (omsampling av kalenderår) helt över 0, OCH
  (c) Styrd slår Blandad i ≥ 60 % av tillgångarna (annars är det bara formen på hävstången, inte timingen).
  Annars: "ingen bevisad förbättring". Resultatet redovisas oavsett utfall (RESEARCH.md).

Körs:  ANALYST_DB=/tmp/research.db PYTHONPATH=. python3 tools/bull_study.py [utfil.json]
"""
from __future__ import annotations

import json
import sys
import time

import numpy as np

from analyst import db, playbook
from analyst.config import load_config

CUT = int(time.mktime(time.strptime("2013-01-01", "%Y-%m-%d")))
LAM = 0.94
MENU = np.array([0, 1, 1.5, 2, 3, 4, 5, 7, 10, 15], float)
LCS = (2, 3, 5)
MIN_DAYS = 750


def ewma_sigma(r: np.ndarray) -> np.ndarray:
    v = np.empty(len(r))
    v[0] = np.var(r[:20]) if len(r) >= 20 else r[0] ** 2
    for t in range(1, len(r)):
        v[t] = LAM * v[t - 1] + (1 - LAM) * r[t - 1] ** 2
    return np.sqrt(np.maximum(v, 1e-12))


def snap(L: np.ndarray) -> np.ndarray:
    idx = np.abs(L[:, None] - MENU[None, :]).argmin(axis=1)
    return MENU[idx]


BAND = 1.5


def banded(target: np.ndarray) -> np.ndarray:
    """Byt produkt bara när målet avviker minst ×1,5 från den du har (eller går till/från kassa) – annars äter spreaden upp vinsten."""
    sn = snap(target).tolist()
    tg = target.tolist()
    out = [0.0] * len(tg)
    cur = sn[0]
    for t in range(len(tg)):
        x, sx = tg[t], sn[t]
        if (cur == 0) != (sx == 0) or (cur > 0 and x > 0 and (x >= BAND * cur or cur >= BAND * x)):
            cur = sx
        out[t] = cur
    return np.array(out)


def path(r: np.ndarray, L: np.ndarray, cfg: dict) -> np.ndarray:
    """Daglig avkastning i produkten med kostnader."""
    fin = np.where(L >= 1, ((L - 1) * cfg["financing_rate_pct"] + cfg["product_fee_pct"]) / 100 / 365 * 1.4, 0.0)
    sw = (cfg["lev_spread_pct"] + 2 * cfg["slippage_pct"]) / 100
    prev = np.r_[L[0], L[:-1]]
    chg = L != prev
    cost = np.where(chg & (prev > 0) & (L > 0), sw, np.where(chg, sw / 2, 0.0))
    x = L * r - fin - cost
    return np.maximum(x, -0.99)


def metrics(x: np.ndarray, L: np.ndarray) -> dict:
    lg = np.log1p(x)
    cum = np.cumsum(lg)
    dd = float((cum - np.maximum.accumulate(cum)).min())
    sd = x.std()
    return {"growth": float(lg.mean() * 252), "sharpe": float(x.mean() / sd * np.sqrt(252)) if sd > 0 else 0.0,
            "maxdd": float(np.expm1(dd)), "avg_lev": float(L.mean()), "switches_y": float((L[1:] != L[:-1]).mean() * 252)}


def study_asset(a: dict, cfg: dict, rng: np.random.Generator) -> dict | None:
    r, ts = a["r"], a["ts"]
    tr, te = ts < CUT, ts >= CUT
    if tr.sum() < MIN_DAYS or te.sum() < MIN_DAYS:
        return None
    sig = ewma_sigma(r)
    star = np.median(sig[tr])
    s = star / sig
    out = {}
    for Lc in LCS:
        lo, hi = 0.05, 5.0
        for _ in range(50):                                                  # k så att snitthävstången i träningen = L_c
            k = (lo + hi) / 2
            m = banded(np.minimum(k * Lc * s[tr], 2 * Lc)).mean()
            lo, hi = (k, hi) if m < Lc else (lo, k)
        Lm = banded(np.minimum(k * Lc * s, 2 * Lc))
        Lk = np.full(len(r), float(Lc))
        Lsh = Lm.copy()
        ti = np.where(te)[0]
        blocks = [ti[i:i + 21] for i in range(0, len(ti), 21)]                # månadsblock i slumpad ordning: samma nivåer, ungefär samma bytesfrekvens, ingen timing
        Lsh[ti] = np.concatenate([Lm[b] for b in (blocks[j] for j in rng.permutation(len(blocks)))])
        rt = r[te]
        out[Lc] = {"const": metrics(path(rt, Lk[te], cfg), Lk[te]), "managed": metrics(path(rt, Lm[te], cfg), Lm[te]),
                   "shuffled": metrics(path(rt, Lsh[te], cfg), Lsh[te]), "k": k,
                   "yearly": yearly(ts[te], path(rt, Lm[te], cfg), path(rt, Lk[te], cfg))}
    return out


def yearly(ts: np.ndarray, xm: np.ndarray, xc: np.ndarray) -> dict:
    yrs = np.array([time.gmtime(int(t)).tm_year for t in ts])
    return {int(y): float(np.log1p(xm[yrs == y]).sum() - np.log1p(xc[yrs == y]).sum()) for y in np.unique(yrs) if (yrs == y).sum() > 100}


def boot_ci(vals: np.ndarray, rng: np.random.Generator, n: int = 10000) -> tuple[float, float]:
    if len(vals) < 3:
        return (float("nan"), float("nan"))
    b = rng.choice(vals, size=(n, len(vals)), replace=True).mean(axis=1)
    return float(np.quantile(b, 0.025)), float(np.quantile(b, 0.975))


def main(outp: str | None = None) -> dict:
    cfg = load_config()["paper"]
    rng = np.random.default_rng(20261212)
    per: dict = {}
    for row in db.q("SELECT id,name,grp FROM assets ORDER BY id"):
        a = playbook.load_asset(row["id"])
        if a is None:
            continue
        res = study_asset(a, cfg, rng)
        if res:
            per[row["id"]] = {"name": row["name"], "cls": playbook.asset_class(row["grp"]), "res": res}
    summary: dict = {}
    for cls in ("index", "råvaror", "aktier"):
        ids = [i for i, v in per.items() if v["cls"] == cls]
        if not ids:
            continue
        summary[cls] = {}
        for Lc in LCS:
            R = [per[i]["res"][Lc] for i in ids]
            d = np.array([x["managed"]["growth"] - x["const"]["growth"] for x in R])
            dsh = np.array([x["managed"]["growth"] - x["shuffled"]["growth"] for x in R])
            years = sorted({y for x in R for y in x["yearly"]})
            ymean = np.array([np.mean([x["yearly"][y] for x in R if y in x["yearly"]]) for y in years])
            ci = boot_ci(ymean, rng)
            a_ok, b_ok, c_ok = (d > 0).mean() >= 0.70, ci[0] > 0, (dsh > 0).mean() >= 0.60
            med = lambda k, s: float(np.median([x[s][k] for x in R]))
            summary[cls][Lc] = {"n_assets": len(ids), "share_better": float((d > 0).mean()), "mean_diff_growth": float(d.mean()), "median_diff_growth": float(np.median(d)),
                                "yearly_ci": ci, "n_years": len(years), "share_better_than_shuffled": float((dsh > 0).mean()),
                                "median": {s: {k: med(k, s) for k in ("growth", "sharpe", "maxdd", "avg_lev", "switches_y")} for s in ("const", "managed", "shuffled")},
                                "criteria": {"a": bool(a_ok), "b": bool(b_ok), "c": bool(c_ok)}, "verdict": "FÖRBÄTTRING" if (a_ok and b_ok and c_ok) else "ingen bevisad förbättring"}
    out = {"study": "volatilitetsstyrd hävstång för dagliga BULL", "registered": "2026-12-12", "cut": "2013-01-01", "n_assets": len(per), "summary": summary,
           "per_asset": {i: {"name": v["name"], "cls": v["cls"], **{str(L): {s: v["res"][L][s]["growth"] for s in ("const", "managed", "shuffled")} for L in LCS}} for i, v in per.items()}}
    txt = json.dumps(out, ensure_ascii=False, indent=1)
    if outp:
        open(outp, "w", encoding="utf-8").write(txt)
    for cls, s in summary.items():
        for Lc, v in s.items():
            m = v["median"]
            print(f"{cls:8} x{Lc}: {v['verdict']:26} bättre i {v['share_better'] * 100:4.0f} % av {v['n_assets']:3} | tillväxt/år median konst {m['const']['growth'] * 100:6.1f} % styrd {m['managed']['growth'] * 100:6.1f} % blandad {m['shuffled']['growth'] * 100:6.1f} % "
                  f"| Sharpe {m['const']['sharpe']:.2f}→{m['managed']['sharpe']:.2f} | maxDD {m['const']['maxdd'] * 100:.0f}→{m['managed']['maxdd'] * 100:.0f} % | årsskillnad CI {v['yearly_ci'][0] * 100:.1f}…{v['yearly_ci'][1] * 100:.1f} % | byten/år {m['managed']['switches_y']:.0f}", flush=True)
    return out


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
