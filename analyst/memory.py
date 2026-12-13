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
            a = strategies.arrays(rows)
            r = regime.current(a)
            if r:
                ctx["regime"] = r["regime"]
                ctx["regime_text"] = r["text"]
            ctx.update({k: v for k, v in features_at(a, strategies._prep(a)).items()})    # chartens 'fingeravtryck' vid köptillfället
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
        try:                                                                                   # vad charten gjorde (faktabeskrivning) sparas med lärdomen
            from . import autopsy
            a_ = autopsy.signal(d["asset_id"], d["bar_ts"], d["strategy"], hold=d["hold"], plan_abs=(d["entry"], d["stop"], d["target"]))
            if a_:
                txt += " " + " ".join(l for l in a_["lines"][1:-1] if "olika köp" not in l)
        except Exception:  # noqa: BLE001
            pass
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
def summary(asset_id: str | None = None) -> dict:
    """Utfall av avgjorda rekommendationer: totalt, per strategi/profil/regim och per hävstång, med Bayesiansk osäkerhet. Få affärer => brett intervall (och ingen slutsats)."""
    init()
    rows = [r for r in db.q("SELECT * FROM decisions WHERE state!='ÖPPEN' AND profile NOT LIKE 'hist:%'" + (" AND asset_id=?" if asset_id else ""), (asset_id,) if asset_id else ())]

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
    open_n = db.one("SELECT COUNT(*) n FROM decisions WHERE state='ÖPPEN' AND profile NOT LIKE 'hist:%'" + (" AND asset_id=?" if asset_id else ""), (asset_id,) if asset_id else ())["n"]
    return {"total": agg(rows), "by": by, "open": open_n,
            "note": "Mäter utfallet av det som rekommenderats – ändrar inga regler automatiskt. Under 30 avgjorda affärer säger siffrorna lite; titta på intervallet."}


def recent(limit: int = 50) -> dict:
    init()
    limit = max(1, min(int(limit), 200))
    dec = db.q("SELECT id,ts,asset_id,name,strategy,profile,entry,stop,target,hold,lev,stake,state,exit_price,days,ret,context FROM decisions WHERE profile NOT LIKE 'hist:%' ORDER BY id DESC LIMIT ?", (limit,))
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


# ======================================================================================================
# BOLLPLANKET: hur såg charten ut före varje affär, och vad skiljer vinnare från förlorare?
# ======================================================================================================
FEATURES = ("rsi14", "rsi2", "d20", "d50", "d200", "bb_pos", "mom5", "mom20", "atr_pct", "atr_ratio", "bbw_rank", "range_pos", "ha_bull", "ha_red_run", "ha_nolower", "eom", "gap")
FLABEL = {"rsi14": "RSI(14)", "rsi2": "RSI(2)", "d20": "avstånd till 20-dagarssnitt (ATR)", "d50": "avstånd till 50-dagarssnitt (ATR)", "d200": "avstånd till 200-dagarssnitt (ATR)",
          "bb_pos": "läge i Bollingerbandet (0=nedre, 1=övre)", "mom5": "5 dagars rörelse (ATR)", "mom20": "20 dagars rörelse (ATR)", "atr_pct": "daglig rörlighet (ATR i %)",
          "atr_ratio": "rörlighet mot de senaste 50 dagarna", "bbw_rank": "bandbredd (rank senaste 120 d)", "range_pos": "läge i 20-dagarsspannet (0=botten, 1=toppen)",
          "ha_bull": "Heikin Ashi-ljus är grönt (1) eller rött (0)", "ha_red_run": "antal röda Heikin Ashi-ljus i rad före signalen", "ha_nolower": "Heikin Ashi utan nedre veke (stark trend)",
          "eom": "månadsskifte (≤3 handelsdagar kvar av månaden)", "gap": "öppningsgap (ATR)"}


