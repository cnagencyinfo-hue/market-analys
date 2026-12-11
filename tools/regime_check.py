# Regimfilter-test (RESEARCH.md §18h). Körs: ANALYST_DB=... PYTHONPATH=. python3 tools/regime_check.py
"""Regimfilter: ger 'över 200-dagarssnitt' / 'hög vol' bättre överskott mot slumpkontroll? IS<2013 vs OOS."""
import collections, itertools, sys, time
import numpy as np
from analyst import db, playbook, stats, strategies
from analyst.config import load_config
from analyst.marketdata import consistent_suffix

COMBOS = [(2.0, 3.0, 10), (1.0, 2.0, 5), (2.0, 6.0, 20)]
cfg = load_config()["paper"]
out = collections.defaultdict(list)   # (cls, strat, combo, regime) -> [(ts, ret, ctrl)]
t0 = time.time()
for r in db.q("SELECT id,name,grp FROM assets ORDER BY id"):
    cls = playbook.asset_class(r["grp"])
    bars, _ = consistent_suffix(db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts", (r["id"],)), "1d")
    if len(bars) < 700:
        continue
    a = strategies.arrays(bars); p = strategies._prep(a); n = len(a["c"])
    cs1 = playbook.lev_tables(a)[1]
    c = a["c"]; sma200 = strategies.sma(c, 200)
    atrp = a["atr"] / c
    # vol-tercil mot egen historik (expanderande percentil, ingen framtidsläckage)
    volrank = np.full(n, np.nan)
    for i in range(252, n, 1):
        w = atrp[max(0, i - 756):i]
        w = w[np.isfinite(w)]
        if len(w) > 100 and np.isfinite(atrp[i]):
            volrank[i] = (w < atrp[i]).mean()
    sigs = {}
    for k, S in strategies.STRATS.items():
        with np.errstate(all="ignore"):
            try: sigs[k] = np.asarray(S["fn"](a, p), bool)
            except Exception: pass
    yrs = (a["ts"] // 31556952).astype(int)
    for combo in COMBOS:
        st, tg, hd = combo
        Ec = np.arange(252, n - hd - 1, 5); Ec = Ec[np.isfinite(a["atr"][Ec])]
        if len(Ec) < 30: continue
        kx, px = playbook.exits(a, Ec, st, tg, hd)
        rc = np.asarray(playbook.product_returns(a, cs1, 1, Ec, kx, px, cfg), float)
        regE = {"alla": np.ones(len(Ec), bool), "över200": c[Ec] > sma200[Ec], "under200": (c[Ec] <= sma200[Ec]) & np.isfinite(sma200[Ec]),
                "vol_låg": volrank[Ec] < 0.33, "vol_hög": volrank[Ec] > 0.67}
        cmr = {nm: {int(y): float(rc[(yrs[Ec] == y) & mk].mean()) for y in np.unique(yrs[Ec]) if ((yrs[Ec] == y) & mk).sum() >= 5} for nm, mk in regE.items()}
        for k, sg in sigs.items():
            E = strategies._entries(sg, n, a["atr"])
            E = E[E >= 252]
            if len(E) < 5: continue
            kx, px = playbook.exits(a, E, st, tg, hd)
            ret = np.asarray(playbook.product_returns(a, cs1, 1, E, kx, px, cfg), float)
            ts = a["ts"][E].astype(np.int64)
            up = c[E] > sma200[E]
            vr = volrank[E]
            for name, m in (("alla", np.ones(len(E), bool)), ("över200", up), ("under200", ~up & np.isfinite(sma200[E])),
                            ("vol_låg", vr < 0.33), ("vol_hög", vr > 0.67)):
                if m.sum():
                    ctrl = np.array([cmr[name].get(int(y), np.nan) for y in yrs[E]])
                    ok = m & np.isfinite(ctrl)
                    if ok.sum():
                        out[(cls, k, combo, name)].append((ts[ok], ret[ok], ctrl[ok]))
print("klar bygga", round(time.time() - t0), "s", file=sys.stderr)
cut = (2013 - 1970) * 31556952
agg = {}
for key, v in out.items():
    ts = np.concatenate([x[0] for x in v]); ret = np.concatenate([x[1] for x in v]); ctrl = np.concatenate([x[2] for x in v])
    agg[key] = (ts, ret - ctrl)
def res(key, per):
    ts, ex = agg[key]
    m = (ts < cut) if per == "IS" else (ts >= cut)
    if m.sum() < 150: return None
    return stats.cluster_p(ex[m], ts[m] // (30 * 86400)), int(m.sum())
print("Regimfilter – genomsnittligt överskott mot kontroll per affär (OOS ≥2013), klusterrobust p")
for cls in ("index", "aktier", "råvaror"):
    for combo in COMBOS:
        print(f"\n== {cls} {combo}")
        rows = collections.defaultdict(dict)
        for (c_, k, cb, reg) in agg:
            if c_ != cls or cb != combo: continue
            rr = res((c_, k, cb, reg), "OOS")
            if rr and rr[0]: rows[k][reg] = (rr[0]["mean"] * 100, rr[0]["p"], rr[1])
        # medel över strategier för varje regim (jämförbart urval: strategier som har alla regimer)
        regs = ["alla", "över200", "under200", "vol_låg", "vol_hög"]
        good = [k for k, d in rows.items() if all(r in d for r in regs)]
        if not good: continue
        for reg in regs:
            vals = [rows[k][reg][0] for k in good]
            pos = np.mean([v > 0 for v in vals]) * 100
            print(f"  {reg:9s} medel {np.mean(vals):+.3f} %  andel strategier >0: {pos:3.0f} %  (n strategier {len(good)})")
# vilka enskilda strategi-regim-par klarar Holm OOS?
pv, keys = [], []
for key in agg:
    rr = res(key, "OOS")
    if rr and rr[0]:
        pv.append(rr[0]["p"]); keys.append((key, rr[0]["mean"] * 100, rr[1]))
hm = stats.holm(pv)
print(f"\nHolm över {len(pv)} OOS-test: {sum(hm)} klarar")
for (key, m, n), h in sorted(zip(keys, hm), key=lambda t: -t[1])[:0]: pass
for (key, m, n), h in zip(keys, hm):
    if h: print("  ", key, f"{m:+.3f} % n={n}")
