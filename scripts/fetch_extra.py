"""Hämtar all tillgänglig dagshistorik för nya råvaror/index och (andra fasen) för storbolagen. Kör: PYTHONPATH=. ANALYST_DB=/tmp/deep.db python3 scripts/fetch_extra.py"""
import sys, time, json
sys.path.insert(0, "scripts")
from universe_extra import EXTRA, aid
from stock_universe import UNIVERSE, aid as said
from analyst import db, marketdata as m
db.init(); md = m.MarketData(); res = {"ok": [], "fail": []}
def go(i, sym, name, grp):
    db.x("INSERT OR REPLACE INTO assets(id,name,grp,yahoo,sort) VALUES(?,?,?,?,1)", (i, name, grp, sym))
    for attempt in range(3):
        r = md.get_bars(i, "1d", force=True, rng="max", limit=20000)
        if len(r["bars"]) > 800: break
        time.sleep(4)
    n = len(r["bars"])
    (res["ok"] if n > 800 else res["fail"]).append((i, sym, name, grp, n))
    print(f"{'ok  ' if n>800 else 'FAIL'} {sym:12} {name:26} {n:6}", flush=True); time.sleep(1.1)
for sym, name, grp in EXTRA: go(aid(sym), sym, name, grp)
json.dump(res, open(sys.argv[1] if len(sys.argv) > 1 else "/tmp/extra_result.json", "w"))
print("FAS 1 KLAR", len(res["ok"]), "ok", len(res["fail"]), "misslyckade", flush=True)
for sym, name, grp in UNIVERSE: go(said(sym), sym, name, grp)
json.dump(res, open(sys.argv[1] if len(sys.argv) > 1 else "/tmp/extra_result.json", "w"))
print("FAS 2 KLAR", len(res["ok"]), "ok totalt", flush=True)