def heikin_ashi(a: dict) -> dict:
    o, h, l, c = a["o"], a["h"], a["l"], a["c"]
    hc = (o + h + l + c) / 4
    ho = np.empty_like(hc)
    ho[0] = (o[0] + c[0]) / 2
    for i in range(1, len(hc)):
        ho[i] = (ho[i - 1] + hc[i - 1]) / 2
    hl = np.minimum(l, np.minimum(ho, hc))
    bull = hc > ho
    nolower = np.isclose(hl, np.minimum(ho, hc), rtol=1e-9, atol=1e-12) & (np.minimum(ho, hc) <= l + 1e-12)
    return {"bull": bull, "nolower": nolower}


def features_series(a: dict, p: dict) -> dict:
    """Alla chartfunktioner för varje stapel (endast data fram till och med stapeln – inget framtidsläckage)."""
    import pandas as pd
    c, o, h, l, atr = a["c"], a["o"], a["h"], a["l"], a["atr"]
    s = pd.Series(c)
    sma20, sma50 = s.rolling(20).mean().values, s.rolling(50).mean().values
    sd20 = s.rolling(20).std().values
    A = np.where(atr > 0, atr, np.nan)
    f = {"rsi14": p["rsi14"], "rsi2": p["rsi2"], "d20": (c - sma20) / A, "d50": (c - sma50) / A, "d200": (c - a["sma200"]) / A}
    lo, up = sma20 - 2 * sd20, sma20 + 2 * sd20
    f["bb_pos"] = (c - lo) / np.where(up - lo > 0, up - lo, np.nan)
    prev5, prev20 = np.r_[np.full(5, np.nan), c[:-5]], np.r_[np.full(20, np.nan), c[:-20]]
    f["mom5"], f["mom20"] = (c - prev5) / A, (c - prev20) / A
    f["atr_pct"] = atr / c * 100
    f["atr_ratio"] = atr / pd.Series(atr).rolling(50).mean().values
    f["bbw_rank"] = p["bbw_rank"]
    hh20, ll20 = pd.Series(h).rolling(20).max().values, pd.Series(l).rolling(20).min().values
    f["range_pos"] = (c - ll20) / np.where(hh20 - ll20 > 0, hh20 - ll20, np.nan)
    ha = heikin_ashi(a)
    f["ha_bull"] = ha["bull"].astype(float)
    # röda i rad före signalen: räkna bakåt från föregående stapel
    red = np.zeros(len(c))
    for i in range(1, len(c)):
        red[i] = red[i - 1] + 1 if not ha["bull"][i - 1] else 0
    f["ha_red_run"] = red
    f["ha_nolower"] = ha["nolower"].astype(float)
    d = pd.to_datetime(a["ts"] + 43200, unit="s")
    month = d.to_period("M").astype(str).values
    left = np.zeros(len(c))
    for i in range(len(c)):
        j = i + 1
        k = 0
        while j < len(c) and month[j] == month[i] and k < 4:
            k += 1
            j += 1
        left[i] = k if (j >= len(c) or month[j] != month[i]) else 9
    f["eom"] = (left <= 3).astype(float)
    f["gap"] = (o - np.r_[np.nan, c[:-1]]) / A
    return f


def features_at(a: dict, p: dict, i: int | None = None) -> dict:
    fs = features_series(a, p)
    i = len(a["c"]) - 1 if i is None else i
    return {k: (None if not np.isfinite(v[i]) else round(float(v[i]), 4)) for k, v in ((k, fs[k]) for k in FEATURES)}


