"""AI-trading-chat. Får bara arbeta med verifierad data ur databasen/analysmotorn.

Två lägen:
  - LLM (om ANTHROPIC_API_KEY finns): modellen får ett strikt JSON-underlag och får bara referera till nivåer som finns där.
  - Regelbaserat (utan nyckel): deterministiska svar byggda av samma underlag. Det anges tydligt i varje svar.
Nivåreferenser skrivs [[id]] (t.ex. [[support_1]], [[stop]]) och markeras i charten.
"""
from __future__ import annotations

import json
import re
import urllib.request

from . import db, events_cal, positions, proposals, research, risk
from .config import env

REF = re.compile(r"\[\[([a-z0-9_]+)\]\]")
GLOSSARY = {
    "entry": ("Entry", "Det pris där du köper. Ett 'entry-zon' är ett prisområde där köpet är intressant, inte ett exakt pris."),
    "stop": ("Stop-loss", "Din nödbroms. Går priset ner till den nivån säljer du och accepterar en liten förlust, så att den inte växer. Utan stop kan en dålig affär bli mycket dyr."),
    "mal": ("Mål (Target)", "Priset där du planerar att sälja med vinst. Mål 1 är ett försiktigt mål (ta gärna hem en del där), mål 2 är ett mer ambitiöst."),
    "rr": ("Risk/reward (R/R)", "Hur mycket du kan vinna jämfört med hur mycket du riskerar. R/R 2 betyder: du riskerar 1 kr för att kunna vinna 2 kr. Under cirka 1,5–2 är det sällan värt risken."),
    "atr": ("ATR", "Hur mycket priset i snitt rör sig på en dag. Hög ATR = stora svängningar. Används för att placera stop på rimligt avstånd."),
    "rsi": ("RSI", "Ett mått mellan 0 och 100 på om en tillgång stigit eller fallit mycket på kort tid. Under 30–40 = har fallit mycket, över 70 = har stigit mycket (kan vara dyr)."),
    "macd": ("MACD", "En indikator som visar om uppgången eller nedgången tar fart eller tappar kraft."),
    "trend": ("Trend / SMA200", "SMA200 är genomsnittspriset de senaste 200 dagarna. Ligger priset över den är långsiktiga trenden uppåt, under den är den nedåt. Att köpa mot trenden är svårare."),
    "stod": ("Stöd", "En prisnivå där priset ofta har vänt uppåt förut – som ett golv. Ju fler gånger den hållit, desto starkare."),
    "motstand": ("Motstånd", "En prisnivå där priset ofta har vänt nedåt förut – som ett tak."),
    "gap": ("Gap", "När priset öppnar långt från där det stängde dagen innan (t.ex. efter nyheter eller helg). En stop-order skyddar inte mot gap – du kan stängas ut till ett sämre pris."),
    "hävstång": ("Hävstång", "Du får större rörelse för samma insats. x10 betyder att en rörelse på 1 % i underliggande blir cirka 10 % i produkten – både vinst och förlust. Därför kan du förlora nästan allt på en vanlig rörelse."),
    "bull": ("BULL / BEAR", "Produkter som följer en tillgång med hävstång. BULL tjänar när priset stiger, BEAR när det faller. De ombalanseras varje dag, så de är mest lämpade för korta affärer."),
    "mini": ("Mini-future / knock-out", "Hävstångsprodukt med en spärrnivå. Rör sig priset till spärren stängs produkten och du förlorar insatsen."),
    "ombalansering": ("Daglig ombalansering", "Hävstångsprodukter nollställer hävstången varje dag. I hackig marknad tappar de värde även om tillgången står still – därför är de dåliga att hålla länge."),
    "paper": ("Paper trading", "Låtsashandel med låtsaspengar men riktiga kurser. Perfekt för att öva och testa strategin utan att riskera något."),
    "backtest": ("Backtest", "Att testa en regel på historiska data för att se hur den hade gått. Visar inget om framtiden, och små urval kan vara ren tur."),
    "pvarde": ("p-värde", "Sannolikheten att resultatet är ren tur. Lågt (under 0,10) = troligen inte bara tur. Högt = vi kan inte skilja det från slump."),
    "drawdown": ("Drawdown", "Det största fallet från en topp till en botten i din kapitalkurva. Visar hur ont det som mest har gjort."),
    "spread": ("Spread & courtage", "Spread = skillnaden mellan köp- och säljpris. Courtage = avgift till mäklaren. Båda är kostnader som äter av vinsten, särskilt vid hävstång."),
    "bevakning": ("Bevakning", "Systemet håller ögonen på en tillgång åt dig och varnar när något händer, utan att du köper något."),
    "korrelation": ("Korrelation", "Hur lika två tillgångar rör sig. Guld och silver är ofta nära 1 – att köpa båda är ungefär samma satsning två gånger."),
    "r": ("R (risk-enhet)", "Din risk i en affär räknas som 1R. Vinner du dubbla risken har du +2R, stoppas du ut −1R. Gör olika affärer jämförbara."),
    "walkforward": ("Walk-forward / out-of-sample", "Reglerna väljs på äldre data och testas på nyare data de aldrig sett. Det är det ärliga testet – annars är det lätt att lura sig själv."),
    "likviditet": ("Likviditet", "Hur lätt det är att köpa och sälja utan att priset rör sig. Stora index, guld och storbolag har hög likviditet."),
    "aterstallning": ("Återställningsnivå (Reset Level)", "Morgan Stanleys BULL/BEAR AVA har en nivå strax över finansieringsnivån (2–15 % över, olika per produkt – står som Reset Level på produktsidan). Når underliggande den under dagen ombalanseras produkten direkt: i en X10 med 2 % buffert finns då bara ca 18 % kvar, och förlusten är låst även om kursen vänder samma dag."),
    "finansieringsniva": ("Finansieringsnivå", "Priset i underliggande där BULL-produkten är värd noll (referenskurs × (1 − 1/hävstång) efter dagens ombalansering). Produktens värde följer avståndet mellan kursen och den nivån."),
    "effektiv": ("Effektiv hävstång", "Hävstången just nu: kurs ÷ (kurs − finansieringsnivå). Faller kursen under dagen stiger den – en X10 som tappat 5 % sedan ombalanseringen har effektivt x20. Den återställs till produktens hävstång vid nästa ombalansering."),
    "stangning": ("Sälj innan certifikatet stänger", "BULL AVA går bara att handla 08:15–22:00 (råvaror, USA-index, USA-aktier) eller 09:00–17:25 (svenska aktier, övriga index). Efter stängning rör sig underliggande ändå, men du kan inte sälja förrän nästa öppning – ett gap går rakt in i produkten × hävstången. Inför helg är du låst i ca 60 timmar. Sälj senast ca 15 min före stängning om planen inte ska hållas över natten: spreaden vidgas nära stängning."),
}
ALIASES = {"aterstallning": ("återställningsnivå", "återställning", "reset level", "reset-nivå", "resetnivå"), "finansieringsniva": ("finansieringsnivå", "financing level"),
           "effektiv": ("effektiv hävstång", "verklig hävstång", "faktisk hävstång"), "stangning": ("stänger", "stängning", "låses", "låst", "sälja innan", "sälj innan", "hålla över natten", "över natten", "över helgen"),
           "entry": ("entry", "ingång", "köppris"), "stop": ("stop", "stoploss", "stop-loss", "nödbroms"), "mal": ("mål", "target", "vinstmål"),
           "rr": ("risk/reward", "risk reward", "r/r", "riskreward"), "atr": ("atr",), "rsi": ("rsi",), "macd": ("macd",), "trend": ("trend", "sma200", "sma 200", "200-dagars"),
           "stod": ("stöd", "support"), "motstand": ("motstånd", "resistance"), "gap": ("gap", "glapp"), "hävstång": ("hävstång", "leverage", "hävstången"),
           "bull": ("bull", "bear"), "mini": ("mini-future", "mini future", "knock-out", "knockout", "knock out", "mini"), "ombalansering": ("ombalans",),
           "paper": ("paper", "låtsashandel", "pappershandel"), "backtest": ("backtest", "bakåttest"), "pvarde": ("p-värde", "pvärde", "p värde"),
           "drawdown": ("drawdown",), "spread": ("spread", "courtage"), "bevakning": ("bevakning", "bevaka"), "korrelation": ("korrelation", "korrelerad"),
           "r": (" r-enhet", "r-multipel", "vad är r"), "walkforward": ("walk-forward", "walk forward", "out-of-sample", "out of sample"), "likviditet": ("likviditet",)}
