"""Dagens bästa affärer: EN lista som skärmen och köpnotiserna delar, så att de aldrig säger olika saker.

Urval (samma regler som monitor.check_strategy_signals, som anropar candidates() härifrån):
  tillgångens egen validerade strategi ger köpläge  +  inte redan öppen position  +  marknaden/certifikatet öppet och kursen färsk
  +  riskreglerna (max positioner, total risk, korrelation, dagsgräns) klarar det, ackumulerat i prioritetsordning.
Ordning: mest volatila först (se risk.pick_buys / monitor). Ingen ranking påstår att något 'kommer' stiga – siffrorna är plan och historik.
Inga order skickas någonsin; du köper själv hos mäklaren och registrerar köpet."""
from __future__ import annotations

import time

from . import db, events_cal, forward, hours, playbook, radar, risk, strategies

TOP_N = 3
FOCUS = ("nasdaq-100", "xixic")        # användarens huvudfokus (Avanzas BULL NASDAQ följer sannolikt Nasdaq 100): vid lika läge och delad risk går dessa först



def focus_mode() -> str:
    """'nasdaq' (standard): bara Nasdaq ger köplägen och köpnotiser. 'alla': alla tillgångar tävlar om platserna som förut."""
    return "alla" if db.setting("focus_mode", "nasdaq") == "alla" else "nasdaq"


def in_focus(aid: str) -> bool:
    return aid in FOCUS or focus_mode() == "alla"


def _order(c: dict) -> tuple:
    f = FOCUS.index(c["asset_id"]) if c["asset_id"] in FOCUS else len(FOCUS)
    return (f, -c["prio"])


def make_cand(md, aid: str, pk: dict, sf: dict, prof: dict, cap_, rpct_) -> dict:
    """Kandidat (plan + hävstångsprodukt + insats + marknadsstatus) för en signal – delas av skärmen och notiserna."""
    tr = hours.tradable(md, aid)
    grp = (db.one("SELECT grp FROM assets WHERE id=?", (aid,)) or {"grp": ""})["grp"]
    lp = risk.product_table(aid, strategies.plan_of(sf), sf["atr"], sf["hold"], prof)
    z = risk.sizing(aid, playbook.asset_class(grp), lp, 5000, cap_, rpct_)
    row = next(r for r in lp["rows"] if r["lev"] == z["lev"])
    return {"asset_id": aid, "pk": pk, "sf": sf, "z": z, "row": row, "grp": grp, "stake": z["stake"], "lev": z["lev"],
            "loss_pct": row["loss_at_stop_pct"], "risk_kr": z["risk_kr"], "prio": sf["atr"] / sf["entry"] * 100, "venue": tr}


def candidates(md, skip_owned: bool = True, only_open: bool = True) -> tuple[list[dict], list[dict]]:
    """(köpbara kandidater, lägen som väntar på att marknaden öppnar). Båda i prioritetsordning (mest volatila först)."""
    t = strategies.table()
    if not t:
        return [], []
    prof = risk.profile()
    cap_, rpct_ = risk.sizing_inputs()
    cands, waiting = [], []
    for aid, pk in t["per_asset"].items():
        if not pk.get("validated"):
            continue
        sf = strategies.signal_for(aid)
        if not (sf and sf.get("fires")):
            continue
        if skip_owned and db.one("SELECT 1 x FROM positions WHERE mode='real' AND asset_id=? AND state IN ('open','PENDING')", (aid,)):
            continue
        c = make_cand(md, aid, pk, sf, prof, cap_, rpct_)
        tr = c["venue"]
        (cands if tr["ok"] else waiting).append(c)
    cands.sort(key=_order)
    waiting.sort(key=_order)
    return cands, waiting


