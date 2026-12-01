# Hämtar 19 marknader (index, räntor, valutor, råvaror) med all dagshistorik till en separat databas.
# Kör: PYTHONPATH=. ANALYST_DB=/tmp/univ.db python3 scripts/fetch_universe.py
import time, numpy as np
from datetime import datetime
from analyst import db, marketdata as m
db.init()
UNIV = {  # id: (namn, grupp, yahoo)
 "spx":("S&P 500","Aktier","^GSPC"), "ndx":("Nasdaq 100","Aktier","^NDX"), "rut":("Russell 2000","Aktier","^RUT"), "dax":("DAX","Aktier","^GDAXI"),
 "ftse":("FTSE 100","Aktier","^FTSE"), "n225":("Nikkei 225","Aktier","^N225"), "omx":("OMX Stockholm 30","Aktier","^OMX"),
 "zn":("USA 10-årsränta (fut)","Räntor","ZN=F"), "zb":("USA 30-årsränta (fut)","Räntor","ZB=F"),
 "eur":("EUR/USD","Valuta","EURUSD=X"), "jpy":("USD/JPY","Valuta","JPY=X"), "gbp":("GBP/USD","Valuta","GBPUSD=X"),
 "gold":("Guld","Råvaror","GC=F"), "silver":("Silver","Råvaror","SI=F"), "oil":("Olja WTI","Råvaror","CL=F"), "copper":("Koppar","Råvaror","HG=F"),
 "gas":("Naturgas","Råvaror","NG=F"), "corn":("Majs","Råvaror","ZC=F"), "wheat":("Vete","Råvaror","ZW=F"),
}
for k,(n,g,y) in UNIV.items():
    db.x("INSERT OR REPLACE INTO assets(id,name,grp,yahoo,sort) VALUES(?,?,?,?,1)",(k,n,g,y))
md=m.MarketData()
for k,(n,g,y) in UNIV.items():
    for attempt in range(3):
        r=md.get_bars(k,"1d",force=True,rng="max",limit=20000)
        if r["bars"]: break
        time.sleep(4)
    ts=np.array([b["ts"] for b in r["bars"]])
    if len(ts)<300: print(f"  {k:7} {y:10} INGEN/FÖR LITEN DATA {r['freshness'].get('errors')}"); continue
    d=np.diff(ts)/86400
    print(f"  {k:7} {y:10} {len(ts):6} barer från {datetime.fromtimestamp(ts[0]).date()}  median {np.median(d):.0f}d maxhopp {d.max():.0f}d")
    time.sleep(1.3)
