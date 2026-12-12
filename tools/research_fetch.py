"""Hämtar all tillgänglig dagshistorik (Yahoo, gratis) för hela appens bevakningslista till en separat forskningsdatabas.
Körs i GitHub Actions (som når Yahoo):  ANALYST_DB=/tmp/research.db PYTHONPATH=. python3 tools/research_fetch.py"""
import json
import sys
import time

from analyst import config, db, marketdata

db.init()
for w in config.load_config()["watchlist"]:
    db.x("INSERT OR IGNORE INTO assets(id,name,grp,yahoo,stooq,csv,sort) VALUES(?,?,?,?,?,?,?)",
         (w["id"], w["name"], w.get("group", "Övrigt"), w.get("yahoo"), w.get("stooq"), w.get("csv"), w.get("sort", 100)))
md = marketdata.MarketData()
ok = fail = 0
for r in db.q("SELECT id,yahoo FROM assets ORDER BY sort"):
    n = 0
    for attempt in range(3):
        try:
            n = len(md.get_bars(r["id"], "1d", force=True, rng="max", limit=20000)["bars"])
        except Exception as e:  # noqa: BLE001
            print("fel", r["id"], type(e).__name__, e, flush=True)
        if n > 800:
            break
        time.sleep(3)
    ok, fail = ok + (n > 800), fail + (n <= 800)
    print(f"{'ok  ' if n > 800 else 'FAIL'} {r['yahoo'] or r['id']:14} {n:6}", flush=True)
    time.sleep(0.8)
print(json.dumps({"ok": ok, "fail": fail}))
sys.exit(0 if ok > 50 else 1)
