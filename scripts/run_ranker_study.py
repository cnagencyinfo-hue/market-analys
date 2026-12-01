"""Kör rangordningsstudien på storbolagsuniversumet. Kör: PYTHONPATH=. ANALYST_DB=/tmp/stocks.db python3 scripts/run_ranker_study.py"""
import time
from analyst import db, ranker
db.init()
ids = [r["id"] for r in db.q("SELECT id FROM assets ORDER BY id")]
t = time.time(); o = ranker.study(ids)
print(f'{o["n_stocks"]} bolag {o["groups"]}, {o["from"]} → {o["to"]}, delning (val/test) {o["split"]}, {o["n_dates"]} datum, {round(time.time()-t)} s')
for h, rows in o["table"].items():
    print(f"\n=== {h} dagar framåt: IC (rangkorrelation) – första halvan (val) / andra halvan (test). t = bootstrap-t. * = vald (|t_val| ≥ 3) ===")
    for n, r in sorted(rows.items(), key=lambda kv: -abs(kv[1]["t_is"] if kv[1]["t_is"]==kv[1]["t_is"] else 0)):
        sel = "*" if n in o["selected"][h] else " "
        print(f' {sel} {n:12} IC_val {r["ic_is"]:+.4f} (t {r["t_is"]:+5.1f})   IC_test {r["ic_oos"]:+.4f} (t {r["t_oos"]:+5.1f})   {"samma tecken" if r["ic_is"]*r["ic_oos"]>0 else "MOTSATT TECKEN"}')
print("\n=== Sammansatt poäng (bara valda egenskaper), utvärderad på testhalvan ===")
for h, r in o["composite"].items():
    if not r["n_features"]: print(f"  {h:>2} d: inga egenskaper klarade kravet i valperioden"); continue
    print(f'  {h:>2} d: {r["n_features"]} egenskaper {r["features"]}')
    if "hit_rate" in r:
        print(f'        översta decilen: träffsäkerhet {r["hit_rate"]*100:.1f}% (slump 50%, t={r["t_hit"]:+.1f}) | marknadsjusterad avkastning efter kostnad {r["top_rel_return_net"]*100:+.2f}% per {h} d (t={r["t_top"]:+.1f}) | topp−botten {r["spread_net"]*100:+.2f}% (t={r["t_spread"]:+.1f}) | {r["oos_dates"]} testdatum')
print("\nUTLÅTANDE:", o["verdict"])
