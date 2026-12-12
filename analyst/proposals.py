"""Handelsförslag: livscykel, versionering och ändringsspårning.

Grundregel: en plan som en användare följer (bevakning/paper/verklig) ändras ALDRIG tyst.
Nya analyser skapar nya versioner med orsak. För öppna positioner är nya versioner endast
FÖRSLAG som användaren måste godkänna explicit.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

from . import db

ACTIVE = ("MÖJLIG ENTRY", "BEVAKA")
USER_STATES = ("NY", "BEVAKAS", "AVVISAD", "PAPER", "VERKLIG")


def snapshot(a: dict) -> dict:
    fc = a.get("forecast") or {}
    return {"status": a["status"], "score": a["score"], "price": a["close"], "atr": a["atr"], "plan": a["plan"],
            "reasons": a["reasons"], "against": a["against"], "strategy": a.get("strategy"), "bar_ts": a["bar_ts"],
            "supports": a["supports"], "resistances": a["resistances"], "basis": a.get("analysis_basis"),
            "model_prob": fc.get("probabilities"), "backtest": a.get("backtest")}


def diff(old: dict, new: dict) -> list[str]:
    """Läsbara ändringar mellan två plan-snapshots (endast materiella)."""
    atr = new["atr"]
    out = []
    if old["status"] != new["status"]:
        out.append(f"Status {old['status']} → {new['status']}")
    po, pn = old["plan"], new["plan"]

    def chk(label, a, b):
        if abs(a - b) > 0.25 * atr:
            out.append(f"{label} {a:,.2f} → {b:,.2f} ({b - a:+,.2f})".replace(",", " "))

    chk("Entry", po["entries"][0]["price"], pn["entries"][0]["price"])
    chk("Stop-loss", po["stop"], pn["stop"])
    chk("Target 1", po["t1"], pn["t1"])
    chk("Target 2", po["t2"], pn["t2"])
    return out


def _new_id(asset_id: str) -> str:
    d = datetime.now(timezone.utc).strftime("%Y%m%d")
    n = db.one("SELECT COUNT(*) n FROM proposals WHERE id LIKE ?", (f"{asset_id}-{d}-%",))["n"]
    return f"{asset_id}-{d}-{n + 1}"


def versions(pid: str) -> list[dict]:
    rows = db.q("SELECT version,ts,status,plan_json,reason FROM plan_versions WHERE proposal_id=? ORDER BY version", (pid,))
    for r in rows:
        r["snap"] = json.loads(r.pop("plan_json"))
    return rows


def latest_snap(pid: str) -> dict | None:
    r = db.one("SELECT plan_json FROM plan_versions WHERE proposal_id=? ORDER BY version DESC LIMIT 1", (pid,))
    return json.loads(r["plan_json"]) if r else None


def _add_version(pid: str, snap: dict, reason: str) -> int:
    v = db.one("SELECT COALESCE(MAX(version),0)+1 v FROM plan_versions WHERE proposal_id=?", (pid,))["v"]
    db.x("INSERT INTO plan_versions(proposal_id,version,ts,status,plan_json,reason) VALUES(?,?,?,?,?,?)",
         (pid, v, db.now(), snap["status"], db.dumps(snap), reason))
    db.x("UPDATE proposals SET current_version=?, status=?, score=? WHERE id=?", (v, snap["status"], snap["score"], pid))
    return v


def _venue_note(asset_id: str) -> str:
    from . import hours
    a = db.one("SELECT grp,yahoo FROM assets WHERE id=?", (asset_id,)) or {}
    r = hours.venue_reason(hours.window_for(a.get("grp"), a.get("yahoo")))
    return "" if not r else " OBS: BULL/BEAR går inte att handla just nu – " + r[0].lower() + r[1:]


def _similar_note(asset_id: str) -> str:
    try:
        from . import memory
        return memory.similar_note(asset_id)
    except Exception:  # noqa: BLE001
        return ""


def buy_message(asset_id: str, a: dict) -> str:
    """Kort, konkret instruktion: produkt, stop och mål i produktens termer. Insatsen i kr står i köpnotisen (se monitor.check_strategy_signals)."""
    name = (db.one("SELECT name FROM assets WHERE id=?", (asset_id,)) or {"name": asset_id})["name"]
    lp = a.get("leverage_plan")
    p = a["plan"]
    e = p["entries"][0]["price"]
    sv = lambda x: f"{x:,.2f}".replace(",", " ").replace(".", ",")            # svenskt talformat: 1 234,56
    base = f" KÖPLÄGE: {name}. Köp runt {sv(e)}, stop {sv(p['stop'])}, mål {sv(p['t1'])}." + _similar_note(asset_id)
    if lp:
        r = next((x for x in lp["rows"] if x["lev"] == lp["recommended"]), None)
        if r and lp["recommended"] > 1:
            return base + f" Hävstång enligt dina regler x{r['lev']}: stop ≈ −{r['loss_at_stop_pct']:.0f} % och mål ≈ +{r['gain_t1_pct']:.0f} % i produkten." + _venue_note(asset_id)
        return base + " Ingen hävstång passar dina regler – använd x1 eller avstå." + _venue_note(asset_id)
    return base + _venue_note(asset_id)


def _legacy_buy() -> bool:
    """Köpnotis från motorns egen status endast om strategitabellen saknas – annars är tillgångens strategi enda källan till KÖPLÄGE."""
    from . import strategies
    return strategies.table() is None


def sync(asset_id: str, a: dict) -> dict | None:
    """Anropas efter varje ny analys. Hela synken är en transaktion: förslag + första version skapas atomärt och två samtidiga synkar kan inte krocka
    (annars IntegrityError/dubbla förslag, och en avbruten körning kunde lämna ett förslag utan version)."""
    if not a.get("ok"):
        return None
    with db.tx():
        return _sync(asset_id, a)


def cleanup_orphans() -> int:
    """Städa förslag utan någon planversion (rest av avbruten körning) så att de inte kraschar bevakningen."""
    n = len(db.q("SELECT id FROM proposals WHERE id NOT IN (SELECT proposal_id FROM plan_versions)"))
    if n:
        db.x("DELETE FROM proposals WHERE id NOT IN (SELECT proposal_id FROM plan_versions) AND id NOT IN (SELECT proposal_id FROM positions WHERE proposal_id IS NOT NULL)")
    return n


def _sync(asset_id: str, a: dict) -> dict | None:
    snap = snapshot(a)
    active = a["status"] in ACTIVE
    cur = db.one("SELECT * FROM proposals WHERE asset_id=? AND engine_state='AKTIV' ORDER BY created_at DESC LIMIT 1", (asset_id,))
    if cur is None:
        if not active:
            return None
        if a.get("new_blocked"):
            db.event("proposal_blocked", "Nytt förslag undertryckt: " + a["new_blocked"][0], "info", asset_id, dedupe=f"blk:{asset_id}:{int(time.time() // 3600)}")
            return None
        rej = db.one("SELECT closed_at FROM proposals WHERE asset_id=? AND user_state='AVVISAD' ORDER BY closed_at DESC LIMIT 1", (asset_id,))
        if rej and rej["closed_at"] and time.time() - rej["closed_at"] < 5 * 86400:
            return None  # avvisat nyligen – föreslå inte samma sak igen direkt
        pid = _new_id(asset_id)
        db.x("INSERT INTO proposals(id,asset_id,created_at,strategy,status,score) VALUES(?,?,?,?,?,?)",
             (pid, asset_id, db.now(), a.get("strategy"), a["status"], a["score"]))
        _add_version(pid, snap, "Första analys")
        db.event("proposal_new", f"Nytt förslag {a['status']} ({a['score']:.0f}/100)", "info", asset_id, pid, dedupe=f"new:{pid}")
        if a["status"] == "MÖJLIG ENTRY" and _legacy_buy():
            db.event("buy_signal", buy_message(asset_id, a), "high", asset_id, pid, dedupe=f"buy:{pid}:1")
        return db.one("SELECT * FROM proposals WHERE id=?", (pid,))
    pid = cur["id"]
    old = latest_snap(pid)
    if old is None:                                              # förslag utan version: skapa första versionen i stället för att krascha
        _add_version(pid, snap, "Återskapad första analys")
        return db.one("SELECT * FROM proposals WHERE id=?", (pid,))
    open_pos = db.q("SELECT id FROM positions WHERE proposal_id=? AND state IN ('open','PENDING')", (pid,))
    if not active:
        reason = f"Analysens förutsättningar håller inte längre (status {a['status']}). " + "; ".join(a["against"][:2])
        v = _add_version(pid, snap, reason)
        if cur["user_state"] in ("NY", "BEVAKAS"):
            db.x("UPDATE proposals SET engine_state='UPPHÄVD', closed_at=?, closed_reason=? WHERE id=?", (db.now(), reason, pid))
        else:
            db.x("UPDATE proposals SET engine_state='UPPHÄVD', closed_reason=? WHERE id=?", (reason, pid))
        for p in open_pos:
            db.x("UPDATE positions SET pending_version=? WHERE id=?", (v, p["id"]))
            db.event("analysis_invalid", f"Position #{p['id']}: {reason}", "high", asset_id, pid, p["id"], dedupe=f"inv:{pid}:{p['id']}:{v}")
        return db.one("SELECT * FROM proposals WHERE id=?", (pid,))
    ch = diff(old, snap)
    if ch:
        reason = "; ".join(ch) + f" – ny analys ({a.get('analysis_basis')})"
        v = _add_version(pid, snap, reason)
        for p in open_pos:
            db.x("UPDATE positions SET pending_version=? WHERE id=?", (v, p["id"]))
            db.event("plan_suggestion", f"AI föreslår ändrad plan för position #{p['id']}: {'; '.join(ch)}. Ingenting ändrat förrän du godkänner.",
                     "high", asset_id, pid, p["id"], dedupe=f"sug:{pid}:{p['id']}:{v}")
        db.event("plan_changed", f"Plan uppdaterad v{v}: {'; '.join(ch)}", "info", asset_id, pid, dedupe=f"chg:{pid}:{v}")
        if old["status"] != "MÖJLIG ENTRY" and snap["status"] == "MÖJLIG ENTRY" and _legacy_buy():
            db.event("buy_signal", buy_message(asset_id, a), "high", asset_id, pid, dedupe=f"buy:{pid}:{v}")
    else:
        db.x("UPDATE proposals SET score=?, status=? WHERE id=?", (a["score"], a["status"], pid))
    if cur["user_state"] in ("NY", "BEVAKAS") and time.time() - cur["created_at"] > 12 * 86400:
        db.x("UPDATE proposals SET engine_state='UTGÅNGEN', closed_at=?, closed_reason='Ingen åtgärd inom 12 dagar' WHERE id=?", (db.now(), pid))
    return db.one("SELECT * FROM proposals WHERE id=?", (pid,))


def act(pid: str, action: str) -> dict:
    p = db.one("SELECT * FROM proposals WHERE id=?", (pid,))
    if not p:
        raise KeyError(pid)
    if action == "watch":
        db.x("UPDATE proposals SET user_state='BEVAKAS' WHERE id=? AND user_state='NY'", (pid,))
        db.event("proposal_watch", "Bevakning aktiverad", "info", p["asset_id"], pid)
    elif action == "reject":
        db.x("UPDATE proposals SET user_state='AVVISAD', engine_state='AVSLUTAD', closed_at=?, closed_reason='Avvisad av användaren' WHERE id=?",
             (db.now(), pid))
        db.event("proposal_reject", "Förslag avvisat", "info", p["asset_id"], pid)
    else:
        raise ValueError("okänd åtgärd")
    return db.one("SELECT * FROM proposals WHERE id=?", (pid,))


def full(pid: str) -> dict | None:
    p = db.one("SELECT * FROM proposals WHERE id=?", (pid,))
    if not p:
        return None
    vs = versions(pid)
    p["versions"] = [{"version": v["version"], "ts": v["ts"], "status": v["status"], "reason": v["reason"]} for v in vs]
    p["snap"] = vs[-1]["snap"] if vs else None
    p["positions"] = db.q("SELECT id,mode,state FROM positions WHERE proposal_id=?", (pid,))
    return p


def listing(states: tuple[str, ...] | None = None) -> list[dict]:
    rows = db.q("SELECT id FROM proposals ORDER BY created_at DESC LIMIT 200")
    out = [full(r["id"]) for r in rows]
    return [p for p in out if not states or p["user_state"] in states or p["engine_state"] in states]