def _card(c: dict, verdict: str, blocks: list[str], rank: int | None) -> dict:
    pk, sf, z, row, L = c["pk"], c["sf"], c["z"], c["row"], c["lev"]
    cls = playbook.asset_class(c["grp"])
    gain, loss = z["stake"] * row["gain_t1_pct"] / 100, z["stake"] * row["loss_at_stop_pct"] / 100
    tm = forward.time_to_target(cls, sf["name"], compute=False)
    edge = forward.edge_for(cls, sf.get("strategy"), sf["name"], c["asset_id"])
    try:
        from . import memory
        hist = memory.similar_note(c["asset_id"]).strip()
    except Exception:  # noqa: BLE001
        hist = ""
    risk_per_gain = gain / loss if loss else None
    return {
        "rank": rank, "asset_id": c["asset_id"], "name": pk["name"], "verdict": verdict, "blocks": blocks,
        "product": f"BULL {pk['name'].upper()} X{L}" if L > 1 else f"{pk['name']} (utan hävstång)", "lev": L, "stake": z["stake"],
        "entry": sf["entry"], "stop": sf["stop"], "target": sf["target"], "hold_days": sf["hold"],
        "gain_kr": gain, "loss_kr": loss, "reward_risk": risk_per_gain, "risk_pct_capital": z.get("risk_pct"),
        "days_to_target": ({"median": tm["median"], "hit_share": tm["hit_share"]} if tm else None),
        "strategy": sf["name"], "venue_open": c["venue"]["ok"], "venue_reasons": c["venue"].get("reasons", []),
        "edge": ({"excess": edge["excess"], "ci": edge["ci"], "confirmed": edge["confirmed"]} if edge else None),
        "history": hist, "report": radar.report_risk(c["asset_id"], sf["hold"]),
        "honesty": ("Fördel mot slumpköp: ej bekräftad – ta det som en möjlighet, inte en säker signal." if not edge or not edge["confirmed"]
                    else "Fördel mot slumpköp syns i historiken men är osäker och kan försvinna."),
    }


def build(md) -> dict:
    """Skärmens data. Ingen kandidat => tydligt 'avvakta' (att inte handla är ett beslut)."""
    prof = risk.profile()
    out = {"ts": int(time.time()), "deals": [], "waiting": [], "held": [], "blackout": None, "focus_mode": focus_mode(), "outside": []}
    if events_cal.blackout(prof):
        out["blackout"] = "Stor händelse (t.ex. räntebesked) är nära enligt dina regler – inga nya köp föreslås."
        out["verdict"] = "AVVAKTA"
        return out
    cands, waiting = candidates(md)
    out["outside"] = [c["pk"]["name"] for c in cands + waiting if not in_focus(c["asset_id"])]              # dolda lägen utanför fokus: nämns, räknas inte
    cands, waiting = ([c for c in x if in_focus(c["asset_id"])] for x in (cands, waiting))
    picked = risk.pick_buys(cands)
    rank = 0
    for c in picked:
        if c["allowed"]:
            rank += 1
            if rank <= TOP_N:
                out["deals"].append(_card(c, "KÖP", [], rank))
        else:
            out["held"].append(_card(c, "VÄNTA", c["blocks"], None))
    out["waiting"] = [_card(c, "VÄNTA PÅ ÖPPNING", c["venue"].get("reasons", []), None) for c in waiting[:5]]
    out["more"] = max(0, rank - TOP_N)
    out["verdict"] = "KÖP" if out["deals"] else ("VÄNTA" if (out["held"] or out["waiting"]) else "AVVAKTA")
    st = hours.status()
    out["venue"] = {"open": st["open"], "reason": st["reason"], "next_open": st["next_open"]}
    return out


def us_holiday(d) -> str | None:
    """NYSE/Nasdaq-helgdagar (stängd). Räcker för att hitta månadens sista handelsdag."""
    import datetime as dt
    y = d.year

    def nth(month, wd, n):                      # n:te veckodagen wd i månaden (n=-1 sista)
        if n > 0:
            first = dt.date(y, month, 1)
            return first + dt.timedelta(days=(wd - first.weekday()) % 7 + 7 * (n - 1))
        last = (dt.date(y + (month == 12), month % 12 + 1, 1) - dt.timedelta(days=1))
        return last - dt.timedelta(days=(last.weekday() - wd) % 7)

    def obs(x):                                 # lör => fredagen före, sön => måndagen efter
        return x - dt.timedelta(days=1) if x.weekday() == 5 else x + dt.timedelta(days=1) if x.weekday() == 6 else x
    easter = hours._easter(y)
    days = {obs(dt.date(y, 1, 1)): "Nyårsdagen", nth(1, 0, 3): "Martin Luther King-dagen", nth(2, 0, 3): "Presidents' Day",
            easter - dt.timedelta(days=2): "Långfredagen", nth(5, 0, -1): "Memorial Day", obs(dt.date(y, 6, 19)): "Juneteenth",
            obs(dt.date(y, 7, 4)): "Independence Day", nth(9, 0, 1): "Labor Day", nth(11, 3, 4): "Thanksgiving", obs(dt.date(y, 12, 25)): "Juldagen"}
    return days.get(d)


