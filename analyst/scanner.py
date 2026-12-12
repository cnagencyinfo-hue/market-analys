"""Hetlista: var det händer mest och läget ser intressant ut JUST NU, så att resten kan tonas ner.

Viktigt: detta är en PRIORITERING AV UPPMÄRKSAMHET, inte en förutsägelse. Studier på 151 storbolag (se RESEARCH.md) hittade ingen egenskap
som förutsäger vilka bolag som rör sig bäst. Därför säger vi aldrig "kommer stiga" – bara "här händer något värt att titta på".

Poäng 0–100 (alla delar syns i 'reasons'):
  läge        0–40   MÖJLIG ENTRY 40, BEVAKA 28, AVVAKTA i upptrend 8
  styrka      0–15   systemets egen styrkepoäng * 0,15
  aktivitet   0–25   dagens rörelse relativt normal dagsrörelse (ATR) + ovanligt hög volym
  trend       0–10   bland de starkaste senaste 3 månaderna i sin marknadsgrupp (kontext – studierna visar ingen förutsägande effekt)
  nivåer      0–20   nära stöd (möjlig vändning) eller nära motstånd (möjligt utbrott)
  avdrag             föråldrad/saknad data −30, nedtrend utan köpläge −10
"""
from __future__ import annotations

import json
import time

from . import db, events_cal, risk

HOT_N, HOT_MIN = 8, 35.0
WATCH_N, WATCH_MIN = 20, 22.0
_CACHE = {"t": 0.0, "v": None}
_RR = {"i": 0}


def _vol_ratio(bars: list[dict]) -> float | None:
    vs = [b["v"] for b in bars if b["v"]]
    if len(vs) < 12 or not bars[-1]["v"]:
        return None
    base = sum(vs[-21:-1]) / max(1, len(vs[-21:-1]))
    return bars[-1]["v"] / base if base > 0 else None


def heat_for(a: dict | None, bars: list[dict], q: dict | None, rs_pct: float | None = None) -> dict:
    """Beräknar poäng och skäl för ett bolag. Ren funktion (testbar)."""
    if not a or not a.get("ok"):
        return {"heat": None, "reasons": ["Analysen beräknas – kommer inom en stund"], "parts": {}}
    reasons, parts = [], {}
    st = a["status"]
    setup = {"MÖJLIG ENTRY": 40.0, "BEVAKA": 28.0}.get(st, 8.0 if (st == "AVVAKTA" and a.get("uptrend")) else 0.0)
    parts["läge"] = setup
    if st == "MÖJLIG ENTRY":
        reasons.append(f" Möjligt köpläge (styrka {a['score']:.0f}/100)")
    elif st == "BEVAKA":
        reasons.append(f" Intressant – närmar sig ett köpläge (styrka {a['score']:.0f}/100)")
    parts["styrka"] = a["score"] * 0.15
    close, atr = a["close"], a["atr"]
    chg = None
    if q and q.get("change_pct") is not None:
        chg = q["change_pct"] / 100
    elif len(bars) >= 2 and bars[-2]["c"]:
        chg = bars[-1]["c"] / bars[-2]["c"] - 1
    act = 0.0
    if chg is not None and close and atr:
        move_atr = abs(chg) / (atr / close)
        act += min(move_atr, 2.5) / 2.5 * 15 * (1.0 if chg > 0 else 0.6)
        if move_atr >= 1.0:
            reasons.append(f"{'Stor uppgång' if chg > 0 else 'Stort fall'} idag: {chg * 100:+.1f} % ({move_atr:.1f}× en normal dagsrörelse)".replace(".", ","))
    vr = _vol_ratio(bars)
    if vr is not None:
        act += max(0.0, min(vr - 1.0, 1.0)) * 10
        if vr >= 1.5:
            reasons.append(f"Ovanligt hög volym ({vr:.1f}× normalt)".replace(".", ","))
    parts["aktivitet"] = min(act, 25.0)
    prox = 0.0
    if atr:
        sup = [p for p, _ in (a.get("supports") or [])]
        res = [p for p, _ in (a.get("resistances") or [])]
        if sup and 0 <= (close - sup[0]) / atr <= 1.0:
            prox = 20.0
            reasons.append(f"Nära ett stöd ({sup[0]:,.2f}) – möjlig vändning".replace(",", " ").replace(".", ","))
        elif res and 0 <= (res[0] - close) / atr <= 0.6:
            prox = 15.0
            reasons.append(f"Strax under ett motstånd ({res[0]:,.2f}) – möjligt utbrott".replace(",", " ").replace(".", ","))
    parts["nivåer"] = prox
    tr = 0.0
    if rs_pct is not None:
        tr = 10.0 if rs_pct >= 0.9 else 6.0 if rs_pct >= 0.75 else 3.0 if rs_pct >= 0.6 else 0.0
        if rs_pct >= 0.75:
            reasons.append(f"Bland de starkaste senaste 3 månaderna (topp {max(1, round((1 - rs_pct) * 100))} %)")
    parts["trend"] = tr
    pen = 0.0
    fr = a.get("freshness") or {}
    if fr.get("state") in ("NO_DATA", "CACHAD"):
        pen -= 30
        reasons.append(" Data saknas/är cachad – osäker")
    if a.get("downtrend") and st not in ("MÖJLIG ENTRY", "BEVAKA"):
        pen -= 10
    parts["avdrag"] = pen
    if a.get("uptrend") and len(reasons) < 3:
        reasons.append("Långsiktig trend uppåt")
    heat = max(0.0, min(100.0, sum(parts.values())))
    if not reasons:
        reasons.append("Lugnt just nu – inget särskilt som händer")
    return {"heat": round(heat, 1), "reasons": reasons[:4], "parts": parts}