def backfill(max_assets: int | None = None) -> dict:
    """Fyll minnet med strategiernas historiska affärer (samma signaler, samma stop/mål/hållning som profilen) så att bollplanket har tusentals exempel i stället för några få.
    OBS: strategierna är valda på samma data (in-sample) – utfallen är en indikation, inte ett bevis. Idempotent."""
    from . import regime, strategies
    from .marketdata import consistent_suffix
    init()
    prof = strategies.profile_name()
    t = strategies.table() or {"per_asset": {}}
    n_new = n_assets = 0
    for aid, pk in list(t["per_asset"].items()):
        if not pk.get("validated"):
            continue
        if max_assets and n_assets >= max_assets:
            break
        rows = db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts", (aid,))
        rows, _ = consistent_suffix(rows, "1d")
        if len(rows) < 400:
            continue
        n_assets += 1
        a = strategies.arrays(rows)
        pr = strategies._prep(a)
        fs = features_series(a, pr)
        L = regime.labels(a)
        name = (db.one("SELECT name FROM assets WHERE id=?", (aid,)) or {"name": aid})["name"]
        ins = []
        for alt in strategies._alts(pk, prof):
            with np.errstate(all="ignore"):
                sig = np.asarray(strategies.STRATS[alt["strategy"]]["fn"](a, pr), bool)
            for i in strategies._entries(sig, len(a["c"]), a["atr"]):
                e, atr = float(a["c"][i]), float(a["atr"][i])
                bars = [{"ts": int(a["ts"][j]), "o": a["o"][j], "h": a["h"][j], "l": a["l"][j], "c": a["c"][j]} for j in range(i + 1, min(len(a["c"]), i + 1 + alt["hold"]))]
                r = resolve(bars, e, e - alt["stop_atr"] * atr, e + alt["target_atr"] * atr, alt["hold"])
                if not r:
                    continue
                ctx = {k: (None if not np.isfinite(fs[k][i]) else round(float(fs[k][i]), 4)) for k in FEATURES}
                ctx["src"] = "backfill"
                if L["ok"][i]:
                    ctx["regime"] = regime.name(int(L["trend"][i]), int(L["vol"][i]))
                ins.append((int(a["ts"][i]), aid, name, alt["strategy"], "hist:" + prof, int(a["ts"][i]), e, e - alt["stop_atr"] * atr, e + alt["target_atr"] * atr, alt["hold"], 1, 0.0,
                            json.dumps(ctx), r["state"], r["ts"], r["exit_price"], r["days"], r["exit_price"] / e - 1, json.dumps(lev_returns(r["path"]))))
        if ins:
            with db.tx() as c:
                cur = c.executemany("INSERT OR IGNORE INTO decisions(ts,asset_id,name,strategy,profile,bar_ts,entry,stop,target,hold,lev,stake,context,state,exit_ts,exit_price,days,ret,lev_ret) "
                                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", ins)
                n_new += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
    return {"assets": n_assets, "new": n_new, "profile": prof}


_DS_CACHE: dict = {}


def _dataset(profile_prefix: str = "hist:") -> tuple[list[dict], np.ndarray, np.ndarray, list[str]]:
    """Historikmatrisen (30 000 rader JSON → arrays) tar sekunder att bygga; den byggs om först när raderna ändrats (antal/senaste id/avslutade)."""
    sig = db.one("SELECT COUNT(*) n, COALESCE(MAX(id),0) m, COALESCE(SUM(state!='ÖPPEN'),0) c, COALESCE(SUM(ret),0) r, COALESCE(SUM(LENGTH(context)),0) l FROM decisions WHERE profile LIKE ?", (profile_prefix + "%",))
    key = (str(db.config.DB_PATH) if hasattr(db, "config") else "", profile_prefix, sig["n"], sig["m"], sig["c"], sig["r"], sig["l"])
    hit = _DS_CACHE.get(profile_prefix)
    if hit and hit[0] == key:
        return hit[1]
    res = _dataset_build(profile_prefix)
    _DS_CACHE[profile_prefix] = (key, res)
    return res


def _dataset_build(profile_prefix: str = "hist:") -> tuple[list[dict], np.ndarray, np.ndarray, list[str]]:
    rows = db.q("SELECT id,asset_id,strategy,ret,state,context,bar_ts FROM decisions WHERE state!='ÖPPEN' AND profile LIKE ?", (profile_prefix + "%",))
    X = np.full((len(rows), len(FEATURES)), np.nan)
    for r_i, r in enumerate(rows):
        ctx = json.loads(r["context"] or "{}")
        for k_i, k in enumerate(FEATURES):
            v = ctx.get(k)
            if v is not None:
                X[r_i, k_i] = v
    y = np.array([r["ret"] for r in rows], float)
    return rows, X, y, [r["strategy"] for r in rows]


def _p_from_z(z: float) -> float:
    return math.erfc(abs(z) / math.sqrt(2))


def _month_cluster_test(win: np.ndarray, month: np.ndarray, hi: np.ndarray, lo: np.ndarray, min_each: int = 5) -> tuple[float, int, float]:
    """Skillnad i träffprocent (högsta minus lägsta tredjedelen) per KALENDERMÅNAD, sedan t-test över månaderna.
    Affärer i samma månad (och över tillgångar) är starkt beroende av varandra; att räkna dem som oberoende ger absurt höga z-värden. Returnerar (z, antal månader, medelskillnad)."""
    diffs = []
    for m in np.unique(month):
        mm = month == m
        h, l = hi & mm, lo & mm
        if h.sum() >= min_each and l.sum() >= min_each:
            diffs.append(win[h].mean() - win[l].mean())
    d = np.array(diffs)
    if len(d) < 24:
        return 0.0, len(d), float(d.mean()) if len(d) else 0.0
    se = d.std(ddof=1) / math.sqrt(len(d))
    return (float(d.mean() / se) if se > 0 else 0.0), len(d), float(d.mean())


def _analyze_one(rows: list[dict], X: np.ndarray, y: np.ndarray) -> dict:
    n = len(y)
    win = y > 0
    ts = np.array([r["bar_ts"] for r in rows])
    month = (ts // (30 * 86400)).astype(int)
    half = ts >= np.median(ts)                                           # senare halvan av tiden
    res = []
    for k_i, k in enumerate(FEATURES):
        x = X[:, k_i]
        ok = np.isfinite(x)
        if ok.sum() < 200 or np.nanstd(x[ok]) == 0:
            continue
        q1, q2 = np.nanpercentile(x[ok], [33.3, 66.7])
        lo_m, hi_m = (ok & (x <= q1), ok & (x > q1)) if q1 == q2 else (ok & (x <= q1), ok & (x > q2))
        mid_m = ok & ~lo_m & ~hi_m

        def st(m):
            return {"n": int(m.sum()), "win": float(win[m].mean()) if m.any() else None, "mean": float(y[m].mean()) if m.any() else None}
        lo, mid, hi = st(lo_m), st(mid_m), st(hi_m)
        if lo["n"] < 60 or hi["n"] < 60:
            continue
        z, months, md = _month_cluster_test(win, month, hi_m, lo_m)
        halves = []
        for hm in (~half, half):
            zz, mm_, dd = _month_cluster_test(win, month, hi_m & hm, lo_m & hm, 3)
            halves.append(float(dd) if mm_ >= 12 else None)
        stable = all(h is not None for h in halves) and np.sign(halves[0]) == np.sign(halves[1]) == np.sign(z) and z != 0
        res.append({"feature": k, "label": FLABEL[k], "low": lo, "mid": mid, "high": hi, "cuts": [float(q1), float(q2)], "z": float(z), "p": _p_from_z(z), "months": months,
                    "mean_diff": md, "stable_in_both_halves": bool(stable), "halves": halves})
    srt = sorted(res, key=lambda r: r["p"])
    m, run = len(srt), 0.0
    for rank, r in enumerate(srt):                                       # Holm
        run = max(run, min(1.0, r["p"] * (m - rank)))
        r["p_holm"] = run
        r["verdict"] = "SAMBAND" if (run < 0.05 and r["stable_in_both_halves"]) else "BRUS?"
    return {"n": n, "base_win": float(win.mean()), "base_mean": float(y.mean()), "tests": m, "findings": srt}


def _hist_prefix() -> str:
    from . import strategies
    return "hist:" + strategies.profile_name()


def analyze(strategy: str | None = None, prefix: str | None = None) -> dict:
    """Vad skiljer vinnare från förlorare? Görs PER STRATEGI (olika strategier har olika normal träffprocent). För varje chartfunktion: träffprocent i lägsta/mellersta/högsta tredjedelen,
    månadsklustrat test (affärer i samma månad är beroende), Holm-korrigering över alla funktioner och krav på samma riktning i båda halvorna av tiden.
    Ärligt: de flesta samband är brus; bara 'SAMBAND' får kallas lärdom, och även det är in-sample."""
    rows, X, y, strat = _dataset(prefix or _hist_prefix())
    out = {}
    for key in sorted(set(strat)):
        if strategy and key != strategy:
            continue
        keep = np.array([s == key for s in strat])
        if keep.sum() < 300:
            continue
        out[key] = _analyze_one([r for r, k in zip(rows, keep) if k], X[keep], y[keep])
    return {"strategies": out, "total_trades": len(y),
            "note": "Affärerna är strategiernas historiska signaler på data som strategierna valts på (in-sample), analyserade per strategi med månadsklustrat test, Holm-korrigering och krav på samma riktning i båda halvorna. 'SAMBAND' = klarar allt det; 'BRUS?' = tolka inte som regel."}


def similar(aid: str, k: int = 100) -> dict | None:
    """Hur gick det förra gångerna charten såg ut så här? k närmaste grannar (standardiserade chartfunktioner) bland historiska affärer i samma strategi.
    Jämförs alltid mot strategins normala träffprocent – 'liknande lägen vann 55 %' betyder inget om strategin alltid vinner 55 %."""
    from . import strategies
    from .marketdata import consistent_suffix
    rows_b = db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts DESC LIMIT 700", (aid,))[::-1]
    rows_b, _ = consistent_suffix(rows_b, "1d")
    if len(rows_b) < 300:
        return None
    sf = strategies.signal_for(aid) or {}
    key = sf.get("strategy")
    a = strategies.arrays(rows_b)
    now = features_at(a, strategies._prep(a))
    rows, X, y, strat = _dataset(_hist_prefix())
    if key:
        keep = np.array([s == key for s in strat])
        X, y = X[keep], y[keep]
    if len(y) < 100:
        return {"n": 0, "note": "För få historiska affärer i minnet – kör backfill."}
    x0 = np.array([np.nan if now[f] is None else now[f] for f in FEATURES], float)
    mu, sd = np.nanmean(X, axis=0), np.nanstd(X, axis=0)
    sd[sd == 0] = 1
    Z, z0 = (X - mu) / sd, (x0 - mu) / sd
    use = np.isfinite(z0)
    Zf = np.where(np.isfinite(Z), Z, 0.0)
    dist = np.sqrt(((Zf[:, use] - z0[use]) ** 2).sum(axis=1))
    idx = np.argsort(dist)[:min(k, len(y))]
    w, base = y[idx] > 0, y > 0
    ci = beta_ci(int(w.sum()), len(w))
    return {"n": int(len(idx)), "strategy": key, "win": float(w.mean()), "win_ci": list(ci) if ci else None, "mean": float(y[idx].mean()),
            "base_win": float(base.mean()), "base_mean": float(y.mean()), "features_now": now,
            "better_than_normal": bool(ci and ci[0] > base.mean()),
            "note": "Liknande lägen i strategins historik (in-sample). Bara intressant om intervallet ligger klart över normala träffprocenten; annars är det samma sak som alltid."}


def hist_count() -> int:
    init()
    return db.one("SELECT COUNT(*) n FROM decisions WHERE profile=?", (_hist_prefix(),))["n"]


def similar_note(aid: str, min_n: int = 30) -> str:
    """En rad till köpnotisen – ENDAST när liknande lägen i historiken skiljer sig tydligt från strategins normala träffprocent (intervallet utesluter normalen). Annars tomt.
    Det är in-sample-statistik: formuleras som historik, aldrig som löfte."""
    try:
        if not hist_count():
            return ""
        s = similar(aid)
        if not s or s.get("n", 0) < min_n or not s.get("win_ci"):
            return ""
        lo, hi = s["win_ci"]
        if lo > s["base_win"]:
            word = "bättre än vanligt"
        elif hi < s["base_win"]:
            word = "sämre än vanligt"
        else:
            return ""
        return f" Historik: i {s['n']} liknande lägen vann {s['win'] * 100:.0f} % (normalt {s['base_win'] * 100:.0f} % för strategin) – {word}. Ingen garanti."
    except Exception:  # noqa: BLE001
        return ""


# ======================================================================================================
# LOGGBOK: varje signal loggas automatiskt när den uppstår (även de du inte fick notis om eller inte kunde handla),
# med plan och regelversion fastlåsta vid signalen (INSERT OR IGNORE – ändras aldrig i efterhand). Det är den enda rena framåtstatistiken.
def mark(aid: str, bar_ts: int, strategy: str, profile: str, **fields) -> None:
    """Uppdatera statusfält i context för en loggad signal (planen, ingång/stop/mål, rörs aldrig)."""
    try:
        with db.tx() as c:
            r = c.execute("SELECT id,context FROM decisions WHERE asset_id=? AND bar_ts=? AND strategy=? AND profile=?", (aid, int(bar_ts), strategy, profile)).fetchone()
            if not r:
                return
            ctx = json.loads(r["context"] or "{}")
            ctx.update(fields)
            c.execute("UPDATE decisions SET context=? WHERE id=?", (json.dumps(ctx, ensure_ascii=False), r["id"]))
    except Exception:  # noqa: BLE001
        pass


def log_signal(aid: str, name: str, sf: dict, lev: int, stake: float, status: str) -> None:
    """Logga (om ny) och sätt status: 'pushad' | 'väntar på öppning' | 'blockerad av riskregel: …'. Får aldrig kasta."""
    from . import strategies
    prof = strategies.profile_name()
    record(aid, name, sf, sf["strategy"], prof, lev, stake, {"status": status})
    try:
        r = db.one("SELECT context FROM decisions WHERE asset_id=? AND bar_ts=? AND strategy=? AND profile=?", (aid, int(sf["bar_ts"]), sf["strategy"], prof))
        if r and json.loads(r["context"] or "{}").get("status") == "pushad" and status != "pushad":
            return                                                                     # en skickad notis nedgraderas aldrig
    except Exception:  # noqa: BLE001
        pass
    mark(aid, sf["bar_ts"], sf["strategy"], prof, status=status)


def focus_log(aid: str, limit: int = 30) -> dict:
    """Loggbok för en tillgång: signaler, status, utfall och dina egna affärer, plus ren framåtsammanfattning."""
    init()
    rows = db.q("SELECT id,ts,name,strategy,profile,bar_ts,entry,stop,target,hold,lev,stake,state,exit_ts,exit_price,days,ret,lev_ret,context FROM decisions "
                "WHERE asset_id=? AND profile NOT LIKE 'hist:%' ORDER BY bar_ts DESC LIMIT ?", (aid, max(1, min(int(limit), 200))))
    out = []
    for d in rows:
        ctx = json.loads(d.pop("context") or "{}")
        lr = json.loads(d.pop("lev_ret") or "{}")
        pos = db.q("SELECT id,state,opened_at FROM positions WHERE mode='real' AND asset_id=? AND opened_at>=? AND opened_at<=? ORDER BY opened_at",
                   (aid, d["bar_ts"], d["bar_ts"] + (int(d["hold"]) + 3) * 86400))
        mine = None
        if pos:
            try:
                from . import positions
                mine = {"id": pos[0]["id"], "state": pos[0]["state"], "realized": positions._calc(pos[0]["id"])["realized"] if pos[0]["state"] == "closed" else None}
            except Exception:  # noqa: BLE001
                mine = {"id": pos[0]["id"], "state": pos[0]["state"], "realized": None}
        out.append({**d, "status": ctx.get("status", "pushad" if ctx.get("venue_checked") else "loggad"), "x3": lr.get("3"), "x5": lr.get("5"), "mine": mine})
    allrows = db.q("SELECT state,context FROM decisions WHERE asset_id=? AND profile NOT LIKE 'hist:%'", (aid,))
    st = {"signals": len(allrows), "resolved": sum(1 for r in allrows if r["state"] != "ÖPPEN"), "open": sum(1 for r in allrows if r["state"] == "ÖPPEN"),
          "pushed": sum(1 for r in allrows if json.loads(r["context"] or "{}").get("status") == "pushad" or json.loads(r["context"] or "{}").get("venue_checked")),
          "taken_by_you": sum(1 for o in out if o["mine"])}
    return {"asset_id": aid, "counts": st, "summary": summary(aid), "signals": out,
            "note": "Signalerna loggas automatiskt, med plan låst vid signalen. Under ca 30 avgjorda säger statistiken lite – titta på intervallet. Dina egna affärer kopplas in när du registrerat köpet (inom hållningstiden efter signalen)."}
