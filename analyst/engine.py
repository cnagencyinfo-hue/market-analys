"""Analysmotor-fasad: marknadsdata -> strategimotor (analysis.py) -> ritningar + prognos -> lagring."""
from __future__ import annotations

import hashlib
import json
import time

from . import db, drawings, events_cal, forecast, risk
from .analysis import MIN_BARS, backtest, evaluate, prepare
from .config import load_config


def _df(rows):
    import pandas as pd
    df = pd.DataFrame(rows)
    df["ts"] = pd.to_datetime(df["ts"], unit="s", utc=True)
    df = df.set_index("ts").rename(columns={"o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"})
    return df[["open", "high", "low", "close", "volume"]]


SCHEMA_V = 3  # höj när lagrad analys ändrar form (ogiltigförklarar cache)


def stored(md, asset_id: str) -> dict | None:
    """Sparad analys utan att räkna om eller hämta något (snabbt, används i request-vägen). None om ingen finns/gammalt format."""
    cached = db.one("SELECT json FROM analysis_latest WHERE asset_id=?", (asset_id,))
    if not cached:
        return None
    out = json.loads(cached["json"])
    if out.get("v") != SCHEMA_V:
        return None
    try:
        out["freshness"] = md.get_bars(asset_id, "1d", cache_only=True)["freshness"]
    except Exception:  # noqa: BLE001
        pass
    out["from_store"] = True
    return out


def needs_refresh(asset_id: str, max_age: float = 3600) -> bool:
    """Billig kontroll för bakgrundsjobbet: finns en giltig sparad analys och är kursdatan färsk (<1 h)? Då behövs ingen ny körning."""
    c = db.one("SELECT json FROM analysis_latest WHERE asset_id=?", (asset_id,))
    fm = db.one("SELECT fetched_at FROM feed_meta WHERE asset_id=? AND tf='1d'", (asset_id,))
    if not c or not fm or time.time() - fm["fetched_at"] > max_age:
        return True
    return json.loads(c["json"]).get("v") != SCHEMA_V


def plan_hash(a: dict) -> str:
    p = a["plan"]
    key = [a["status"], round(p["stop"], 2), round(p["t1"], 2), round(p["t2"], 2)] + [round(e["price"], 2) for e in p["entries"]]
    return hashlib.sha1(json.dumps(key).encode()).hexdigest()[:12]


