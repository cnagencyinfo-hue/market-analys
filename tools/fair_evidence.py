"""Räknar om static_data/fair.json på hela historiken (Yahoo range=max, ca 200 tillgångar, under en minut).  Kör: PYTHONPATH=. python3 tools/fair_evidence.py"""
import json
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from analyst import fair, forward, marketdata, playbook, strategies
from analyst.config import load_config

FOCUS = ("nasdaq-100", "xixic")


def load(w):
    try:
        df, _ = marketdata.fetch_yahoo(w["yahoo"], "1d", "max")
        df = df.dropna(subset=["o", "h", "l", "c"])
        df = df[(df[["o", "h", "l", "c"]] > 0).all(axis=1)]
        return (w["id"], playbook.asset_class(w.get("group", "")), strategies.arrays(df.to_dict("records"))) if len(df) > 600 else None
    except Exception as e:  # noqa: BLE001
        print("hoppar över", w["id"], str(e)[:60])


def main():
    cfg = load_config()
    with ThreadPoolExecutor(4) as p:
        A = [x for x in p.map(load, [w for w in cfg["watchlist"] if w.get("yahoo")]) if x]
    out = {}
    for cls in strategies.CLASS_STRATS:
        for alt in forward._class_alts(cls, "vecka"):
            rows = {i: fair.excess(a, alt, cfg["paper"]) for i, c, a in A if c == cls}
            fake = np.concatenate([fair.excess(fair.shuffled(a, k), alt, cfg["paper"]) for k, (i, c, a) in enumerate(A) if c == cls])
            for name, v in [(cls, np.concatenate(list(rows.values())))] + [(i, rows[i]) for i in FOCUS if i in rows]:
                m = fair.measure(v[:, 2], v[:, 0])
                if not m:
                    continue
                yr = (1970 + v[:, 3] / 31556952).astype(int)
                new = yr >= 2013
                m.update({"net": float(v[:, 1].mean()), "win": float((v[:, 1] > 0).mean()), "from": int(yr.min()), "to": int(yr.max()), "since2013": fair.measure(v[new, 2], v[new, 0])})
                if name == cls:
                    m["lie_detector"] = fair.measure(fake[:, 2], fake[:, 0])
                out[f"{name}|{alt['strategy']}"] = m
                f = m.get("lie_detector")
                print(f"{name:11s}{alt['strategy']:13s} n={m['n']:6d} {m['excess'] * 100:+.2f} % [{m['ci'][0] * 100:+.2f}, {m['ci'][1] * 100:+.2f}] t={m['t']:.1f}" + (f" | slumpdata {f['excess'] * 100:+.2f} % [{f['ci'][0] * 100:+.2f}, {f['ci'][1] * 100:+.2f}]" if f else ""))
    fair.FILE.write_text(json.dumps({"made": time.strftime("%Y-%m-%d"), "profile": "vecka", "groups": out}, indent=1))


if __name__ == "__main__":
    main()
