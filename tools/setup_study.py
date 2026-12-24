"""Är skannerns mönster värda något? Kursen 5 handelsdagar efter mönstret minus snittaktien samma dag, på appens amerikanska storbolag.
Kör: python tools/setup_study.py <sökväg till command_center.db>. Resultatet är inskrivet i analyst/radar.py (SETUP_EVIDENCE).
Dagens storbolag i efterhand (överlevnadsbias), före kostnader. RSI är Wilders, som i .claude/skills/trader-scanner/scan.py."""
import sqlite3
import sys

import pandas as pd

KEYS = ["breakout_20d", "bull_flag", "reclaim_ma20", "oversold", "oversold_bounce"]


def frame(s: pd.Series) -> pd.DataFrame:
    df = s.diff()
    up, dn = (x.ewm(alpha=1 / 14, adjust=False).mean() for x in (df.clip(lower=0), -df.clip(upper=0)))
    r, ma = 100 - 100 / (1 + up / dn), s.rolling(20).mean()
    rng = (s.rolling(5).max() - s.rolling(5).min()) / s
    return pd.DataFrame({"f": s.shift(-5) / s - 1, "breakout_20d": s > s.shift(1).rolling(20).max(), "bull_flag": (s.shift(5) / s.shift(15) - 1 > 0.10) & (rng < 0.05),
                         "reclaim_ma20": (s.shift(1) < ma.shift(1)) & (s > ma), "oversold": r < 30, "oversold_bounce": (r.shift(1) < 30) & (s > s.shift(1))}).iloc[60:].dropna(subset=["f"])


def main(path):
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    ids = [r[0] for r in c.execute("SELECT id FROM assets WHERE grp='USA storbolag' OR id IN ('apple','microsoft','nvidia','alphabet','amazon')")]
    fs = []
    for i in ids:
        d = pd.read_sql("SELECT ts,c FROM bars WHERE tf='1d' AND asset_id=? ORDER BY ts", c, params=(i,))
        if len(d) >= 400:
            s = pd.Series(d.c.values, index=pd.to_datetime(d.ts, unit="s").dt.normalize())
            fs.append(frame(s[~s.index.duplicated()]))
    a = pd.concat(fs)
    a = a[a.f.abs() < 0.8]
    a["x"] = a.f - a.groupby(level=0).f.transform("mean")
    for k in KEYS:
        q = a[a[k].astype(bool)]
        print(f"{k:16s} n={len(q):7d} vinst={(q.f > 0).mean():.3f} överskott={q.x.mean():+.4f} sedan 2012={q[q.index >= '2012'].x.mean():+.4f}")


if __name__ == "__main__":
    main(sys.argv[1])