def analyze_asset(md, asset_id: str, force: bool = False) -> dict:
    cfg = load_config()
    r = cfg["risk"]
    res = md.get_bars(asset_id, "1d", force=force)
    rows = res["bars"]
    fr = res["freshness"]
    base = {"asset_id": asset_id, "freshness": fr}
    if fr["state"] == "NO_DATA":
        return {**base, "ok": False, "error": "Ingen verifierad data – ingen analys görs."}
    age_days = (time.time() - rows[-1]["ts"]) / 86400
    if age_days > r["max_age_days"] + 2 and not fr["source"].startswith("csv"):
        return {**base, "ok": False, "error": f"Senaste dagsbar är {age_days:.0f} dagar gammal – för gammal för analys."}
    if res["partial_last"]:
        rows = rows[:-1]  # analysen bygger bara på STÄNGDA dagsbarer
    if len(rows) < MIN_BARS:
        return {**base, "ok": False, "error": f"För kort historik ({len(rows)} barer, behöver {MIN_BARS})."}
    cached = db.one("SELECT * FROM analysis_latest WHERE asset_id=?", (asset_id,))
    if cached and cached["bar_ts"] == rows[-1]["ts"] and not force and json.loads(cached["json"]).get("v") == SCHEMA_V:
        out = json.loads(cached["json"])
        out["freshness"] = fr
        out["from_store"] = True
        return out
    df = _df(rows)
    d = prepare(df)
    cap_, rpct_ = risk.sizing_inputs()
    a = evaluate(d, len(d) - 1, r["cost_pct"], cap_, rpct_)
    active = a["status"] in ("MÖJLIG ENTRY", "BEVAKA")
    # historisk träffbild räknas bara för aktiva lägen (dyrt: ~2 s/tillgång). Full historik testas i bevismodulen.
    a["backtest"] = backtest(d.iloc[-1300:], r["cost_pct"]) if active else {"n": 0, "skipped": True}
    bt = a["backtest"]
    if a["status"] in ("MÖJLIG ENTRY", "BEVAKA") and bt["n"] >= 8 and bt["avg_R"] < 0:
        a["against"].insert(0, f"Samma regler har historiskt förlorat på denna tillgång (n={bt['n']}, snitt {bt['avg_R']:+.2f}R) – nedgraderad.")
        a["status"] = "AVVAKTA"
    a["strategy"] = _strategy(a)
    draw = drawings.build(d, a, asset_id)
    fc = forecast.build(d, a, asset_id)
    out = {
        "ok": True, "v": SCHEMA_V, "asset_id": asset_id, "bar_ts": rows[-1]["ts"], "computed_at": int(time.time()),
        "analysis_basis": f"Stängda dagsbarer t.o.m. {df.index[-1]:%Y-%m-%d}",
        "freshness": fr, "status": a["status"], "score": a["score"], "close": a["close"], "atr": a["atr"], "rsi": a["rsi"],
        "sma50": a["sma50"], "sma200": a["sma200"], "uptrend": a["uptrend"], "downtrend": a["downtrend"],
        "reasons": a["reasons"], "against": a["against"], "plan": a["plan"], "supports": a["supports"],
        "resistances": a["resistances"], "backtest": bt, "strategy": a["strategy"], "confirmed": a["confirmed"],
        "drawings": draw, "forecast": fc, "plan_hash": plan_hash(a), "ctx": a["ctx"],
    }
    s = db.dumps(out)
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO analysis_latest(asset_id,bar_ts,computed_at,json) VALUES(?,?,?,?)", (asset_id, out["bar_ts"], out["computed_at"], s))
        last = c.execute("SELECT plan_hash FROM analyses WHERE asset_id=? ORDER BY id DESC LIMIT 1", (asset_id,)).fetchone()
        if not last or last["plan_hash"] != out["plan_hash"]:
            c.execute("INSERT INTO analyses(asset_id,ts,bar_ts,status,score,plan_hash,json) VALUES(?,?,?,?,?,?,?)",
                      (asset_id, out["computed_at"], out["bar_ts"], out["status"], out["score"], out["plan_hash"], s))
    return json.loads(s)


def _strategy(a: dict) -> str:
    names = {n: t for n, _, t in a["reasons"]}
    loc = names.get("Läge", "")
    if "Utbrott" in loc:
        return "Utbrott"
    if "stöd" in loc.lower():
        return "Stödåterhämtning"
    if "SMA50" in loc:
        return "Trend-pullback"
    if "divergens" in names.get("Momentum", "").lower():
        return "Trendvändning"
    return "Övrigt"


def enrich(a: dict) -> dict:
    """Dynamiska delar som inte får cachas: händelserisk, hävstångsplan, regelstatus. Påverkar aldrig lagrade planer."""
    if not a.get("ok"):
        return a
    a = dict(a)
    prof = risk.profile()
    ev = events_cal.blackout(prof)
    a["event_risk"] = ev
    a["upcoming_events"] = events_cal.upcoming(24 * 10)[:6]
    new_blocked = []
    if ev:
        when = f"om {ev['hours_to']:.0f} h" if ev["hours_to"] > 0 else f"för {-ev['hours_to']:.0f} h sedan"
        txt = (f"Stora nyheter {when}: {ev['name']}{'' if ev['verified'] else ' (uppskattad tid – verifiera)'}. Systemet föreslår inga nya köp precis före eller efter, "
               "eftersom priserna kan hoppa kraftigt åt båda håll.")
        a["against"] = [txt] + list(a["against"])
        new_blocked.append(txt)
        if a["status"] == "MÖJLIG ENTRY":
            a["status"] = "BEVAKA"
            a["status_note"] = "Nedgraderad från MÖJLIG ENTRY pga händelsen."
    real = risk.limits_status("real")
    new_blocked += real["halts"]
    a["new_blocked"] = new_blocked
    if a["status"] in ("MÖJLIG ENTRY", "BEVAKA"):
        gp = (a.get("ctx") or {}).get("next_gap", {}).get("weekend_p5_pct") if (a.get("ctx") or {}).get("next_is_weekend") else None
        a["leverage_plan"] = risk.product_table(a["asset_id"], a["plan"], a["atr"], a["plan"]["horizon_bars"], prof, gap_p5_pct=gp)
    return a
