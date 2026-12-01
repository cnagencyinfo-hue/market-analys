"""Händelsekalender (Fed, jobbdata, inflation). Ärlig verifieringsstatus per händelse:
  verified=1  hämtad från officiell källa (federalreserve.gov) eller bekräftad av användaren
  verified=0  UPPSKATTAD från regel (BLS blockerar automatisk hämtning) – kontrollera själv
"""
from __future__ import annotations

import re
import time
import urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import db

NY = ZoneInfo("America/New_York")
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
FED_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"


def parse_fomc(html: str) -> list[tuple[int, int, int]]:
    """Returnerar (år, månad, beslutsdag) ur Fed:s mötesöversikt."""
    text = re.sub(r"<[^>]+>", " ", html)
    heads = [(m.start(), int(m.group(1))) for m in re.finditer(r"(20\d\d) FOMC Meetings", text)]
    out = []
    for n, (pos, year) in enumerate(heads):
        end = heads[n + 1][0] if n + 1 < len(heads) else pos + 12000
        seg = text[pos:end]
        for m in re.finditer(r"(" + "|".join(MONTHS) + r")(?:/(" + "|".join(MONTHS) + r"))?\s+(\d{1,2})(?:\s*-\s*(\d{1,2}))?\*?(?!\s*[-,]|\d)", seg):
            mon_end = m.group(2) or m.group(1)
            day = int(m.group(4) or m.group(3))
            pre = seg[max(0, m.start() - 12):m.start()]
            if "Released" in pre or "issued" in pre:
                continue
            out.append((year, MONTHS.index(mon_end) + 1, day))
    return sorted(set(out))


def refresh_fomc() -> int:
    req = urllib.request.Request(FED_URL, headers={"User-Agent": "Mozilla/5.0"})
    html = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "replace")
    n = 0
    for y, m, d in parse_fomc(html):
        if y < date.today().year:
            continue
        ts = int(datetime(y, m, d, 14, 0, tzinfo=NY).timestamp())            # räntebesked 14:00 ET
        n += _add(ts, "FOMC räntebesked", "FOMC", "high", "federalreserve.gov", 1)
    return n


def _add(ts, name, kind, impact, source, verified) -> int:
    try:
        db.x("INSERT INTO calendar(ts,name,kind,impact,source,verified) VALUES(?,?,?,?,?,?)", (ts, name, kind, impact, source, verified))
        return 1
    except Exception:  # noqa: BLE001 - redan inlagd
        return 0


def _first_friday(y, m) -> date:
    d = date(y, m, 1)
    return d + timedelta(days=(4 - d.weekday()) % 7)


def seed_estimates(months: int = 4) -> int:
    """UPPSKATTADE datum (regel, ej verifierade). Användaren kan korrigera/bekräfta."""
    n, t = 0, date.today()
    for k in range(months):
        y, m = (t.year + (t.month - 1 + k) // 12, (t.month - 1 + k) % 12 + 1)
        f = _first_friday(y, m)
        n += _add(int(datetime(f.year, f.month, f.day, 8, 30, tzinfo=NY).timestamp()), "USA jobbdata (NFP) – uppskattad", "NFP", "high", "regel (ej verifierad)", 0)
        c = date(y, m, 12)
        while c.weekday() >= 5:
            c += timedelta(days=1)
        n += _add(int(datetime(c.year, c.month, c.day, 8, 30, tzinfo=NY).timestamp()), "USA KPI/inflation – uppskattad", "CPI", "high", "regel (ej verifierad)", 0)
    return n


def refresh() -> dict:
    out = {"fomc": 0, "estimates": 0, "error": None}
    try:
        out["fomc"] = refresh_fomc()
    except Exception as e:  # noqa: BLE001
        out["error"] = f"FOMC kunde inte hämtas: {type(e).__name__}: {e}"
    out["estimates"] = seed_estimates()
    return out


def upcoming(hours: float = 24 * 14, now: float | None = None) -> list[dict]:
    now = now or time.time()
    rows = db.q("SELECT * FROM calendar WHERE ts BETWEEN ? AND ? ORDER BY ts", (now - 6 * 3600, now + hours * 3600))
    for r in rows:
        r["hours_to"] = (r["ts"] - now) / 3600
    return rows


def blackout(profile: dict, now: float | None = None) -> dict | None:
    """Stor händelse nära i tid? Inga nya entries från X h före till Y h efter."""
    now = now or time.time()
    b, a = profile.get("event_blackout_before_h", 12), profile.get("event_blackout_after_h", 2)
    for r in db.q("SELECT * FROM calendar WHERE impact='high' AND ts BETWEEN ? AND ? ORDER BY ts", (now - a * 3600, now + b * 3600)):
        r["hours_to"] = (r["ts"] - now) / 3600
        return r
    return None
