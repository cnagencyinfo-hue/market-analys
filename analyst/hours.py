"""När går BULL/BEAR-certifikat att handla? (svensk handelsplats – INTE samma som underliggande marknad)

Källa: Nordnets publika sida "Vilka handelstider gäller för produkter i Nordnet Markets" (certifikaten handlas på
Nasdaq First North, helgfria vardagar 08:15–21:55 svensk tid). Avanza publicerar ingen egen tabell vi kunnat läsa:
produktens egen sida på Avanza är facit. Därför visas detta som VARNING, aldrig som garanti.

Vanliga orsaker till att en produkt inte går att handla trots att "marknaden" rör sig:
  1) Utanför 08:15–21:55 (kvällar, nätter, helger) – terminerna går, certifikatet inte.
  2) Svensk helgdag (t.ex. Kristi himmelsfärd, midsommarafton, 6 juni) – stängt även om USA är öppet.
  3) Produkten har knockats/avslutats (mini/turbo) eller utställaren har tillfälligt inga priser.
  4) FTSE 100 Bull/Bear stänger redan 17:25.
Ingen automatik: det här är bara en uppgift som visas i planen och köpnotisen.
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Stockholm")
OPEN, CLOSE = dt.time(8, 15), dt.time(21, 55)
SOURCE = "Nordnets handelstabell (Avanza kan avvika – kolla produktens sida)"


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
        is_open, reason = True, "Öppet (08:15–21:55)."
    d = n.date() + dt.timedelta(days=1) if (why or t > CLOSE) else n.date()
    while _is_trading_day(d):
        d += dt.timedelta(days=1)
    nxt = dt.datetime.combine(d, OPEN, TZ) if not is_open else None
    return {"open": is_open, "reason": reason, "next_open": nxt.isoformat() if nxt else None, "source": SOURCE,
            "note": "Terminer och aktier kan röra sig när certifikatet är stängt – då kan du inte köpa eller sälja, och gap kan komma vid öppning."}
