"""Handelsjournal: varför, känsla, följde du planen – och vad det gav."""
from __future__ import annotations

from . import db, risk

EMOTIONS = ["lugn", "säker", "FOMO", "rädd", "otålig", "hämndlysten", "uttråkad", "trött"]


def add(d: dict) -> dict:
    if d.get("kind") not in ("entry", "exit", "note"):
        raise ValueError("kind måste vara entry, exit eller note")
    if not (d.get("reason") or d.get("text")):
        raise ValueError("skriv minst en anledning eller notering")
    pf = d.get("plan_followed")
    i = db.x("INSERT INTO journal(ts,position_id,proposal_id,asset_id,kind,reason,emotion,plan_followed,text,lesson) VALUES(?,?,?,?,?,?,?,?,?,?)",
             (db.now(), d.get("position_id"), d.get("proposal_id"), d.get("asset_id"), d["kind"], d.get("reason"), d.get("emotion"),
              None if pf is None else int(bool(pf)), d.get("text"), d.get("lesson")))
    if d.get("emotion") in ("FOMO", "hämndlysten"):
        db.event("journal_flag", f"Journal: du angav känslan {d['emotion']} – pausa och läs din plan innan nästa affär.", "medium", d.get("asset_id"),
                 d.get("proposal_id"), d.get("position_id"), dedupe=f"jr:{i}")
    return db.one("SELECT * FROM journal WHERE id=?", (i,))


def listing(limit: int = 100) -> list[dict]:
    return db.q("SELECT * FROM journal ORDER BY id DESC LIMIT ?", (limit,))


def summary() -> dict:
    ev = risk.realized_events("real") + risk.realized_events("paper")
    pnl_by = {}
    for e in ev:
        pnl_by[e["position_id"]] = pnl_by.get(e["position_id"], 0) + e["pnl"]
    rows = db.q("SELECT * FROM journal WHERE position_id IS NOT NULL")
    by_followed, by_emotion = {}, {}
    for r in rows:
        if r["position_id"] not in pnl_by:
            continue
        if r["plan_followed"] is not None:
            by_followed.setdefault("följde planen" if r["plan_followed"] else "följde inte planen", set()).add(r["position_id"])
        if r["emotion"]:
            by_emotion.setdefault(r["emotion"], set()).add(r["position_id"])

    def agg(g):
        return {k: {"n": len(v), "avg_pnl": sum(pnl_by[p] for p in v) / len(v)} for k, v in g.items()}
    return {"n_entries": len(rows), "by_plan_followed": agg(by_followed), "by_emotion": agg(by_emotion),
            "note": "Positioner utan avslutade försäljningar ingår inte. Litet urval – tolka försiktigt."}
