"""Beständigt minne: varje köprekommendation sparas med marknadsläget vid beslutet, följs upp automatiskt och blir en lärdom.

Allt ligger i samma SQLite-databas som resten (persistent disk på Render) och överlever omstarter och uppdateringar.
Ingen inlärning som ändrar strategierna av sig själv: minnet MÄTER utfallet (träff, snitt, osäkerhetsintervall per strategi/profil/hävstång/marknadsläge)
så att du och jag kan se vad som fungerar. Att byta regler görs först efter test mot slumpkontroll (se RESEARCH.md).
"""
from __future__ import annotations

import json
import math
import time

import numpy as np

from . import db

LEVS = (1, 3, 5, 10, 20)
SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, asset_id TEXT NOT NULL, name TEXT, strategy TEXT, profile TEXT, bar_ts INTEGER,
  entry REAL, stop REAL, target REAL, hold INTEGER, lev INTEGER, stake REAL, context TEXT,
  state TEXT DEFAULT 'ÖPPEN', exit_ts INTEGER, exit_price REAL, days INTEGER, ret REAL, lev_ret TEXT, note TEXT,
  UNIQUE(asset_id, bar_ts, strategy, profile));
CREATE INDEX IF NOT EXISTS ix_dec_state ON decisions(state, asset_id);
CREATE TABLE IF NOT EXISTS lessons(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, kind TEXT, asset_id TEXT, decision_id INTEGER, text TEXT NOT NULL, source TEXT DEFAULT 'auto');
"""


def init() -> None:
    """Tabellerna skapas normalt vid db.init(); här säkerställs de också för en databas som skapats före minnet fanns."""
    for stmt in [x.strip() for x in SCHEMA.split(";") if x.strip()]:
        db.x(stmt)


# ----------------------------------------------------------------- rena beräkningar
def resolve(bars: list[dict], entry: float, stop: float, target: float, hold: int) -> dict | None:
    """Följ affären dag för dag (ingång = stängning på signaldagen). Stop först om både stop och mål ryms i samma dag; gap fyller vid öppning.
    Returnerar None om affären ännu inte är avgjord. bars = dagsstaplar efter signaldagen."""
    prev, path = entry, []
    for i, b in enumerate(bars[:hold], 1):
        o, h, l, c = b["o"], b["h"], b["l"], b["c"]
        if o <= stop or l <= stop:
            px = o if o <= stop else stop
            return {"state": "STOP", "exit_price": px, "days": i, "ts": b["ts"], "path": path + [px / prev - 1], "entry": entry}
        if o >= target or h >= target:
            px = o if o >= target else target
            return {"state": "MÅL", "exit_price": px, "days": i, "ts": b["ts"], "path": path + [px / prev - 1], "entry": entry}
        path.append(c / prev - 1)
        prev = c
        if i == hold:
            return {"state": "TID", "exit_price": c, "days": i, "ts": b["ts"], "path": path, "entry": entry}
    return None


def lev_returns(path: list[float], levs=LEVS) -> dict:
    """Utfall i produkten med daglig nollställning (hävstång på varje dags rörelse) – före spread och courtage. Minst −100 %."""
    out = {}
    for L in levs:
        v = 1.0
        for r in path:
            v *= max(0.0, 1.0 + L * r)
        out[str(L)] = v - 1.0
    return out


def beta_ci(wins: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """Bayesiansk (Beta(1,1)-prior) skattning av träffsäkerhet: medel och ungefärligt 95 %-intervall. Få affärer ger ett brett intervall."""
    if n <= 0:
        return None
    a, b = 1 + wins, 1 + n - wins
    m = a / (a + b)
    sd = math.sqrt(a * b / ((a + b) ** 2 * (a + b + 1)))
    return max(0.0, m - z * sd), min(1.0, m + z * sd)


# ----------------------------------------------------------------- skriva och följa upp
def _context(aid: str) -> dict:
    ctx: dict = {}
    try:
        from . import risk
        v = risk.vol_state(aid)
        if v:
            ctx["vol_ratio"] = round(v["ratio"], 2)
            ctx["vol_forecast_daily_pct"] = round(v["forecast_daily_pct"], 2)
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import regime, strategies
        from .marketdata import consistent_suffix
        rows = db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts DESC LIMIT 700", (aid,))[::-1]
        rows, _ = consistent_suffix(rows, "1d")
        if len(rows) >= 300:
            r = regime.current(strategies.arrays(rows))
            if r:
                ctx["regime"] = r["regime"]
                ctx["regime_text"] = r["text"]
    except Exception:  # noqa: BLE001
        pass
    return ctx


def record(aid: str, name: str, sf: dict, strategy: str, profile: str, lev: int, stake: float, extra: dict | None = None) -> int | None:
    """Spara en rekommendation (idempotent per tillgång+stapel+strategi+profil). Får aldrig kasta: minnet är aldrig skäl att missa en notis."""
    try:
        init()
        ctx = {**_context(aid), **(extra or {})}
        with db.tx() as c:
            cur = c.execute("INSERT OR IGNORE INTO decisions(ts,asset_id,name,strategy,profile,bar_ts,entry,stop,target,hold,lev,stake,context) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (int(time.time()), aid, name, strategy, profile, int(sf["bar_ts"]), float(sf["entry"]), float(sf["stop"]), float(sf["target"]), int(sf["hold"]),
                             int(lev), float(stake), json.dumps(ctx, ensure_ascii=False)))
            return cur.lastrowid if cur.rowcount else None
    except Exception:  # noqa: BLE001
        return None


def resolve_open(now: float | None = None) -> int:
    """Avgör öppna rekommendationer mot dagsstaplarna efter signalen och skriver en kort faktabaserad lärdom per avslut. Returnerar antal avgjorda."""
    init()
    n = 0
    for d in db.q("SELECT * FROM decisions WHERE state='ÖPPEN' ORDER BY id LIMIT 500"):
        bars = db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' AND ts>? ORDER BY ts", (d["asset_id"], d["bar_ts"] + 43200))
        r = resolve(bars, d["entry"], d["stop"], d["target"], d["hold"])
        if not r:
            continue
        ret = r["exit_price"] / d["entry"] - 1
        lr = lev_returns(r["path"])
        db.x("UPDATE decisions SET state=?, exit_ts=?, exit_price=?, days=?, ret=?, lev_ret=? WHERE id=? AND state='ÖPPEN'",
             (r["state"], r["ts"], r["exit_price"], r["days"], ret, json.dumps(lr), d["id"]))
        ctx = json.loads(d["context"] or "{}")
        bits = [f"vol {ctx['vol_ratio']:.2f}× normalt" if ctx.get("vol_ratio") else None, ctx.get("regime_text")]
        txt = (f"{d['name'] or d['asset_id']} ({d['strategy']}, profil {d['profile']}): {r['state']} efter {r['days']} dag(ar), underliggande {ret * 100:+.1f} %"
               f", i x{d['lev']}-produkten ca {lr.get(str(d['lev']), lr['5']) * 100:+.0f} %. Läge vid signalen: {', '.join(b for b in bits if b) or 'okänt'}.")
        db.x("INSERT INTO lessons(ts,kind,asset_id,decision_id,text,source) VALUES(?,?,?,?,?,'auto')", (int(now or time.time()), r["state"], d["asset_id"], d["id"], txt))
        n += 1
    return n


def add_lesson(text: str, asset_id: str | None = None, kind: str = "anteckning") -> int:
    init()
    text = (text or "").strip()
    if not text or len(text) > 2000:
        raise ValueError("lärdomen måste vara 1–2000 tecken")
    return db.x("INSERT INTO lessons(ts,kind,asset_id,text,source) VALUES(?,?,?,?,'du')", (int(time.time()), kind, asset_id, text))


# ----------------------------------------------------------------- läsa och sammanfatta
def summary() -> dict:
    """Utfall av avgjorda rekommendationer: totalt, per strategi/profil/regim och per hävstång, med Bayesiansk osäkerhet. Få affärer => brett intervall (och ingen slutsats)."""
    init()
    rows = [r for r in db.q("SELECT * FROM decisions WHERE state!='ÖPPEN'")]

    def agg(sub: list[dict]) -> dict:
        n = len(sub)
        if not n:
            return {"n": 0}
        ret = np.array([x["ret"] for x in sub])
        wins = int((ret > 0).sum())
        ci = beta_ci(wins, n)
        lv = {}
        for L in LEVS:
            v = np.array([json.loads(x["lev_ret"] or "{}").get(str(L), np.nan) for x in sub], float)
            v = v[np.isfinite(v)]
            if len(v):
                lv[str(L)] = {"mean": float(v.mean()), "median": float(np.median(v)), "win": float((v > 0).mean()), "ruin": float((v <= -0.9).mean())}
        return {"n": n, "win": wins / n, "win_ci": list(ci) if ci else None, "mean_underlying": float(ret.mean()), "avg_days": float(np.mean([x["days"] for x in sub])),
                "goal": sum(x["state"] == "MÅL" for x in sub), "stop": sum(x["state"] == "STOP" for x in sub), "time": sum(x["state"] == "TID" for x in sub), "by_lev": lv,
                "enough": n >= 30}

    by = {}
    for key in ("strategy", "profile"):
        for v in sorted({r[key] for r in rows if r[key]}):
            by[f"{key}:{v}"] = agg([r for r in rows if r[key] == v])
    reg = {}
    for r in rows:
        g = (json.loads(r["context"] or "{}")).get("regime")
        if g:
            reg.setdefault(g, []).append(r)
    by.update({f"regim:{g}": agg(v) for g, v in sorted(reg.items())})
    open_n = db.one("SELECT COUNT(*) n FROM decisions WHERE state='ÖPPEN'")["n"]
    return {"total": agg(rows), "by": by, "open": open_n,
            "note": "Mäter utfallet av det som rekommenderats – ändrar inga regler automatiskt. Under 30 avgjorda affärer säger siffrorna lite; titta på intervallet."}


def recent(limit: int = 50) -> dict:
    init()
    limit = max(1, min(int(limit), 200))
    dec = db.q("SELECT id,ts,asset_id,name,strategy,profile,entry,stop,target,hold,lev,stake,state,exit_price,days,ret,context FROM decisions ORDER BY id DESC LIMIT ?", (limit,))
    for d in dec:
        d["context"] = json.loads(d["context"] or "{}")
    return {"decisions": dec, "lessons": db.q("SELECT id,ts,kind,asset_id,decision_id,text,source FROM lessons ORDER BY id DESC LIMIT ?", (limit,))}


def search(q: str, limit: int = 50) -> list[dict]:
    init()
    q = (q or "").strip()[:100]
    if not q:
        return []
    like = f"%{q}%"
    return db.q("SELECT id,ts,kind,asset_id,text,source FROM lessons WHERE text LIKE ? OR asset_id LIKE ? ORDER BY id DESC LIMIT ?", (like, like, max(1, min(int(limit), 200))))
