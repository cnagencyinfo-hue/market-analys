"""Vilken BULL är bäst? Rankar de produkter DU har lagt in (namn, hävstång, köp-/säljkurs) för en tillgång mot dagens plan.

Appen hämtar aldrig produktdata från Avanza – du skriver in det du ser (eller kursen när du ska handla). Därför är rankningen bara så bra som siffrorna du matar in:
spreaden ändras under dagen och är mycket bredare när marknaden är stängd.

Räknar i produktens termer vid just den här planen (ingång/stop/mål från strategin):
  vinst vid mål  = hävstång × måldrift − spread        förlust vid stop = hävstång × stopdrift + spread (max 100 %)
  vinst:risk efter spread = vinst / förlust            spreadandel = spread / vinst vid mål (hur mycket av en lyckad affär som äts upp)
En produkt som bryter mot dina riskregler (maxhävstång, förlust vid stop, normal dagsrörelse) eller där spreaden äter mer än en tredjedel av målvinsten rankas inte högst.
Ingen ranking är en prognos – den väljer bara den billigaste vägen att ta samma plan."""
from __future__ import annotations

import time

from . import db, playbook, risk, strategies


def _spread(p: dict) -> float | None:
    if p.get("bid") and p.get("ask") and p["ask"] > 0 and p["ask"] >= p["bid"]:
        return (p["ask"] - p["bid"]) / p["ask"] * 100
    return p.get("spread_pct")


def add(asset_id: str, name: str, leverage: float, bid: float | None = None, ask: float | None = None, spread_pct: float | None = None, isin: str | None = None, note: str | None = None) -> int:
    name = (name or "").strip()
    if not name or len(name) > 80:
        raise ValueError("ange produktens namn (högst 80 tecken)")
    if not db.one("SELECT 1 x FROM assets WHERE id=?", (asset_id,)):
        raise ValueError("okänd tillgång")
    if not (1 < float(leverage) <= 50):
        raise ValueError("hävstång måste vara mellan 1 och 50")
    for v in (bid, ask):
        if v is not None and not (v > 0):
            raise ValueError("kurserna måste vara positiva")
    if bid and ask and bid > ask:
        raise ValueError("säljkursen (bid) kan inte vara högre än köpkursen (ask)")
    if not (bid and ask) and spread_pct is None:
        raise ValueError("ange köp- och säljkurs, eller spread i %")
    if spread_pct is not None and not (0 <= spread_pct < 100):
        raise ValueError("spread i % måste vara 0–100")
    with db.tx() as c:
        c.execute("INSERT INTO bull_products(ts,asset_id,name,isin,leverage,bid,ask,spread_pct,note) VALUES(?,?,?,?,?,?,?,?,?) "
                  "ON CONFLICT(asset_id,name) DO UPDATE SET ts=excluded.ts, isin=excluded.isin, leverage=excluded.leverage, bid=excluded.bid, ask=excluded.ask, spread_pct=excluded.spread_pct, note=excluded.note",
                  (int(time.time()), asset_id, name, (isin or None), float(leverage), bid, ask, spread_pct, note))
    return db.one("SELECT id FROM bull_products WHERE asset_id=? AND name=?", (asset_id, name))["id"]


def remove(pid: int) -> None:
    db.x("DELETE FROM bull_products WHERE id=?", (pid,))


def rank(asset_id: str) -> dict:
    sf = strategies.signal_for(asset_id)
    plan = {"source": "strategi" if sf and sf.get("fires") else None}
    prods = db.q("SELECT * FROM bull_products WHERE asset_id=? ORDER BY leverage", (asset_id,))
    if not (sf and sf.get("fires")):
        return {"asset_id": asset_id, "plan": None, "products": [{**p, "spread_pct": _spread(p), "age_h": (time.time() - p["ts"]) / 3600} for p in prods],
                "note": "Inget aktivt köpläge i tillgången just nu – rankningen visas när det finns en plan."}
    prof = risk.profile()
    e, st, t = sf["entry"], sf["stop"], sf["target"]
    stop_d, t_g, atr_p = (e - st) / e, (t - e) / e, sf["atr"] / e
    out = []
    for p in prods:
        sp = _spread(p)
        if sp is None:
            continue
        L, s = float(p["leverage"]), sp / 100
        gain, loss = (L * t_g - s) * 100, min(1.0, L * stop_d + s) * 100
        reasons = []
        if L > prof["max_leverage"]:
            reasons.append(f"över din maxgräns x{prof['max_leverage']}")
        if loss > prof["max_loss_pct_of_stake"]:
            reasons.append(f"förlust vid stop {loss:.0f} % > {prof['max_loss_pct_of_stake']:.0f} % av insatsen")
        if L * atr_p * 100 > prof["max_daily_atr_swing_pct"]:
            reasons.append(f"normal dagsrörelse ±{L * atr_p * 100:.0f} % i produkten")
        if L * stop_d >= 1.0:
            reasons.append("stop ligger bortom totalförlust")
        share = (sp / (L * t_g * 100)) if t_g > 0 else 1.0
        if gain <= 0:
            reasons.append("spreaden äter hela målvinsten")
        elif share > 1 / 3:
            reasons.append(f"spreaden äter {share * 100:.0f} % av målvinsten")
        rr = gain / loss if loss > 0 and gain > 0 else 0.0
        out.append({"id": p["id"], "name": p["name"], "leverage": L, "spread_pct": sp, "gain_pct": gain, "loss_pct": loss, "reward_risk": rr, "spread_share": share,
                    "ok": not reasons, "reasons": reasons, "age_h": (time.time() - p["ts"]) / 3600, "isin": p["isin"]})
    grp = (db.one("SELECT grp FROM assets WHERE id=?", (asset_id,)) or {"grp": ""})["grp"]
    rec = risk.sizing(asset_id, playbook.asset_class(grp), risk.product_table(asset_id, strategies.plan_of(sf), sf["atr"], sf["hold"], prof), 5000, *risk.sizing_inputs())["lev"] if out else None
    for o in out:
        o["dist_rec"] = abs(o["leverage"] - rec) if rec else 0
    out.sort(key=lambda o: (not o["ok"], -o["reward_risk"], o["dist_rec"]))
    for i, o in enumerate(out):
        o["rank"] = i + 1
        o["best"] = i == 0 and o["ok"]
    return {"asset_id": asset_id, "plan": {"entry": e, "stop": st, "target": t, "hold": sf["hold"], "recommended_lev": rec}, "products": out,
            "note": "Rankningen bygger på kurserna du matat in (spreaden ändras under dagen). Kontrollera köp-/säljkurs hos mäklaren precis innan du handlar."}
