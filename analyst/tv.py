"""Yahoo-symbol -> TradingView-symbol (för det gratis inbäddade TradingView-diagrammet i appen).

TradingView har inget gratis, tillåtet API för att hämta kursdata – deras publika widgetar är det erbjudna gratisvägen.
Gratisvyn blockerar CME/COMEX/NYMEX-terminer och en del index ("endast på TradingView"); för dem används spot/CFD-motsvarigheten
(OANDA/CAPITALCOM) – priset kan alltså skilja något mot terminen i appen. Alla symboler är provladdade i en riktig webbläsare
och används här ENBART för att du ska se ett proffsdiagram. Analysen, larmen och stopp-bevakningen använder fortsatt
våra egna datakällor. Okänd symbol => None (inget diagram visas hellre än fel diagram)."""
from __future__ import annotations

import re

INDEX = {"^NDX": "OANDA:NAS100USD", "^GSPC": "OANDA:SPX500USD", "^DJI": "OANDA:US30USD", "^RUT": "OANDA:US2000USD", "^MID": "AMEX:MDY", "^NYA": "NYSE:NYA",
         "^FTSE": "OANDA:UK100GBP", "^GDAXI": "XETR:DAX", "^FCHI": "EURONEXT:PX1", "^STOXX50E": "OANDA:EU50EUR", "^IBEX": "BME:IBC", "FTSEMIB.MI": "INDEX:FTSEMIB",
         "^AEX": "EURONEXT:AEX", "^BFX": "EURONEXT:BEL20", "^SSMI": "SIX:SMI", "^OMX": "OMXSTO:OMXS30", "OSEBX.OL": "OSL:OSEBX", "^OMXH25": "OMXHEX:OMXH25",
         "^OMXC25": "OMXCOP:OMXC25", "^N225": "OANDA:JP225USD", "^HSI": "OANDA:HK33HKD", "000001.SS": "SSE:000001", "^TWII": "INDEX:TAIEX", "^STI": "INDEX:STI",
         "^AXJO": "OANDA:AU200AUD", "^BSESN": "BSE:SENSEX", "^JKSE": "IDX:COMPOSITE", "^GSPTSE": "TSX:TSX", "^BVSP": "BMFBOVESPA:IBOV", "^TA125.TA": "TASE:TA125"}
FUT = {"GC=F": "OANDA:XAUUSD", "SI=F": "OANDA:XAGUSD", "PL=F": "OANDA:XPTUSD", "PA=F": "OANDA:XPDUSD", "HG=F": "CAPITALCOM:COPPER", "CL=F": "OANDA:WTICOUSD",
       "BZ=F": "OANDA:BCOUSD", "NG=F": "OANDA:NATGASUSD", "RB=F": "CAPITALCOM:GASOLINE", "HO=F": "CAPITALCOM:HEATINGOIL", "ZC=F": "OANDA:CORNUSD",
       "ZW=F": "OANDA:WHEATUSD", "ZS=F": "OANDA:SOYBNUSD", "KC=F": "CAPITALCOM:COFFEE", "SB=F": "OANDA:SUGARUSD", "CT=F": "CAPITALCOM:COTTON",
       "CC=F": "CAPITALCOM:COCOA", "NQ=F": "OANDA:NAS100USD", "ES=F": "OANDA:SPX500USD"}
SUFFIX = {"ST": "OMXSTO", "HE": "OMXHEX", "CO": "OMXCOP", "OL": "OSL", "DE": "XETR", "PA": "EURONEXT", "AS": "EURONEXT", "L": "LSE", "MI": "MIL"}


def symbol(yahoo: str | None) -> str | None:
    y = (yahoo or "").strip()
    if not y:
        return None
    if y in INDEX:
        return INDEX[y]
    if y in FUT:
        return FUT[y]
    m = re.fullmatch(r"([A-Z0-9\-]+)\.([A-Z]{1,2})", y)
    if m and m.group(2) in SUFFIX:
        return f"{SUFFIX[m.group(2)]}:{m.group(1).replace('-', '_')}"
    m = re.fullmatch(r"([A-Z]{6})=X", y)
    if m:
        return f"FX:{m.group(1)}"
    if re.fullmatch(r"[A-Z]{1,5}(-[A-Z])?", y):                      # USA-aktie/ETF: TradingView väljer rätt börs, BRK-B -> BRK.B
        return y.replace("-", ".")
    return None


def embed_url(sym: str, interval: str = "15") -> str:
    from urllib.parse import quote
    iv = interval if interval in ("1", "5", "15", "60", "240", "D", "W") else "15"
    return ("https://s.tradingview.com/widgetembed/?frameElementId=tv&symbol=" + quote(sym, safe="") + f"&interval={iv}&theme=dark&style=1&timezone=Europe%2FStockholm"
            "&locale=sv_SE&hidesidetoolbar=0&allow_symbol_change=0&withdateranges=1&saveimage=0&hide_legend=0")


def page_url(sym: str) -> str:
    from urllib.parse import quote
    return "https://www.tradingview.com/chart/?symbol=" + quote(sym, safe="")
