# Natt- mot dagsavkastning (RESEARCH.md §18j). Körs: ANALYST_DB=... PYTHONPATH=. python3 tools/overnight_check.py
import collections, numpy as np
from analyst import db, playbook, stats
from analyst.marketdata import consistent_suffix
res = collections.defaultdict(lambda: ([], [], []))   # klass -> (ts, overnight, intraday)
for r in db.q("SELECT id,grp FROM assets"):
    cls = playbook.asset_class(r["grp"])
    bars, _ = consistent_suffix(db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts", (r["id"],)), "1d")
    if len(bars) < 700: continue
    ts = np.array([b["ts"] for b in bars], np.int64); o = np.array([b["o"] for b in bars], float); c = np.array([b["c"] for b in bars], float)
    ok = (o > 0) & (c > 0)
    on = o[1:] / c[:-1] - 1; idr = c[1:] / o[1:] - 1; t = ts[1:]
    m = ok[1:] & ok[:-1] & (np.abs(on) < 0.3) & (np.abs(idr) < 0.3) & (t > (2016 - 1970) * 31556952)
    for k, arr in zip(range(3), (t[m], on[m], idr[m])): res[cls][k].append(arr)
for cls, (t, on, idr) in res.items():
    t = np.concatenate(t); on = np.concatenate(on); idr = np.concatenate(idr)
    g = t // (30 * 86400)
    a = stats.cluster_p(on, g); b = stats.cluster_p(idr, g); d = stats.cluster_p(on - idr, g)
    print(f"{cls:8s} n={len(t):7d}  natt (stäng→öppna) {a['mean']*100:+.4f} % (p {a['p']:.3f})   dag (öppna→stäng) {b['mean']*100:+.4f} % (p {b['p']:.3f})   natt−dag {d['mean']*100:+.4f} % (p {d['p']:.3f})")