def us_last_trading_day(y: int, m: int):
    """Månadens sista handelsdag på de amerikanska börserna (det är DEN stapeln månadsskiftesstrategin köper på)."""
    import datetime as dt
    d = dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)
    while d.weekday() >= 5 or us_holiday(d):
        d -= dt.timedelta(days=1)
    return d


def _next_month_turn(today=None):
    """Nästa 'sista handelsdag i månaden' enligt USA:s börskalender (strategin är byggd på de amerikanska dagsstaplarna)."""
    import datetime as dt
    d = today or dt.date.today()
    for add in (0, 1):
        y, m = (d.year, d.month + add) if d.month + add <= 12 else (d.year + 1, 1)
        last = us_last_trading_day(y, m)
        if last >= d:
            return last
    return None


def _turn_note(d) -> str | None:
    """Varning om certifikaten (Avanza) är stängda just den dagen, t.ex. svensk helgdag fast USA handlar."""
    if not d:
        return None
    why = hours._is_trading_day(d)
    return (f"Obs: certifikaten går inte att handla den dagen (Sverige: {why.lower()}). Då kan du inte köpa före stängning – månadsskiftet hoppas över." if why else None)


def focus(md, aid: str = "nasdaq-100") -> dict:
    """Nasdaq i fokus: läge nu, när nästa kända signal kommer och vad strategin historiskt gett (in-sample)."""
    row = db.one("SELECT name,grp FROM assets WHERE id=?", (aid,))
    if not row:
        return {"asset_id": aid, "available": False}
    sf = strategies.signal_for(aid)
    try:
        q = md.quote(aid, cache_only=True) if md else {}
    except Exception:  # noqa: BLE001
        q = {}
    tr = hours.tradable(md, aid, live=False) if md else {"ok": False, "reasons": []}
    out = {"asset_id": aid, "available": True, "name": row["name"], "price": q.get("price"), "change_pct": q.get("change_pct"),
           "tradable": tr["ok"], "reasons": tr.get("reasons", []), "signal": bool(sf and sf.get("fires")), "strategy": (sf or {}).get("name"),
           "next_month_turn": (_next_month_turn().isoformat() if _next_month_turn() else None),
           "next_month_turn_note": _turn_note(_next_month_turn())}
    pk = strategies.for_asset(aid)
    out["validated"] = bool(pk and pk.get("validated"))
    try:
        from . import memory
        lg = memory.focus_log(aid, 8)
        out["log"] = {"counts": lg["counts"], "summary": {k: lg["summary"]["total"].get(k) for k in ("n", "win", "win_ci", "mean_underlying")}}
    except Exception:  # noqa: BLE001
        out["log"] = None
    try:
        rows = db.q("SELECT strategy,ret,bar_ts FROM decisions WHERE asset_id=? AND profile=? AND state!='ÖPPEN'", (aid, "hist:" + strategies.profile_name()))
        by = {}
        for r in rows:
            by.setdefault(r["strategy"], []).append(r)
        out["history"] = [{"strategy": k, "n": len(v), "win": sum(1 for x in v if x["ret"] > 0) / len(v), "mean": sum(x["ret"] for x in v) / len(v),
                           "per_year": len(v) / max(1.0, (max(x["bar_ts"] for x in v) - min(x["bar_ts"] for x in v)) / 31556952)} for k, v in by.items() if len(v) >= 30 and (aid, k) not in strategies.LIVE_OFF]
    except Exception:  # noqa: BLE001
        out["history"] = []
    return out
