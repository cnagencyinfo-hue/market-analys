"""Dagens bästa affärer: EN lista som skärmen och köpnotiserna delar, så att de aldrig säger olika saker.

Urval (samma regler som monitor.check_strategy_signals, som anropar candidates() härifrån):
  tillgångens egen validerade strategi ger köpläge  +  inte redan öppen position  +  marknaden/certifikatet öppet och kursen färsk
  +  riskreglerna (max positioner, total risk, korrelation, dagsgräns) klarar det, ackumulerat i prioritetsordning.
Ordning: mest volatila först (se risk.pick_buys / monitor). Ingen ranking påstår att något 'kommer' stiga – siffrorna är plan och historik.
Inga order skickas någonsin; du köper själv hos mäklaren och registrerar köpet."""
from __future__ import annotations

import time

from . import db, events_cal, forward, hours, playbook, risk, strategies

TOP_N = 3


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
        tr = hours.tradable(md, aid)
        grp = (db.one("SELECT grp FROM assets WHERE id=?", (aid,)) or {"grp": ""})["grp"]
        lp = risk.product_table(aid, strategies.plan_of(sf), sf["atr"], sf["hold"], prof)
        z = risk.sizing(aid, playbook.asset_class(grp), lp, 5000, cap_, rpct_)
        row = next(r for r in lp["rows"] if r["lev"] == z["lev"])
        c = {"asset_id": aid, "pk": pk, "sf": sf, "z": z, "row": row, "grp": grp, "stake": z["stake"], "lev": z["lev"],
             "loss_pct": row["loss_at_stop_pct"], "risk_kr": z["risk_kr"], "prio": sf["atr"] / sf["entry"] * 100, "venue": tr}
        (cands if tr["ok"] else waiting).append(c)
    cands.sort(key=lambda c: -c["prio"])
    waiting.sort(key=lambda c: -c["prio"])
    return cands, waiting


def _card(c: dict, verdict: str, blocks: list[str], rank: int | None) -> dict:
    pk, sf, z, row, L = c["pk"], c["sf"], c["z"], c["row"], c["lev"]
    cls = playbook.asset_class(c["grp"])
    gain, loss = z["stake"] * row["gain_t1_pct"] / 100, z["stake"] * row["loss_at_stop_pct"] / 100
    tm = forward.time_to_target(cls, sf["name"], compute=False)
    edge = forward.cached_edge(cls, sf["name"])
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
        "edge": ({"excess": edge["excess"], "ci": edge["ci"], "confirmed": edge["ci"][0] > 0} if edge else None),
        "history": hist,
        "honesty": ("Fördel mot slumpköp: ej bekräftad – ta det som en möjlighet, inte en säker signal." if not edge or edge["ci"][0] <= 0
                    else "Fördel mot slumpköp syns i historiken men är osäker och kan försvinna."),
    }


def build(md) -> dict:
    """Skärmens data. Ingen kandidat => tydligt 'avvakta' (att inte handla är ett beslut)."""
    prof = risk.profile()
    out = {"ts": int(time.time()), "deals": [], "waiting": [], "held": [], "blackout": None}
    if events_cal.blackout(prof):
        out["blackout"] = "Stor händelse (t.ex. räntebesked) är nära enligt dina regler – inga nya köp föreslås."
        out["verdict"] = "AVVAKTA"
        return out
    cands, waiting = candidates(md)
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
