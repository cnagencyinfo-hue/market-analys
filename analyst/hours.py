"""När går BULL/BEAR-certifikat (Avanza Markets, ändelse "AVA", utfärdare Morgan Stanley) att handla?
Handelsplats: First North Stockholm – INTE samma som underliggande marknad.

KÄLLA (Avanzas egen hjälpsida "Vilka öppettider gäller för Avanza Markets?", läst 2026-12-12):
  • AVA-produkter handlas vardagar 08:15–22:00, men BARA de med underliggande råvaror, utvalda globala index, valutor och
    amerikanska aktier. Övriga värdepapper handlas 09:00–17:25 "med vissa undantag beroende på underliggande tillgång".
  • Avvikelser kan förekomma vid halvdagar och vid sommar-/vintertidsomställningar i utlandet.
Vi vet INTE vilka index Avanza räknar som "utvalda": amerikanska index (Nasdaq 100, S&P 500, Dow, Russell) antas gå till 22:00 (produktsidan för
BULL NASDAQ X3 AVA 1 visar kurs efter 22:00), övriga index tolkas försiktigt som 09:00–17:25.
Svenska helgdagar räknas som stängt (enligt Nordnet; Avanza säger bara "vardagar").
Produktens egen sida på Avanza är alltid facit – detta är en VARNING, aldrig en garanti.

Vanliga orsaker till att en produkt inte går att handla:
  1) Utanför produktens tidsfönster (kväll/natt/helg) – terminerna går, certifikatet inte.
  2) Svensk helgdag.
  3) Underliggande marknad stängd: utställaren (market maker) sätter då väldigt breda priser eller drar tillbaka dem
     (produktsidan visar t.ex. "Spread 15 %" – en bred spread är i sig en varningssignal).
  4) Utställaren kan inte ställa priser (tekniska problem, hög volatilitet) – likviditetsrisk enligt Avanzas kunskapsprov.
  5) Produkten knockats/avslutats (mini futures) eller är pausad.
Ingen automatik: det här är bara en uppgift som visas i planen och köpnotisen.
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Stockholm")
OPEN, CLOSE = dt.time(8, 15), dt.time(22, 0)
DAY_OPEN, DAY_CLOSE = dt.time(9, 0), dt.time(17, 25)          # "övriga värdepapper"
SOURCE = "Avanza Markets öppettider (hjälpsidan); produktens egen sida är facit"
US_INDEX = {"^NDX", "^GSPC", "^DJI", "^IXIC", "^RUT", "^MID", "^NYA", "NQ=F", "ES=F"}


def _easter(y: int) -> dt.date:
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mo = (h + l - 7 * m + 114) // 31
    da = (h + l - 7 * m + 114) % 31 + 1
    return dt.date(y, mo, da)


def holidays(y: int) -> dict[dt.date, str]:
    e = _easter(y)
    ms = next(dt.date(y, 6, d) for d in range(19, 26) if dt.date(y, 6, d).weekday() == 4)   # midsommarafton: fredagen 19–25 juni
    return {dt.date(y, 1, 1): "Nyårsdagen", dt.date(y, 1, 6): "Trettondedag jul", e - dt.timedelta(days=2): "Långfredagen",
            e + dt.timedelta(days=1): "Annandag påsk", dt.date(y, 5, 1): "Första maj", e + dt.timedelta(days=39): "Kristi himmelsfärd",
            dt.date(y, 6, 6): "Nationaldagen", ms: "Midsommarafton", dt.date(y, 12, 24): "Julafton", dt.date(y, 12, 25): "Juldagen",
            dt.date(y, 12, 26): "Annandag jul", dt.date(y, 12, 31): "Nyårsafton"}


def _is_trading_day(d: dt.date) -> str | None:
    """None = handelsdag, annars orsaken."""
    if d.weekday() >= 5:
        return "helg"
    return holidays(d.year).get(d)


def status(now: dt.datetime | None = None) -> dict:
    n = (now or dt.datetime.now(TZ)).astimezone(TZ)
    why = _is_trading_day(n.date())
    t = n.time()
    if why:
        is_open, reason = False, f"Stängt ({why.lower()}) – certifikaten går inte att handla."
    elif t < OPEN:
        is_open, reason = False, "Stängt – öppnar 08:15."
    elif t > CLOSE:
        is_open, reason = False, "Stängt – öppnar nästa handelsdag 08:15."
    else:
        is_open, reason = True, "Öppet (08:15–22:00)."
    d = n.date() + dt.timedelta(days=1) if (why or t > CLOSE) else n.date()
    while _is_trading_day(d):
        d += dt.timedelta(days=1)
    nxt = dt.datetime.combine(d, OPEN, TZ) if not is_open else None
    return {"open": is_open, "reason": reason, "next_open": nxt.isoformat() if nxt else None, "source": SOURCE,
            "note": "Terminer och aktier kan röra sig när certifikatet är stängt – då kan du inte köpa eller sälja, och gap kan komma vid öppning."}


# ------------------------------------------------------------------ per tillgång: får du handla den NU?
MAX_QUOTE_AGE_S = 900          # äldre kurs än 15 min under öppen marknad = vi vet inte vad som händer: föreslå inget
def window_for(grp: str | None, yahoo: str | None) -> tuple[dt.time, dt.time]:
    """Tidsfönster för AVA-produkter på tillgången (se källan i modulens huvud)."""
    g = (grp or "").lower()
    y = yahoo or ""
    if g.startswith("råvaror") or y.endswith("=X"):
        return OPEN, CLOSE
    if g.startswith("index"):
        return (OPEN, CLOSE) if y in US_INDEX else (DAY_OPEN, DAY_CLOSE)
    if g.startswith("sverige") or "." in y.replace("BRK.B", ""):
        return DAY_OPEN, DAY_CLOSE
    return OPEN, CLOSE                                                            # amerikanska aktier


def venue_reason(window: tuple[dt.time, dt.time] = (OPEN, CLOSE), now: dt.datetime | None = None) -> str | None:
    """None = certifikatets tidsfönster är öppet, annars orsaken."""
    n = (now or dt.datetime.now(TZ)).astimezone(TZ)
    why = _is_trading_day(n.date())
    o, c = window
    if why:
        return f"Stängt ({why.lower()}) – certifikaten går inte att handla."
    if n.time() < o:
        return f"Stängt – öppnar {o.strftime('%H:%M')}."
    if n.time() > c:
        return f"Stängt sedan {c.strftime('%H:%M')} – öppnar nästa handelsdag {o.strftime('%H:%M')}."
    return None


def judge(fr: dict | None, price, window: tuple[dt.time, dt.time] = (OPEN, CLOSE), now: dt.datetime | None = None) -> dict:
    """Ren bedömning utan nätverk/databas: certifikatets tidsfönster + underliggande marknad + kursens ålder.
    fr = kursens freshness (market_open, age_s). Okänt räknas som INTE ok."""
    reasons: list[str] = []
    vr = venue_reason(window, now)
    if vr:
        reasons.append(vr)
    o, c = window
    venue_open = not reasons
    fr = fr or {}
    und_open, age = fr.get("market_open"), fr.get("age_s")
    if und_open is False:
        reasons.append("Underliggande marknad är stängd – kursen är gammal och produkten har inget riktigt pris (utställaren sätter breda priser eller drar tillbaka dem).")
    elif price is None:
        reasons.append("Ingen pålitlig kurs just nu – kan inte kontrollera att marknaden är öppen.")
    elif und_open is None:
        reasons.append("Kan inte avgöra om marknaden är öppen – kontrollera själv.")
    elif age is None or age > MAX_QUOTE_AGE_S:
        reasons.append(f"Kursen är {'okänd' if age is None else str(age // 60) + ' min'} gammal – inget köpförslag förrän den är färsk.")
    return {"ok": not reasons, "reasons": reasons, "underlying_open": und_open, "venue_open": venue_open, "window": [o.strftime("%H:%M"), c.strftime("%H:%M")]}


def tradable(md, asset_id: str, live: bool = True, now: dt.datetime | None = None) -> dict:
    """Går just den här tillgångens BULL att köpa med ett riktigt läge nu? Kräver BÅDE att certifikatets tidsfönster är öppet
    OCH att den underliggande marknaden är öppen med en färsk kurs (annars är priset i produkten en gissning från utställaren).
    Kan något inte kontrolleras räknas det som INTE ok (hellre vänta än föreslå fel)."""
    from . import db
    a = db.one("SELECT grp, yahoo FROM assets WHERE id=?", (asset_id,)) or {}
    w = window_for(a.get("grp"), a.get("yahoo"))
    try:
        q = md.quote(asset_id, cache_only=not live)
        return judge(q.get("freshness"), q.get("price"), w, now)
    except Exception:
        return {"ok": False, "reasons": ["Kunde inte kontrollera marknadens status – inget köpförslag just nu."], "underlying_open": None, "venue_open": None, "window": [w[0].strftime("%H:%M"), w[1].strftime("%H:%M")]}
