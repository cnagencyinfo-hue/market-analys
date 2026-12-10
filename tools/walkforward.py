"""Walk-forward över alla strategier x utgångar x klasser (RESEARCH.md §18).

Körs mot din databas:  ANALYST_DB=/sökväg/till.db PYTHONPATH=. python3 tools/walkforward.py [avskärning=2013]
Välj kombinationer på data före avskärningen, mät överskott mot matchad slumpkontroll (samma tillgång, samma år, samma utgång)
efter avskärningen. Klusterrobust p-värde per månad. Skriver en sammanfattning till stdout.
"""
import collections
import itertools
import sys
import time

import numpy as np

from analyst import db, playbook, stats, strategies
from analyst.config import load_config
from analyst.marketdata import consistent_suffix

STOPS, TGTS, HOLDS = (1.0, 2.0, 3.0), (1.0, 2.0, 3.0, 6.0), (3, 5, 10, 20)


def build() -> dict:
    cfg = load_config()["paper"]
    out: dict = {}
    for ai, r in enumerate(db.q("SELECT id,name,grp FROM assets ORDER BY id")):
        cls = playbook.asset_class(r["grp"])
        bars, _ = consistent_suffix(db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts", (r["id"],)), "1d")
        if len(bars) < 600:
            continue
        a = strategies.arrays(bars)
        p = strategies._prep(a)
        n = len(a["c"])
        cs1 = playbook.lev_tables(a)[1]
        sigs = {}
        for k, S in strategies.STRATS.items():
            with np.errstate(all="ignore"):
                try:
                    sigs[k] = np.asarray(S["fn"](a, p), bool)
                except Exception:  # noqa: BLE001
                    pass
        yrs = (a["ts"] // 31556952).astype(int)
        for st, tg, hd in itertools.product(STOPS, TGTS, HOLDS):
            Ec = np.arange(252, n - hd - 1, 5)
            Ec = Ec[np.isfinite(a["atr"][Ec])]
            if len(Ec) < 30:
                continue
            kx, px = playbook.exits(a, Ec, st, tg, hd)
            rc = np.asarray(playbook.product_returns(a, cs1, 1, Ec, kx, px, cfg), float)
            cm = {int(y): float(rc[yrs[Ec] == y].mean()) for y in np.unique(yrs[Ec]) if (yrs[Ec] == y).sum() >= 5}
            for k, sg in sigs.items():
                E = strategies._entries(sg, n, a["atr"])
                if len(E) < 5:
                    continue
                kx, px = playbook.exits(a, E, st, tg, hd)
                ret = np.asarray(playbook.product_returns(a, cs1, 1, E, kx, px, cfg), float)
                ctrl = np.array([cm.get(int(y), float(rc.mean())) for y in yrs[E]])
                out.setdefault((cls, k, (st, tg, hd)), []).append((a["ts"][E].astype(np.int64), ret, ctrl))
    return {k: tuple(np.concatenate([x[i] for x in v]) for i in range(3)) for k, v in out.items()}


def analyse(res: dict, cut_year: int = 2013) -> None:
    cut = (cut_year - 1970) * 31556952
    d = collections.defaultdict(dict)
    for (cls, k, combo), (ts, ret, ctrl) in res.items():
        for per, m in (("IS", ts < cut), ("OOS", ts >= cut)):
            if m.sum() >= 200:
                cp = stats.cluster_p((ret - ctrl)[m], ts[m] // (30 * 86400))
                if cp:
                    d[(cls, k, combo)][per] = (int(m.sum()), cp["mean"], cp["z"], cp["p"])
    for cls in ("index", "aktier", "råvaror"):
        items = [(kk, v) for kk, v in d.items() if kk[0] == cls and len(v) == 2]
        if not items:
            continue
        items.sort(key=lambda t: -t[1]["IS"][2])
        print(f"\n== {cls}: {len(items)} kombinationer; OOS p<0,05: {sum(1 for _, v in items if v['OOS'][3] < 0.05)}; positivt OOS-överskott: {np.mean([v['OOS'][1] > 0 for _, v in items]) * 100:.0f} %")
        for kk, v in items[:8]:
            print(f"  {kk[1]:16s} {kk[2]}  IS {v['IS'][1] * 100:+.2f} % (z {v['IS'][2]:.1f})  ->  OOS {v['OOS'][1] * 100:+.2f} % (z {v['OOS'][2]:.1f}, p {v['OOS'][3]:.3f})")


if __name__ == "__main__":
    t0 = time.time()
    analyse(build(), int(sys.argv[1]) if len(sys.argv) > 1 else 2013)
    print(f"\nKlart på {time.time() - t0:.0f} s")