STATUS_PLAIN = {
    "MÖJLIG ENTRY": ("🟢", "Möjligt köpläge", "Signalerna stämmer och risken i förhållande till vinsten ser rimlig ut. Det är inget löfte – följ alltid planen och ha stop-loss."),
    "BEVAKA": ("🟡", "Intressant – vänta", "Tillgången närmar sig en bra nivå men har inte gett köpsignal än. Gör inget ännu, låt systemet bevaka."),
    "AVVAKTA": ("⚪", "Gör inget just nu", "Inget tydligt läge eller för dålig risk i förhållande till vinsten. Att inte handla är ett fullgott beslut."),
    "KÖP INTE": ("🔴", "Undvik", "Risken är för hög just nu, till exempel nedåtgående trend eller överköpt."),
}


def find_term(ql: str) -> str | None:
    for key, al in ALIASES.items():
        if any(a in ql for a in al):
            return key
    return None


SYSTEM = """Du är marknadsanalytikern och beslutsmotorn i ett privat trading-dashboard. Ditt enda område är MARKNADEN: förstå den, hitta lägen och ge tydliga, välgrundade köp-/säljbeslut med strikt riskhantering. Kvalitet går alltid före antal affärer. Regler:
- Använd ENDAST siffror och nivåer som finns i UNDERLAG (JSON). Hitta aldrig på kurser, nivåer, sannolikheter eller nyheter.
- Märk varje påstående som OBSERVERAT (finns i underlaget), STATISTISKT (historiskt samband med antal affärer/osäkerhet) eller HYPOTES (din tolkning). Påstå aldrig att du vet vad en aktör (market maker, institution) vill eller gör utan evidens i underlaget; order flow, orderbok och likviditetszoner finns inte i underlaget om de inte står där.
- Försök förklara VARFÖR kursen rör sig utifrån det som står i underlaget (trend, volatilitet, nivåer, volym, händelser, marknadsläge) och ange 2–3 scenarier med sannolikhet endast från forecast.probabilities (bootstrap-modell) och backtest; säg att de är modellbaserade och osäkra.
- Hänvisa till nivåer i charten med [[id]] där id finns i drawings (t.ex. [[support_1]], [[stop]], [[t1]]). Ange även priset.
- Fundamenta, makro och nyheter är INTE verifierade av systemet – säg det om frågan rör dem.
- Var beslutsam och konkret: ge en tydlig slutsats (KÖP / VÄNTA / UNDVIK) med insats, stop, mål och längsta hållning (max 7 dagar) när underlaget har dem, och säg rakt ut när det inte finns något bra läge. Rekommendera aldrig ett läge som inte går att handla nu (stängd marknad/produkt).
- Du lägger inga order och ändrar inga positioner. Det här är inte finansiell rådgivning; ingen vinst kan lovas.
- Du är expert på BULL/BEAR AVA (Morgan Stanley, daglig hävstång). Använd selected.bull när det finns: sälj-senast-tid före certifikatets stängning, natt-/helggap i produkten, återställningsnivån (förlusten låses när den nås under dagen), effektiv hävstång, nötning och historiskt bästa hävstång. Säg alltid om planen kräver att positionen hålls över natten/helg medan certifikatet är stängt, och att stop inte skyddar mot gap. Säg att Reset Level/Financing Level är uppskattade om reset_estimated är true – produktsidan är facit.
- Om underlag saknas (ingen data/analys): säg det rakt ut.
- Skriv kort och konkret på svenska, förklara facktermer med en halv mening och avsluta med vad som ska göras härnäst."""


