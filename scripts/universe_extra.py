"""Fler marknader: 15 råvaror + ~55 index/ETF. (yahoo, namn, grupp). Hämtas och valideras innan de läggs i config.json."""
COMMODITIES = [("PL=F", "Platina"), ("PA=F", "Palladium"), ("HG=F", "Koppar"), ("CL=F", "Olja WTI"), ("BZ=F", "Olja Brent"), ("NG=F", "Naturgas"), ("RB=F", "Bensin"),
               ("HO=F", "Eldningsolja"), ("ZC=F", "Majs"), ("ZW=F", "Vete"), ("ZS=F", "Sojabönor"), ("KC=F", "Kaffe"), ("SB=F", "Socker"), ("CT=F", "Bomull"), ("CC=F", "Kakao")]
INDICES = [("^DJI", "Dow Jones"), ("^IXIC", "Nasdaq Composite"), ("^RUT", "Russell 2000"), ("^MID", "S&P MidCap 400"), ("^NYA", "NYSE Composite"),
           ("XLK", "USA Teknik (XLK)"), ("XLF", "USA Finans (XLF)"), ("XLE", "USA Energi (XLE)"), ("XLV", "USA Hälsa (XLV)"), ("XLY", "USA Sällanköp (XLY)"), ("XLP", "USA Dagligvaror (XLP)"),
           ("XLI", "USA Industri (XLI)"), ("XLB", "USA Material (XLB)"), ("XLU", "USA Elbolag (XLU)"), ("XLRE", "USA Fastighet (XLRE)"), ("XLC", "USA Kommunikation (XLC)"),
           ("SMH", "Halvledare (SMH)"), ("XBI", "Bioteknik (XBI)"), ("KRE", "Regionbanker (KRE)"), ("GDX", "Guldgruvor (GDX)"), ("ITA", "Försvar (ITA)"),
           ("^FTSE", "FTSE 100"), ("^GDAXI", "DAX"), ("^FCHI", "CAC 40"), ("^STOXX50E", "Euro Stoxx 50"), ("^IBEX", "IBEX 35"), ("FTSEMIB.MI", "FTSE MIB"), ("^AEX", "AEX"),
           ("^BFX", "BEL 20"), ("^SSMI", "SMI"), ("^OMX", "OMX Stockholm 30"), ("OSEBX.OL", "Oslo Børs"), ("^OMXH25", "OMX Helsinki 25"), ("^OMXC25", "OMX Köpenhamn 25"), ("^ATX", "ATX Wien"),
           ("^N225", "Nikkei 225"), ("^HSI", "Hang Seng"), ("000001.SS", "Shanghai"), ("^KS11", "KOSPI"), ("^TWII", "Taiwan"), ("^STI", "Singapore STI"), ("^AXJO", "ASX 200"),
           ("^NZ50", "NZX 50"), ("^BSESN", "BSE Sensex"), ("^NSEI", "Nifty 50"), ("^JKSE", "Jakarta"), ("^KLSE", "Kuala Lumpur"),
           ("^GSPTSE", "TSX Kanada"), ("^BVSP", "Bovespa"), ("^MXX", "IPC Mexiko"), ("^MERV", "Merval"), ("^TA125.TA", "Tel Aviv 125")]
def aid(sym): return "x" + "".join(ch for ch in sym.lower() if ch.isalnum())
EXTRA = [(s, n, "Råvaror") for s, n in COMMODITIES] + [(s, n, "Index") for s, n in INDICES]