def tiering(items: list[dict]) -> list[dict]:
    """Sorterar efter hetta och sätter nivå: hot (högst 8, ≥35), watch (högst 20, ≥22), rest (nedtonade), pending (analys saknas)."""
    ranked = sorted([i for i in items if i["heat"] is not None], key=lambda i: -i["heat"])
    pend = [i for i in items if i["heat"] is None]
    nh = nw = 0
    for i in ranked:
        if nh < HOT_N and i["heat"] >= HOT_MIN:
            i["tier"] = "hot"; nh += 1
        elif nw < WATCH_N and i["heat"] >= WATCH_MIN:
            i["tier"] = "watch"; nw += 1
        else:
            i["tier"] = "rest"
    for i in pend:
        i["tier"] = "pending"
    return ranked + pend


def asset_class(grp: str) -> str:
    """råvaror / index / aktier – används för flikar i listan och för spelboken."""
    return "råvaror" if grp == "Råvaror" else "index" if grp == "Index" else "aktier"


def _signal(a: dict | None, blackout, aid: str | None = None) -> dict:
    """Tydlig åtgärd i en mening: buy (köpläge nu), watch (bevaka), blocked (nyhet), none.
    Köpläge kräver att tillgångens egen strategi (bäst på historiken) ger köpsignal. Utan sådan strategi blir det högst BEVAKA."""
    from . import strategies
    if not a or not a.get("ok"):
        return {"kind": "none", "text": "Analyseras…"}
    sf = strategies.signal_for(aid) if aid else None
    if sf and sf.get("fires"):
        if blackout:
            return {"kind": "blocked", "text": "VÄNTA – stor nyhet nära", "strategy": sf["name"]}
        return {"kind": "buy", "text": "KÖPLÄGE NU", "strategy": sf["name"]}
    if a["status"] in ("MÖJLIG ENTRY", "BEVAKA") and blackout:
        return {"kind": "blocked", "text": "VÄNTA – stor nyhet nära"}
    if a["status"] in ("MÖJLIG ENTRY", "BEVAKA"):
        return {"kind": "watch", "text": "BEVAKA – inte köp än"}
    return {"kind": "none", "text": "Inget att göra"}


def _percentiles(vals: dict) -> dict:
    """Percentil (0–1) för varje tillgångs 3-månadersavkastning inom sin marknadsgrupp."""
    out, groups = {}, {}
    for k, (g, r) in vals.items():
        groups.setdefault(g, []).append((r, k))
    for g, lst in groups.items():
        lst.sort()
        n = len(lst)
        if n < 8:
            continue
        for i, (_, k) in enumerate(lst):
            out[k] = i / (n - 1)
    return out