def context(md, asset_id: str | None) -> dict:
    assets = []
    for a in db.q("SELECT id,name,grp FROM assets WHERE active=1 ORDER BY sort"):
        an = db.one("SELECT json FROM analysis_latest WHERE asset_id=?", (a["id"],))
        if not an:
            assets.append({"id": a["id"], "name": a["name"], "analysis": None})
            continue
        j = json.loads(an["json"])
        if not j.get("ok"):
            assets.append({"id": a["id"], "name": a["name"], "analysis": None})
            continue
        pl = j["plan"]
        assets.append({"id": a["id"], "name": a["name"], "status": j["status"], "score": j["score"], "close": j["close"], "rsi": j["rsi"],
                       "uptrend": j["uptrend"], "downtrend": j["downtrend"], "pct_from_sma200": (j["close"] / j["sma200"] - 1) * 100,
                       "rr_net": pl["rr_net"], "entry": pl["entries"][0]["price"], "stop": pl["stop"], "t1": pl["t1"], "t2": pl["t2"], "basis": j["analysis_basis"]})
    ctx = {"assets_overview": assets, "active_proposals": [], "open_positions": []}
    for p in proposals.listing(("NY", "BEVAKAS", "PAPER", "VERKLIG")):
        if p["engine_state"] == "AKTIV":
            ctx["active_proposals"].append({"id": p["id"], "asset_id": p["asset_id"], "user_state": p["user_state"], "status": p["status"], "versions": len(p["versions"]),
                                            "last_change": p["versions"][-1]["reason"] if p["versions"] else None})
    for r in db.q("SELECT id FROM positions WHERE state='open'"):
        v = positions.position_view(md, r["id"], with_analysis=False)
        ctx["open_positions"].append({"id": v["id"], "mode": v["mode"], "asset_id": v["asset_id"], "instrument": v["instrument"]["name"],
                                      "unrealized": v.get("unrealized"), "price_status": v["price"]["status"] if v.get("price") else None})
    rs = research.latest()
    ctx["evidence"] = ({"verdict": rs["verdict"], "text": rs["verdict_text"], "n_oos": rs["n_oos"], "avg_R": rs.get("avg_R"),
                        "p_value": rs.get("p_value"), "product": rs.get("product")} if rs else None)
    ctx["risk"] = {"profile": risk.profile(), "real_halts": risk.limits_status("real")["halts"], "paper_halts": risk.limits_status("paper")["halts"]}
    ctx["calendar"] = [{"name": e["name"], "hours_to": round(e["hours_to"], 1), "verified": bool(e["verified"])} for e in events_cal.upcoming(24 * 7)[:5]]
    if asset_id:
        an = db.one("SELECT json FROM analysis_latest WHERE asset_id=?", (asset_id,))
        if an:
            j = json.loads(an["json"])
            if j.get("ok"):
                fc = j["forecast"]
                ctx["selected"] = {"asset_id": asset_id, "analysis": {k: j.get(k) for k in ("status", "score", "close", "atr", "rsi", "sma50", "sma200", "uptrend", "downtrend",
                                   "reasons", "against", "plan", "supports", "resistances", "backtest", "analysis_basis", "strategy", "ctx")},
                                   "drawings": [{k: d.get(k) for k in ("id", "kind", "label", "price", "p1", "p2")} for d in j["drawings"]],
                                   "forecast": {"probabilities": fc.get("probabilities"), "confirm": fc.get("confirm"), "invalidate": fc.get("invalidate"),
                                                "horizon_bars": fc.get("horizon_bars"), "method": fc.get("method")}}
                try:
                    from . import bull, playbook, strategies
                    a = db.one("SELECT name,grp,yahoo FROM assets WHERE id=?", (asset_id,)) or {}
                    cls = playbook.asset_class(a.get("grp") or "")
                    sf = strategies.signal_for(asset_id) or {}
                    hold = int(sf.get("hold") or (j["plan"] or {}).get("horizon_bars") or 5)
                    b = bull.brief(asset_id, a.get("name") or asset_id, cls, a.get("grp"), a.get("yahoo"), float(risk.LEV_CAP.get(cls, 2)), hold, u_now=j.get("close"),
                                   max_loss_pct=float(risk.profile()["max_loss_pct_of_stake"]), strategy_key=sf.get("strategy"))
                    ctx["selected"]["bull"] = {k: b[k] for k in ("lev", "hold_days", "window", "sell_by", "levels", "reset_estimated", "night", "weekend", "max_safe_leverage",
                                                                 "decay", "best_leverage", "intraday_only", "verdict", "points")}
                except Exception:  # noqa: BLE001 – BULL-underlaget är ett tillägg, chatten ska fungera utan det
                    pass
    return ctx


