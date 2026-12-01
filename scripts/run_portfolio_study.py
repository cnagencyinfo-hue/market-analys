# Kör trendföljningsstudien (analyst/portfolio.py) på universumet. Kör: PYTHONPATH=. ANALYST_DB=/tmp/univ.db python3 scripts/run_portfolio_study.py
import json
from analyst import db, portfolio as pf
db.init()
ids=[r["id"] for r in db.q("SELECT id FROM assets ORDER BY id")]
out=pf.run(ids, {"Guld+Silver+Nasdaq+S&P (dina fokus-tillgångar)":["gold","silver","ndx","spx"], "Endast aktieindex":["spx","ndx","rut","dax","ftse","n225","omx"], "Endast råvaror":["gold","silver","oil","copper","gas","corn","wheat"]})
print("noter:", out["notes"])
def show(e):
    print(f'\n##### {e["label"]}: {e["n_markets"]} marknader, {e["start"]} → {e["end"]}, nollade dataglapp: {e["outliers_zeroed"]}')
    print(f'{"variant":36} {"Sharpe":>6} {"CAGR@10%vol":>11} {"maxDD@10%":>9} {"sämsta år":>9} {"pos.år":>6} {"expo":>5} {"omsättn/år":>10}')
    info={"A_lang_kort":"A","B_lang_kontant":"B","C_kontroll_alltid_lang_riskskalad":"C","D_lika_vikt_kop_och_behall":"D"}
    for k,v in e["variants"].items():
        r=v["raw"]; s=v["at_10pct_vol"]; i=e["info"][info[k]]
        print(f'{k:36} {r["sharpe"]:6.2f} {s["cagr"]*100:10.1f}% {s["max_dd"]*100:8.0f}% {s["worst_year"]*100:8.0f}% {r["pos_years"]*100:5.0f}% {i["gross_exposure"]:5.2f} {i["turnover_per_year"]:9.1f}x')
    for n,t in e["tests"].items(): print(f'   TEST {n}: Sharpe-skillnad {t["diff"]:+.2f}  CI95 [{t["ci95"][0]:+.2f}, {t["ci95"][1]:+.2f}]  p(ensidigt) = {t["p_one_sided"]:.3f}')
    h=e["halves"]; print(f'   Sharpe första/andra halvan (delning {e["split_date"]}): ' + " | ".join(f'{k[:1]}: {v["first"]:.2f}/{v["second"]:.2f}' for k,v in h.items()))
show(out["full"])
print("\n--- Känslighet (alla förhandsvalda lookbacks, ingen utvald) ---")
for k,v in out["sensitivity"].items(): print(f'  {k:18} Sharpe A {v["A_sharpe"]:.2f}  B {v["B_sharpe"]:.2f}  kontroll C {v["C_sharpe"]:.2f}   p(A>C)={v["p_A"]:.3f}  p(B>C)={v["p_B"]:.3f}')
print("\n--- Kriser (varje variant skalad till 10 % vol) ---")
for n,res in out["full"]["episodes"].items(): print(" ",n, {k[:1]:(round(v["return"]*100),round(v["max_dd"]*100)) for k,v in res.items()}, "(avkastn %, maxDD %)")
for name,e in out["subsets"].items(): show(e)
