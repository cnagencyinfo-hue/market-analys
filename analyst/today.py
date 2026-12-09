"""'Idag'-översikt för nybörjare: stämning, de hetaste, nästa stora händelse och en kom-igång-checklista."""
from __future__ import annotations

import time

from . import db, events_cal, scanner


def _mood(items: list[dict]) -> dict:
    an = [i for i in items if i["heat"] is not None]
    if len(an) < 5:
        return {"label": "Okänd", "text": "För få analyser färdiga ännu för att bedöma marknadens stämning.", "share_up": None}
    up = sum(1 for i in an if i.get("uptrend"))
    down = sum(1 for i in an if i.get("downtrend"))
    share = up / len(an)
    if share >= 0.60:
        return {"label": "Uppåt", "share_up": share, "text": f"Övervägande uppåt: {up} av {len(an)} tillgångar ligger över sin långsiktiga trend."}
    if share <= 0.40:
        return {"label": "Svag", "share_up": share, "text": f"Svag: bara {up} av {len(an)} tillgångar ligger över sin långsiktiga trend ({down} pekar nedåt). Att köpa mot trenden är svårare."}
    return {"label": "Blandad", "share_up": share, "text": f"Blandad: {up} av {len(an)} tillgångar pekar uppåt, resten är neutrala eller nedåt."}


def _headline(items: list[dict]) -> str:
    entry = sum(1 for i in items if i.get("status") == "MÖJLIG ENTRY")
    watch = sum(1 for i in items if i.get("status") == "BEVAKA")
    if entry:
        return f"{entry} möjliga köplägen och {watch} intressanta att bevaka. Inget är ett löfte – öva gärna först med paper trading."
    if watch:
        return f"Inga färdiga köplägen, men {watch} intressanta att bevaka. Att vänta på bekräftelse är ett bra beslut."
    return "Lugnt just nu: inga tydliga lägen. Att inte göra något är också ett beslut."


def checklist() -> list[dict]:
    """Kom-igång-steg som kan avgöras från databasen. Klienten lägger till 'läst guiden' och 'öppnat en tillgång'."""
    def n(sql):
        return (db.one(sql) or {"n": 0})["n"]
    return [
        {"id": "ask_ai", "label": "Fråga AI-analytikern något", "done": n("SELECT COUNT(*) n FROM chat WHERE role='user'") > 0},
        {"id": "watch", "label": "Bevaka ett läge (knappen Bevaka)", "done": n("SELECT COUNT(*) n FROM proposals WHERE user_state IN ('BEVAKAS','PAPER','VERKLIG')") > 0},
        {"id": "paper_open", "label": "Öppna din första övningsaffär (paper trading)", "done": n("SELECT COUNT(*) n FROM positions WHERE mode='paper'") > 0},
        {"id": "paper_closed", "label": "Stäng en övningsaffär och se resultatet", "done": n("SELECT COUNT(*) n FROM positions WHERE mode='paper' AND state='closed'") > 0},
        {"id": "journal", "label": "Skriv en rad i journalen om varför du gjorde affären", "done": n("SELECT COUNT(*) n FROM journal") > 0},
    ]


def build(md) -> dict:
    items = scanner.rank(md)["items"]
    hot = [i for i in items if i["tier"] == "hot"][:3]
    now = time.time()
    nxt = None
    for e in events_cal.upcoming(24 * 14, now):
        if e["impact"] == "high" and e["ts"] >= now:
            nxt = {"name": e["name"], "hours_to": e["hours_to"], "verified": bool(e["verified"])}
            break
    return {
        "headline": _headline(items), "mood": _mood(items),
        "hot": [{"id": i["id"], "name": i["name"], "status": i["status"], "heat": i["heat"], "reason": i["reasons"][0], "price": i["price"], "change_pct": i["change_pct"]} for i in hot],
        "counts": {"analysed": sum(1 for i in items if i["heat"] is not None), "total": len(items), "pending": sum(1 for i in items if i["tier"] == "pending")},
        "next_event": nxt, "checklist": checklist(),
        "paper": {"open": (db.one("SELECT COUNT(*) n FROM positions WHERE mode='paper' AND state='open'") or {"n": 0})["n"],
                  "closed": (db.one("SELECT COUNT(*) n FROM positions WHERE mode='paper' AND state='closed'") or {"n": 0})["n"]},
        "safety": "Systemets regler är ännu inte bevisade att slå slumpen. Börja med paper trading och riskera aldrig mer än du har råd att förlora.",
    }
