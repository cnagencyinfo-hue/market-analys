"""Hämtar ~10 års dagsdata för storbolagsuniversumet till en separat databas. Kör: PYTHONPATH=. ANALYST_DB=/tmp/stocks.db python3 scripts/fetch_stocks.py"""
import sys, time
sys.path.insert(0, "scripts")
from stock_universe import UNIVERSE, aid
from analyst import db, marketdata as m
db.init(); md = m.MarketData(); ok = bad = 0; failed = []
for sym, name, grp in UNIVERSE:
    db.x("INSERT OR REPLACE INTO assets(id,name,grp,yahoo,sort) VALUES(?,?,?,?,1)", (aid(sym), name, grp, sym))
for sym, name, grp in UNIVERSE:
    i = aid(sym)
    r = None
    for attempt in range(3):
        r = md.get_bars(i, "1d", force=True)
        if len(r["bars"]) > 500: break
        time.sleep(5 if "429" in str(r["freshness"].get("errors")) else 1.5)
    n = len(r["bars"])
    if n > 500: ok += 1
    else: bad += 1; failed.append((sym, n, r["freshness"].get("errors")))
    time.sleep(1.1)
print(f"klara: {ok}, misslyckade: {bad}")
for f in failed: print("  saknas:", f)