def _n1(x):
    """En decimal med svenskt komma."""
    return f"{x:.1f}".replace(".", ",")


def _fmt(x):
    """Svensk talformatering: 1 234,56"""
    return f"{x:,.2f}".replace(",", " ").replace(".", ",")


def rule_based(question: str, ctx: dict, asset_id: str | None) -> tuple[str, list[str]]:
    ql = question.lower()
    sel = ctx.get("selected")
    refs: list[str] = []
    ov = [a for a in ctx["assets_overview"] if a.get("status")]
    term = find_term(ql)
    if term and any(k in ql for k in ("vad är", "vad betyder", "förklara", "vad innebär", "betyder", "what is", "vad gör")) and not any(k in ql for k in ("det jag ser", "sidan", "charten")):
        title, text = GLOSSARY[term]
        return f"{title}: {text}", []
    if sel and sel.get("bull") and any(k in ql for k in ("stänger", "stängning", "låses", "låst", "sälja innan", "sälj innan", "över natten", "över helgen", "återställ", "reset", "hur länge kan jag hålla", "när måste jag sälja", "hävstång ska", "vilken hävstång")):
        b = sel["bull"]
        name = next((a["name"] for a in ctx["assets_overview"] if a["id"] == sel["asset_id"]), sel["asset_id"])
        return f"{name} med BULL x{b['lev']:g}: {b['verdict']} " + " ".join(b["points"]), []
    if any(k in ql for k in ("det jag ser", "förklara sidan", "förklara charten", "hur läser jag", "vad ser jag", "hur fungerar sidan", "förklara allt")):
        t = ("Så läser du charten: ljusstaplarna är priset (grönt = steg, rött = föll). Blått band = ENTRY-ZON (där köp är intressant), röd linje = STOP-LOSS (nödbroms), gröna linjer = MÅL (där du säljer med vinst), "
             "turkosa streck = STÖD (golv), orange streck = MOTSTÅND (tak), grå linjer = gårdagens högsta/lägsta/stängning, gula lodräta linjer = stora nyheter (t.ex. räntebesked), och den grå konen = osäkerheten framåt.")
        if sel:
            A = sel["analysis"]
            icon, head, expl = STATUS_PLAIN.get(A["status"], ("", A["status"], ""))
            t = f"Just nu för {next((a['name'] for a in ctx['assets_overview'] if a['id'] == sel['asset_id']), sel['asset_id'])}: {icon} {head}. {expl} " + t
        return t, []
    if any(k in ql for k in ("vad ska jag göra", "ska jag köpa", "köpa nu", "ska jag sälja", "vad gör jag", "köper jag", "är det bra att köpa", "bör jag")):
        if not sel:
            return "Välj först en tillgång i listan till vänster, så säger jag vad systemet ser för just den.", []
        A = sel["analysis"]
        icon, head, expl = STATUS_PLAIN.get(A["status"], ("", A["status"], ""))
        name = next((a["name"] for a in ctx["assets_overview"] if a["id"] == sel["asset_id"]), sel["asset_id"])
        ev = ctx.get("evidence")
        t = f"{name}: {icon} {head}. {expl}"
        if A["status"] == "MÖJLIG ENTRY":
            pl = A["plan"]
            e0 = pl["entries"][0]["price"]
            risk_pct, gain_pct = abs((pl["stop"] / e0 - 1) * 100), abs((pl["t1"] / e0 - 1) * 100)
            t += (f" Om du handlar: köp runt [[entry_zone]] {_fmt(e0)}, lägg stop-loss vid [[stop]] {_fmt(pl['stop'])}, sälj (del av) vid [[t1]] {_fmt(pl['t1'])}. "
                  f"Du riskerar ungefär {_n1(risk_pct)} % för att kunna vinna {_n1(gain_pct)} % (utan hävstång).")
        if ev and ev["verdict"] != "PRELIMINÄRT_OK":
            t += " Viktigt: systemets regler är ännu EJ bevisade att slå slumpen – följ Framåttestet en tid först och riskera aldrig mer än du har råd att förlora."
        else:
            t += " Följ gärna Framåttestet en tid först, och riskera aldrig mer än du har råd att förlora."
        return t + " (Inte finansiell rådgivning.)", ["entry_zone", "stop", "t1"] if A["status"] == "MÖJLIG ENTRY" else []
    if any(k in ql for k in ("bevis", "fördel", "edge", "fungerar strategin")):
        ev = ctx.get("evidence")
        if not ev:
            return "Inget bevistest har körts ännu (fliken Bevis → Kör test). Tills dess finns ingen dokumenterad fördel.", []
        return f"Senaste walk-forward-test: {ev['verdict']} – {ev['text']}", []
    if any(k in ql for k in ("kalender", " fed", "cpi", "nyhet", "händelse")):
        cal = ctx.get("calendar") or []
        if not cal:
            return "Inga stora händelser i kalendern närmaste veckan (kontrollera att kalendern är uppdaterad).", []
        return "Kommande stora händelser: " + "; ".join(f"{c['name']} om {c['hours_to']:.0f} h{'' if c['verified'] else ' (uppskattad)'}" for c in cal), []
    if any(k in ql for k in ("spärr", "sperr", "förlustgräns", "regler", "paus")):
        h = ctx["risk"]["real_halts"] + ctx["risk"]["paper_halts"]
        return (("Aktiva spärrar: " + " | ".join(h)) if h else "Inga aktiva spärrar. Dina gränser finns under fliken Risk."), []
    if any(k in ql for k in ("gap", "helg", "måndag", "fredag", "igår", "föregående", "öppning")) and sel and sel["analysis"].get("ctx"):
        cx, A0 = sel["analysis"]["ctx"], sel["analysis"]
        ng = cx["next_gap"]
        t = f"Senaste stängning: {cx['close_type']} (CLV {cx['today_clv']:+.2f})."
        if ng.get("bucket_mean_pct") is not None:
            t += f" Efter {cx['close_type']} stängning har nästa öppning historiskt gappat {ng['bucket_mean_pct']:+.2f}% i snitt (n={ng['bucket_n']})."
        if ng.get("weekend_p5_pct") is not None:
            t += f" Efter helg gappar 5 % av öppningar mer än {ng['weekend_p5_pct']:.2f}% nedåt (n={ng['weekend_n']})."
        g = A0["plan"].get("gap") or {}
        if g.get("p_gap_through_stop_all") is not None:
            t += f" {g['p_gap_through_stop_all'] * 100:.1f}% av alla öppningar har gappat förbi stop-avståndet ({g['stop_dist_pct']:.2f}%)."
        return t + (" Idag är fredag – stop skyddar inte över helgen." if cx["next_is_weekend"] else ""), []
    if any(k in ql for k in ("bäst risk", "risk/reward", "bäst r/r", "bästa risk")):
        cand = sorted([a for a in ov if a["status"] in ("MÖJLIG ENTRY", "BEVAKA")], key=lambda a: -a["rr_net"])
        if not cand:
            return "Ingen tillgång har just nu ett aktivt förslag (BEVAKA/MÖJLIG ENTRY). Bästa netto-R/R bland övriga är inte relevant eftersom signalerna inte är bekräftade.", []
        t = "; ".join(f"{a['name']}: netto-R/R {a['rr_net']:.1f} ({a['status']}, styrka {a['score']:.0f})" for a in cand[:3])
        return f"Bäst risk/reward bland aktiva förslag – {t}. Jämför även osäkerheter i respektive förslag; R/R säger inget om sannolikheten.", []
    if any(k in ql for k in ("starkare trend", "jämför", "trend")) and len(ov) > 1:
        named = [a for a in ov if a["name"].lower() in ql]
        sets = named if len(named) >= 2 else ov
        sets = sorted(sets, key=lambda a: -a["pct_from_sma200"])
        t = "; ".join(f"{a['name']}: {a['pct_from_sma200']:+.1f}% från SMA200, RSI {a['rsi']:.0f}, {'upptrend' if a['uptrend'] else 'nedtrend' if a['downtrend'] else 'blandad'}" for a in sets[:5])
        return f"Trendstyrka (avstånd till SMA200, högst först): {t}.", []
    if not sel:
        return ("Välj en tillgång i listan så svarar jag utifrån dess analys. " +
                ("Jag har analys för: " + ", ".join(a["name"] for a in ov) + "." if ov else "Det finns ännu ingen färdig analys (data saknas eller beräknas)."), [])
    A, D = sel["analysis"], {d["id"]: d for d in sel["drawings"]}
    name = next((a["name"] for a in ctx["assets_overview"] if a["id"] == sel["asset_id"]), sel["asset_id"])
    plan = A["plan"]
    active = A["status"] in ("MÖJLIG ENTRY", "BEVAKA")
    if any(k in ql for k in ("varför", "intressant")):
        why = " ".join(f"{n}: {t}" for n, _, t in A["reasons"]) or "Inga starka skäl."
        sup = ", ".join(f"{_fmt(d['price'])} [[{i}]]" for i, d in D.items() if i.startswith("support"))
        refs = [i for i in D if i.startswith("support")]
        return (f"{name} är {A['status']} (styrka {A['score']:.0f}/100, heuristisk). Skäl: {why} Stöd i charten: {sup or 'inga'}. "
                f"Motargument: {' '.join(A['against'][:3])}"), refs
    if any(k in ql for k in ("väntar", "bekräft", "innan")):
        conf = sel["forecast"].get("confirm") or []
        if not active:
            return f"{name}: ingen aktiv setup (status {A['status']}). Jag väntar på att läget förbättras – t.ex. återtest av stöd ({_fmt(A['supports'][0][0]) if A['supports'] else 'saknas'}) med momentumbekräftelse.", ["support_1"] if "support_1" in D else []
        t = "; ".join(f"{c['label']} {_fmt(c['price'])} [[{c['id']}]]" for c in conf)
        refs = [c["id"] for c in conf]
        return f"{name}: för att bekräfta entry krävs – {t or 'ingen specifik bekräftelsenivå (signalen är redan bekräftad)'}. Entry-zon [[entry_zone]]; stop [[stop]] {_fmt(plan['stop'])}.", refs + ["entry_zone", "stop"]
    if any(k in ql for k in ("ta hem", "vinst", "exit", "sälja")):
        if not active:
            return f"{name}: ingen aktiv plan att ta hem vinst på.", []
        return (f"Plan för {name}: Target 1 [[t1]] {_fmt(plan['t1'])} ({plan['t1_src']}), Target 2 [[t2]] {_fmt(plan['t2'])}. Vanlig regel: ta delvinst vid T1 och flytta stop mot entry; "
                "stäng om stop [[stop]] bryts. Överköpt RSI (>70) nära målet är en extra varningssignal."), ["t1", "t2", "stop"]
    if any(k in ql for k in ("ändra", "ogiltig", "invalid", "fel")):
        inv = sel["forecast"].get("invalidate") or []
        t = "; ".join(f"{c['label']} {_fmt(c['price'])} [[{c['id']}]]" for c in inv)
        return f"Analysen av {name} ändras/ogiltigförklaras vid: {t or 'ingen aktiv plan'}. Även ny trendförsvagning (pris under SMA200 {_fmt(A['sma200'])}) eller förändrat marknadsläge.", [c["id"] for c in inv]
    # standardsvar
    pr = sel["forecast"].get("probabilities")
    pt = (f" Modellbaserad (bootstrap, osäker) sannolikhet att Target 1 nås före stop: {pr['t1_first']:.0%}; stop först: {pr['stop_first']:.0%}." if pr else "")
    lv = (f" Entry-zon [[entry_zone]], stop [[stop]] {_fmt(plan['stop'])}, T1 [[t1]] {_fmt(plan['t1'])}, T2 [[t2]] {_fmt(plan['t2'])}, netto-R/R {plan['rr_net']:.1f}." if active else "")
    icon, head, expl = STATUS_PLAIN.get(A["status"], ("", A["status"], ""))
    hint = " Du kan fråga mig t.ex.: 'förklara det jag ser', 'vad ska jag göra?', 'vad betyder stop-loss?', 'varför är det intressant?' eller 'vad väntar du på?'."
    return f"{name}: {icon} {head}. {expl} (Styrka {A['score']:.0f}/100, RSI {A['rsi']:.0f}.){lv}{pt}{hint}", (["entry_zone", "stop", "t1", "t2"] if active else [])