def _bull(q, grp, yahoo=None):
    """Går en BULL på tillgången att handla nu? ('open' | 'venue' = marknaden öppen men certifikaten stängda | 'closed' | None=okänt)"""
    from . import hours
    if not q:
        return None
    j = hours.judge(q.get("freshness"), q.get("price"), hours.window_for(grp, yahoo))
    if j["ok"]:
        return "open"
    return "venue" if (j["underlying_open"] and not j["venue_open"]) else "closed"


def rank(md, force: bool = False) -> dict:
    if not force and _CACHE["v"] and time.time() - _CACHE["t"] < 20:
        return _CACHE["v"]
    items, loaded = [], []
    try:
        blackout = events_cal.blackout(risk.profile())
    except Exception:  # noqa: BLE001
        blackout = None
    for asset in db.q("SELECT id,name,grp,yahoo FROM assets WHERE active=1"):
        row = db.one("SELECT json FROM analysis_latest WHERE asset_id=?", (asset["id"],))
        a = json.loads(row["json"]) if row else None
        bars = db.q("SELECT ts,c,v FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts DESC LIMIT 70", (asset["id"],))[::-1]
        r63 = (bars[-1]["c"] / bars[-64]["c"] - 1) if len(bars) >= 64 and bars[-64]["c"] else None
        loaded.append((asset, a, bars, r63))
    pct = _percentiles({a["id"]: (a["grp"], r) for a, _, _, r in loaded if r is not None})
    for asset, a, bars, r63 in loaded:
        try:
            q = md.quote(asset["id"], cache_only=True)
        except Exception:  # noqa: BLE001
            q = None
        h = heat_for(a, bars, q, pct.get(asset["id"]))
        prop = db.one("SELECT user_state FROM proposals WHERE asset_id=? AND engine_state='AKTIV' ORDER BY created_at DESC LIMIT 1", (asset["id"],))
        items.append({"id": asset["id"], "name": asset["name"], "group": asset["grp"], "price": q["price"] if q else None,
                      "change_pct": q.get("change_pct") if q else None, "currency": q.get("currency") if q else None,
                      "status": a["status"] if a and a.get("ok") else None, "score": a.get("score") if a and a.get("ok") else None,
                      "heat": h["heat"], "reasons": h["reasons"], "parts": h["parts"], "proposal": prop["user_state"] if prop else None,
                      "uptrend": bool(a and a.get("ok") and a.get("uptrend")), "downtrend": bool(a and a.get("ok") and a.get("downtrend")),
                      "cls": asset_class(asset["grp"]), "spark": [round(b["c"], 4) for b in bars[-40:]],
                      "market_open": None if not q else (q["freshness"]["state"] not in ("STÄNGD", "NO_DATA")),
                      "bull": _bull(q, asset["grp"], asset.get("yahoo")),
                      "signal": _signal(a, blackout, asset["id"]),
                      "freshness": q["freshness"]["label"] if q else None})
    out = {"ts": int(time.time()), "items": tiering(items), "thresholds": {"hot": HOT_MIN, "watch": WATCH_MIN},
           "explain": "Hetast = där det händer mest och läget ser intressant ut just nu (köpläge, stor rörelse/volym, nära viktiga nivåer). "
                      "Det är en prioritering av din uppmärksamhet – inte en förutsägelse. Systemets regler är ännu inte bevisade att slå slumpen."}
    _CACHE.update(t=time.time(), v=out)
    return out


def priority_batch(md, n_hot: int = 10, n_rest: int = 10) -> list[str]:
    """Vilka tillgångar får färsk kurs nu? Positioner först, sedan de hetaste, sedan resten i rotation (skonsamt mot gratiskällor)."""
    held = [r["asset_id"] for r in db.q("SELECT DISTINCT asset_id FROM positions WHERE state IN ('open','PENDING')")]
    try:
        ranked = [i["id"] for i in rank(md)["items"] if i["tier"] in ("hot", "watch")][:n_hot]
    except Exception:  # noqa: BLE001
        ranked = []
    allids = [r["id"] for r in db.q("SELECT id FROM assets WHERE active=1 ORDER BY sort")]
    rest = [i for i in allids if i not in held and i not in ranked]
    k = _RR["i"] % max(1, len(rest))
    rot = (rest + rest)[k:k + n_rest] if rest else []
    _RR["i"] += n_rest
    out = []
    for i in held + ranked + rot:
        if i not in out:
            out.append(i)
    return out