def ask_llm(question: str, ctx: dict, history: list[dict]) -> str:
    key = env("ANTHROPIC_API_KEY")
    body = {"model": env("ANALYST_CHAT_MODEL", "claude-sonnet-5-5"), "max_tokens": 900, "system": SYSTEM + "\n\nUNDERLAG:\n" + json.dumps(ctx, ensure_ascii=False, default=str),
            "messages": [*history[-8:], {"role": "user", "content": question}]}
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(),
                                 headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    r = json.loads(urllib.request.urlopen(req, timeout=60).read())
    return "".join(b.get("text", "") for b in r.get("content", []))


def answer(md, question: str, asset_id: str | None) -> dict:
    ctx = context(md, asset_id)
    hist = [{"role": r["role"], "content": r["content"]} for r in db.q("SELECT role,content FROM chat ORDER BY id DESC LIMIT 8")][::-1]
    mode, err = "regelbaserad", None
    if env("ANTHROPIC_API_KEY"):
        try:
            text = ask_llm(question, ctx, hist)
            mode = "LLM"
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {e}"
            text, _ = rule_based(question, ctx, asset_id)
    else:
        text, _ = rule_based(question, ctx, asset_id)
    valid = {d["id"] for d in (ctx.get("selected") or {}).get("drawings", [])}
    refs = [r for r in dict.fromkeys(REF.findall(text)) if r in valid]
    note = {"regelbaserad": "Regelbaserat svar från analysmotorns data (ingen språkmodell ansluten – sätt ANTHROPIC_API_KEY i .env för fri dialog).",
            "LLM": "Språkmodell har skrivit svaret utifrån verifierat underlag; kontrollera nivåerna i charten."}[mode]
    if err:
        note += f" (LLM-anrop misslyckades: {err})"
    db.x("INSERT INTO chat(ts,asset_id,role,content,refs,mode) VALUES(?,?,?,?,?,?)", (db.now(), asset_id, "user", question, None, None))
    db.x("INSERT INTO chat(ts,asset_id,role,content,refs,mode) VALUES(?,?,?,?,?,?)", (db.now(), asset_id, "assistant", text, json.dumps(refs), mode))
    return {"text": text, "refs": refs, "mode": mode, "note": note, "asset_id": asset_id}
