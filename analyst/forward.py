"""Framåttest: låst test med alla köplägen, inriktning (index/råvaror/aktier), utvärdering mot gränser som skrevs ner innan start (forward_lock.json).

Tillståndslöst och därför robust mot att Render startar om: strategierna är deterministiska funktioner av tidigare dagsstaplar,
så vi *spelar upp* vilka köpsignaler som skulle ha utlösts sedan startdatumet och simulerar varje affär med samma regler
(stop/mål/tid, gapmedvetet, kostnader) som backtesten. Inget behöver sparas – bara startdatumet i config.json ("forward").
Affären öppnas på signaldagens stängning (samma som backtesten); verkligt pris nästa öppning loggas separat som slipp.
Ingen order läggs någonsin – detta är en utvärdering av systemets signaler, inte din handel.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from . import leverlab, db, playbook, strategies
from .config import load_config
from .marketdata import consistent_suffix

LEVS = (1, 2, 3, 4, 5, 10, 15, 20)


def window() -> dict:
    f = load_config().get("forward") or {"start": "2026-12-10", "days": 21}
    start = int(datetime.strptime(f["start"], "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    days = int(f.get("days", 21))
    now = int(time.time())
    return {"start_ts": start, "start": f["start"], "days": days, "end_ts": start + days * 86400, "day": max(0, min(days, (now - start) // 86400 + 1)) if now >= start else 0,
            "started": now >= start, "finished": now >= start + days * 86400}


LOCK_FILE = Path(__file__).resolve().parent / "static_data" / "forward_lock.json"
_LOCK: dict = {"v": None, "now": None}


def _source(path: str, names: set) -> list[str]:
    """Funktionernas källtext via ast: samma svar oavsett Python-version (servern och utvecklingsmiljön har olika)."""
    txt = Path(path).read_text(encoding="utf-8")
    return [ast.get_source_segment(txt, n) for n in ast.parse(txt).body if isinstance(n, ast.FunctionDef) and n.name in names]


def rules_fingerprint() -> str:
    """Avtryck av allt som avgör vilka affärer som tas i testet och hur de räknas. Ändras en regel, en kostnad eller urvalet ändras avtrycket."""
    from . import fair
    from .config import load_config as lc
    t = strategies.table() or {}
    keys = sorted({x[0] for v in strategies.CLASS_STRATS.values() for x in v})
    uni = sorted((aid, pk.get("cls"), sorted((x["strategy"], x["stop_atr"], x["target_atr"], x["hold"]) for x in strategies._alts(pk, LOCK_PROFILE))) for aid, pk in (t.get("per_asset") or {}).items() if pk.get("validated"))
    fns = {strategies.STRATS[k]["fn"].__name__ for k in keys} | {"_prep", "_cal", "arrays", "_alts", "sma", "ema", "_drop_partial"}
    code = _source(strategies.__file__, fns) + _source(__file__, {"_simulate", "_class_alts", "trades"}) + _source(playbook.__file__, {"exits", "product_returns", "lev_tables"})
    blob = json.dumps([uni, strategies.GAP, sorted(strategies.LIVE_OFF), strategies.PROFILES[LOCK_PROFILE], lc()["paper"], fair.CALENDAR, code], sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


LOCK_PROFILE = "vecka"


def lock() -> dict | None:
    """Testets förutbestämda regler. ok=False betyder att reglerna ändrats efter låsningen: då räknas inte testet."""
    if _LOCK["v"] is None:
        _LOCK["v"] = json.loads(LOCK_FILE.read_text()) if LOCK_FILE.exists() else {}
    if not _LOCK["v"] or _LOCK["v"].get("start") != window()["start"]:
        return None
    if _LOCK["now"] is None:
        _LOCK["now"] = rules_fingerprint()
    return {**_LOCK["v"], "ok": _LOCK["now"] == _LOCK["v"]["fingerprint"]}


def verdict(ts: list[dict], lk: dict, w: dict) -> dict:
    """Domen enligt gränserna i låsfilen. Kan aldrig bli 'bevisat': tre månadsskiften är för lite."""
    p = lk["pass"]
    sel = [x for x in ts if x["cls"] == "index" and x["strategy"] == "manadsskifte" and x["state"] == "stängd"]
    days = {playbook.month_index(np.array([x["signal_ts"] + 6 * 3600]))[0] for x in sel}
    m = float(np.mean([x["ret"][1] for x in sel])) if sel else None
    nq = [x for x in ts if x["asset_id"] == "nasdaq-100" and x["state"] == "stängd"]
    kr = [x["ret"][p["lev"]] * p["stake"] for x in nq]
    if not lk["ok"]:
        code, txt = "OGILTIGT", "Reglerna har ändrats efter att testet låstes. Resultatet räknas inte."
    elif m is None:
        code, txt = "VÄNTAR", "Inget månadsskifte har avslutats än."
    elif not w["finished"]:
        code, txt = "PÅGÅR", "Domen kommer när testet är slut."
    elif m < p["stop_below"]:
        code, txt = "STOPPA", "Månadsskiftet gick sämre än gränsen vi satte före start. Köpnotiserna bör stängas av."
    else:
        code, txt = "FORTSÄTT", "Månadsskiftet höll sig över gränsen. Det är inget bevis för vinst, bara att inget gått sönder."
    return {"code": code, "text": txt, "mean": m, "n": len(sel), "turns": len(days), "nasdaq": {"n": len(nq), "kr": float(sum(kr)), "lev": p["lev"], "stake": p["stake"]}}


def nasdaq_hold(since_ts: int, until_ts: int | None = None, exposure: float | None = None) -> dict | None:
    """Jämförelsen som alltid ska finnas: bara äga Nasdaq 100 utan hävstång under samma tid."""
    rows = db.q("SELECT ts,c FROM bars WHERE asset_id='nasdaq-100' AND tf='1d' AND ts>=? AND ts<=? ORDER BY ts", (since_ts - 5 * 86400, until_ts or 4102444800))
    pre = [r for r in rows if r["ts"] < since_ts]
    rows = pre[-1:] + [r for r in rows if r["ts"] >= since_ts]
    if len(rows) < 2:
        return None
    c = np.array([r["c"] for r in rows], float)
    ret = float(c[-1] / c[0] - 1)
    out = {"ret": ret, "from_ts": int(rows[0]["ts"]), "to_ts": int(rows[-1]["ts"])}
    if exposure:
        v = exposure * c / c[0]
        out.update({"exposure": float(exposure), "pnl": float(exposure * ret), "max_drawdown": float((v - np.maximum.accumulate(v)).min())})
    return out


def _simulate(a: dict, e: int, stop_atr: float, tgt_atr: float, hold: int, cfg: dict) -> dict:
    """En affär från signalstapel e. Gapmedveten: öppnar marknaden förbi stop/mål fylls den på öppningen; stop före mål samma dag."""
    n = len(a["c"])
    e = int(e)                                                    # numpy-heltal gör svaret icke-JSON-serialiserbart (500 på /api/forward när en affär är öppen)
    c, o, h, l, atr = a["c"], a["o"], a["h"], a["l"], a["atr"][e]
    stop, tgt = c[e] - stop_atr * atr, c[e] + tgt_atr * atr
    kx, px, reason, state = None, None, None, "öppen"
    for k in range(1, hold + 1):
        i = e + k
        if i >= n:
            break
        if o[i] <= stop:
            kx, px, reason = k, o[i], "stop (gap)"
        elif o[i] >= tgt:
            kx, px, reason = k, o[i], "mål (gap)"
        elif l[i] <= stop:
            kx, px, reason = k, stop, "stop"
        elif h[i] >= tgt:
            kx, px, reason = k, tgt, "mål"
        elif k == hold:
            kx, px, reason = k, c[i], "tid"
        if kx:
            state = "stängd"
            break
    if not kx:                                           # ännu öppen: värdera på senaste stängning
        kx = n - 1 - e
        if kx < 1:
            return {"state": "ny", "bars": 0}
        px, reason = c[n - 1], "öppen"
    sl = slice(e, e + kx + 1)
    ts_, c_, r_ = a["ts"][sl], a["c"][sl], a["r"][sl]
    Ls = np.array(LEVS, float)[:, None]
    x = 1 + Ls * r_[None, :]
    cs = np.cumsum(np.where(x > 1e-9, np.log(np.maximum(x, 1e-9)), -50.0), axis=1)         # alla hävstångsnivåer på en gång (samma tal som leverlab._cs per nivå)
    lev = Ls[:, 0]
    val = np.exp(cs[:, kx - 1] - cs[:, 0]) * np.maximum(0.0, 1 + lev * (px / c_[kx - 1] - 1))      # värdet fram till dagen före utgång, sedan utgångskursen
    rt = (np.where(lev > 1, cfg["lev_spread_pct"], cfg["spread_pct"]) + 2 * cfg["slippage_pct"]) / 100
    days = (ts_[kx] - ts_[0]) / 86400.0
    fin = ((lev - 1) * cfg["financing_rate_pct"] + np.where(lev > 1, cfg["product_fee_pct"], 0)) / 100 / 365 * days
    rv = val * (1 - rt) * (1 - fin) - 1
    rets = {L: float(rv[i]) for i, L in enumerate(LEVS)}
    nxt = float(o[e + 1]) if e + 1 < n else None
    return {"state": state, "reason": reason, "bars": kx, "exit_ts": int(a["ts"][e + kx]), "exit_px": float(px), "ret": rets, "stop": float(stop), "target": float(tgt),
            "next_open_slip": (float(nxt / c[e] - 1) if nxt else None)}


def _class_alts(cls: str, profile: str | None) -> list[dict]:
    """Klassens strategier (inte tillgångens efterhandsval) med profilens utgångar."""
    ov = strategies.PROFILES.get(profile or strategies.profile_name()) or {}
    out = []
    for key, stop, tgt, hold in strategies.CLASS_STRATS.get(cls, []):
        o = ov.get(key)
        out.append({"strategy": key, "stop_atr": o[0] if o else stop, "target_atr": o[1] if o else tgt, "hold": o[2] if o else hold})
    return out


QUAL_MIN_N = 15


def _qualified(a: dict, keep: list[int], alt: dict, cfg: dict) -> np.ndarray:
    """Utan framtidsläcka: en tillgång får handlas med strategin först när dess egna tidigare AVSLUTADE affärer (utgång före signaldagen)
    har positivt snitt (minst QUAL_MIN_N affärer) – samma krav som den levande 'validerad'-stämpeln, men bara med historik fram till signalen."""
    n = len(a["c"])
    K = np.array(keep, dtype=int)
    q = np.zeros(len(K), bool)
    full = K[K + alt["hold"] < n - 1]
    if len(full) < QUAL_MIN_N or not len(K):
        return q
    kx, px = playbook.exits(a, full, alt["stop_atr"], alt["target_atr"], alt["hold"])
    ret = np.asarray(playbook.product_returns(a, playbook.lev_tables(a)[1], 1, full, kx, px, cfg), float)
    xi = full + np.asarray(kx, int)
    o = np.argsort(xi, kind="stable")
    xs, cs = xi[o], np.cumsum(ret[o])
    for j, e in enumerate(K):
        m = int(np.searchsorted(xs, e, side="left"))        # affärer som avslutats före signalstapeln
        q[j] = m >= QUAL_MIN_N and cs[m - 1] / m > 0
    return q


def trades(since_ts: int | None = None, until_ts: int | None = None, profile: str | None = None, selection: str = "expanding") -> list[dict]:
    """Alla affärer som tillgångarnas strategier skulle ha utlöst i fönstret.
    selection='expanding' (standard): tillgången kvalificerar sig först när dess *tidigare* affärer är lönsamma (ingen framtidsinformation).
    selection='hindsight': bara tillgångar som är lönsamma över HELA historiken (så som 'validerad' ser ut idag) – ger ett för snällt resultat."""
    since = since_ts if since_ts is not None else window()["start_ts"]
    cfg = load_config()["paper"]
    t = strategies.table() or {}
    out = []
    for aid, pk in (t.get("per_asset") or {}).items():
        hind = selection == "hindsight"
        if hind and not pk.get("validated"):
            continue
        YIELD()
        rows = db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts", (aid,))
        rows, _ = consistent_suffix(rows, "1d")
        if len(rows) < 300:
            continue
        a = strategies.arrays(rows)
        p = strategies._prep(a)
        n = len(a["c"])
        for alt in (strategies._alts(pk, profile) if hind else _class_alts(pk.get("cls"), profile)):
            if (aid, alt["strategy"]) in strategies.LIVE_OFF:                 # avstängd: följer köpnotiserna
                continue
            with np.errstate(all="ignore"):
                sig = np.asarray(strategies.STRATS[alt["strategy"]]["fn"](a, p), bool)
            ok = sig.copy()
            ok[:252] = False
            ok &= np.isfinite(a["atr"])
            E = np.where(ok)[0]
            keep, last = [], -10**9
            for e in E:                                    # samma 5-dagars avstånd som i backtesten
                if e - last >= strategies.GAP:
                    keep.append(e)
                    last = e
            qual = np.ones(len(keep), bool) if hind else _qualified(a, keep, alt, cfg)
            for e, qok in zip(keep, qual):
                if not qok or a["ts"][e] < since or (until_ts and a["ts"][e] > until_ts):
                    continue
                sim = _simulate(a, e, alt["stop_atr"], alt["target_atr"], alt["hold"], cfg)
                if sim.get("state") == "ny":
                    sim = {"state": "ny", "bars": 0, "ret": {L: 0.0 for L in LEVS}, "reason": "ny", "exit_px": float(a["c"][e]), "next_open_slip": None}
                out.append({"asset_id": aid, "name": pk["name"], "cls": pk["cls"], "strategy": alt["strategy"], "strategy_name": strategies.STRATS[alt["strategy"]]["name"],
                            "signal_ts": int(a["ts"][e]), "entry": float(a["c"][e]), "uptrend": bool(a["c"][e] > a["sma200"][e]) if np.isfinite(a["sma200"][e]) else None,
                            "atr_pct": float(a["atr"][e] / a["c"][e] * 100), "weekday": int(datetime.fromtimestamp(a["ts"][e], timezone.utc).weekday()),
                            "stop_atr": alt["stop_atr"], "target_atr": alt["target_atr"], "hold": alt["hold"], **sim})
    out.sort(key=lambda x: x["signal_ts"])
    return out


def _agg(ts: list[dict], lev: int) -> dict:
    cl = [x for x in ts if x["state"] == "stängd"]
    mt = [x for x in ts if x["state"] in ("stängd", "öppen")]
    r = np.array([x["ret"][lev] for x in cl]) if cl else np.array([])
    m = np.array([x["ret"][lev] for x in mt]) if mt else np.array([])
    return {"signals": len(ts), "days": len({x["signal_ts"] // 86400 for x in ts}), "closed": len(cl), "open": sum(1 for x in ts if x["state"] == "öppen"),
            "win": float((r > 0).mean()) if len(r) else None, "mean": float(r.mean()) if len(r) else None, "median": float(np.median(r)) if len(r) else None,
            "worst": float(r.min()) if len(r) else None, "best": float(r.max()) if len(r) else None, "mean_incl_open": float(m.mean()) if len(m) else None,
            "stops": sum(1 for x in cl if x["reason"].startswith("stop")), "targets": sum(1 for x in cl if x["reason"].startswith("mål")), "timeouts": sum(1 for x in cl if x["reason"] == "tid")}


KNOWN_ISSUES = [
    "Strategierna valdes efter att resultaten setts bland 22 (datasnokning) – bara framåtresultat kan bekräfta dem.",
    "Aktieurvalet är dagens storbolag (överlevnadsbias): historiken är för snäll mot aktier.",
    "Backtesten köper på signaldagens stängning; i verkligheten fylls du oftast nästa dag (slipp redovisas separat).",
    "Gratis Render sover och glömmer lagrade data – därför spelas signalerna upp från marknadsdata i stället för att sparas.",
    "Kursdata från Yahoo kan vara fördröjd/saknas för vissa marknader; dagsstapeln för 'idag' kan ändras före stängning.",
    "Hävstångsprodukter räknas som dagligen ombalanserade med uppskattade kostnader; verkliga certifikat har egen spread/finansiering.",
    "Affärer på samma dag korrelerar (marknaden rör sig tillsammans) – antalet affärer är inte antalet oberoende observationer.",
    "Råvaror har bara en svag indikation (Djup dipp på fem dagar, t ≈ 2,2 på testhalvan, vald bland 4 strategier × 45 inställningar): få signaler och osäkert värde.",
]


def report() -> dict:
    w = window()
    lk = lock()
    ts = trades(w["start_ts"], until_ts=w["end_ts"] if lk else None, profile=LOCK_PROFILE if lk else None, selection="hindsight") if w["started"] else []   # samma tillgångar som köpkorten; låst test följer alltid profilen det låstes med
    eco = (strategies.table() or {}).get("economics") or {}
    by_cls, by_strat = {}, {}
    for cls in sorted({x["cls"] for x in ts}):
        sub = [x for x in ts if x["cls"] == cls]
        by_cls[cls] = {str(L): _agg(sub, L) for L in LEVS}
    for k in sorted({x["strategy"] for x in ts}):
        sub = [x for x in ts if x["strategy"] == k]
        by_strat[k] = {"name": strategies.STRATS[k]["name"], **{str(L): _agg(sub, L) for L in (1, 5)}}
    vs = []
    for k, v in by_cls.items():
        for key in {x["strategy"] for x in ts if x["cls"] == k}:
            sub = [x for x in ts if x["cls"] == k and x["strategy"] == key]
            ex = eco.get(f"{k}|{key}|5")
            ag = _agg(sub, 5)
            vs.append({"cls": k, "strategy": key, "name": strategies.STRATS[key]["name"], "live_n": ag["closed"], "live_mean": ag["mean"], "live_win": ag["win"],
                       "backtest_mean": ex["mean"] if ex else None, "backtest_win": ex["win"] if ex else None,
                       "signal_days": ag["days"], "enough": ag["closed"] >= 30 and ag["days"] >= 8})
    tot = {str(L): _agg(ts, L) for L in LEVS}
    notes = []
    if not w["started"]:
        notes.append(f"Testet startar {w['start']}.")
    elif not ts:
        notes.append("Inga köpsignaler hittills – det är normalt: strategierna är selektiva (index ca 3 signaler per marknad och år).")
    if ts and any(x["strategy"] == "manadsskifte" for x in ts) and tot["5"]["days"] < 8:
        notes.append(f"Alla affärer kommer från bara {tot['5']['days']} signaldagar – de flesta marknader rör sig likadant samma dag, så antalet oberoende observationer är {tot['5']['days']}, inte {tot['5']['signals']}. Månadsskifte kan i 3 veckor bara bli ett enda test.")
    if ts and tot["5"]["closed"] < 30:
        notes.append(f"Bara {tot['5']['closed']} avslutade affärer – för få för slutsatser (minst ca 30 behövs, och helst fler veckor).")
    return {"window": w, "lock": lk, "verdict": verdict(ts, lk, w) if lk else None, "nasdaq_hold": nasdaq_hold(w["start_ts"], w["end_ts"]) if w["started"] else None, "trades": ts, "total": tot, "by_class": by_cls, "by_strategy": by_strat, "vs_backtest": vs, "notes": notes, "known_issues": KNOWN_ISSUES,
            "by_weekday": {str(d): sum(1 for x in ts if x["weekday"] == d) for d in range(5)}}


YIELD = lambda *a, **k: None         # sätts av servern: tunga loopar pausar medan någon laddar sidan
HCACHE_SECS = 4 * 3600          # nya dagsstaplar kommer ca en gång per dygn och marknad: uppspelningen räknas om var 4:e timme (var timme tog minuter på en liten server)
_HCACHE: dict = {}
_HLOCK = threading.Lock()


_KLOCKS: dict = {}


def _hstore(key: tuple, val: tuple) -> None:
    """Lägger affärslistan i cachen och släpper andra profilers listor. Varje lista är 45–65 MB (27 000 affärer) – fyra profiler samtidigt (~200 MB) gjorde att gratis-Render
    (512 MB) fick slut på minne. Kvar: aktiv profil + den senast räknade andra profilen. Anropas med _HLOCK hållet."""
    _HCACHE.pop(key, None)
    _HCACHE[key] = val
    keep = {_ACTIVE_PROFILE()}
    for k in reversed(list(_HCACHE)):
        if k[1] not in keep:
            keep.add(k[1])                                    # senast insatta icke-aktiva profil
            break
    for k in [k for k in _HCACHE if k[1] not in keep]:
        del _HCACHE[k]


_ACTIVE_PROFILE = lambda: strategies.profile_name()


def _trades_cached(days: int, profile: str | None = None, selection: str = "expanding", compute: bool = True) -> list | None:
    """Uppspelningen kostar 8–60 CPU-s. En (gammal) cachad version lämnas ut direkt medan EN tråd räknar om (single-flight); utan cache väntar
    de andra på den som räknar i stället för att starta egna (annars staplas 6 kopior vid varje timskifte på en liten server).
    compute=False: räkna aldrig här (bevakningsloopen får inte blockeras av en uppspelning) – ge None om inget finns."""
    profile = profile or strategies.profile_name()
    key = (days, profile, selection)
    hour = int(time.time() // HCACHE_SECS)
    with _HLOCK:                                                       # bakgrundsjobbet och API-trådarna delar cachen
        hit = _HCACHE.get(key)
        klock = _KLOCKS.setdefault(key, threading.Lock())
    if hit is not None and hit[0] == hour:
        return hit[1]
    with _HLOCK:                                                       # ett kortare fönster är en delmängd av ett längre (verifierat identiskt): räkna inte om
        longer = [v for (d, p_, s_), v in _HCACHE.items() if p_ == profile and s_ == selection and d > days and v[0] == hour]
    if longer:
        cut = time.time() - days * 86400
        res = [x for x in max(longer, key=lambda v: len(v[1]))[1] if x["signal_ts"] >= cut]
        with _HLOCK:
            _hstore(key, (hour, res))
        return res
    if not compute:
        return hit[1] if hit else None
    if not klock.acquire(blocking=hit is None):                        # någon annan räknar redan: ge den gamla versionen direkt
        return hit[1]
    try:
        with _HLOCK:
            hit2 = _HCACHE.get(key)
        if hit2 is not None and hit2[0] == hour:                       # färdigräknad medan vi väntade på låset
            return hit2[1]
        res = trades(int(time.time()) - days * 86400, profile=profile, selection=selection)
        with _HLOCK:
            _hstore(key, (hour, res))
        return res
    finally:
        klock.release()


def history(days: int = 365, lev: int = 5, stake: float = 5000, max_open: int = 5) -> dict:
    """Uppspelad historik: alla köplägen de senaste `days` dagarna med vinster/förluster i kronor.
    Du kan inte ta 47 affärer samtidigt – därför tas högst `max_open` öppna åt gången (först till kvarn). OBS: strategierna valdes på den här datan
    (in-sample) – detta visar hur systemet beter sig, inte vad som kommer hända."""
    lev = min(LEVS, key=lambda x: abs(x - lev))
    days = int(max(7, min(days, 3650)))
    allt0 = _trades_cached(days)
    allt = [x for x in allt0 if x["state"] in ("stängd", "öppen")]
    taken, skipped, openx = [], 0, []
    for x in allt:                                                       # kapitalbegränsning: högst max_open samtidiga
        openx = [e for e in openx if e > x["signal_ts"]]
        if len(openx) >= max_open:
            skipped += 1
            continue
        openx.append(x.get("exit_ts") or (x["signal_ts"] + 10 * 86400))
        taken.append(x)
    closed = [x for x in taken if x["state"] == "stängd"]
    cfgp = load_config()["paper"]
    fee = 2 * max(stake * float(cfgp.get("fee_pct", 0.069)) / 100, float(cfgp.get("min_fee", 1.0)))    # courtage köp + sälj (samma som uppspelningen)
    pnl = lambda x: stake * x["ret"][lev] - fee
    curve, cum, peak, mdd = [], 0.0, 0.0, 0.0
    for x in sorted(closed, key=lambda x: x["exit_ts"]):
        cum += pnl(x)
        peak = max(peak, cum)
        mdd = min(mdd, cum - peak)
        curve.append({"ts": x["exit_ts"], "cum": cum})
    wins, losses = [pnl(x) for x in closed if pnl(x) > 0], [pnl(x) for x in closed if pnl(x) <= 0]
    months: dict = {}
    for x in closed:
        m = datetime.fromtimestamp(x["exit_ts"], timezone.utc).strftime("%Y-%m")
        d = months.setdefault(m, {"month": m, "n": 0, "wins": 0, "pnl": 0.0})
        d["n"] += 1
        d["wins"] += pnl(x) > 0
        d["pnl"] += pnl(x)
    def grp(keyf):
        out = {}
        for x in closed:
            d = out.setdefault(keyf(x), {"n": 0, "wins": 0, "pnl": 0.0})
            d["n"] += 1
            d["wins"] += pnl(x) > 0
            d["pnl"] += pnl(x)
        return out
    return {"days": days, "lev": lev, "stake": stake, "max_open": max_open, "in_sample": True, "fee_per_trade": fee,
            "note": "Uppspelning av vad systemets signaler hade gett – strategierna valdes på just den här historiken, så det är en bild av beteendet, inte ett löfte. "
                    f"Högst {max_open} affärer öppna samtidigt; {skipped} signaler hoppades över. Courtage ({fee:.0f} kr per affär, köp + sälj) är avdraget.",
            "kpi": {"trades": len(closed), "open": sum(1 for x in taken if x["state"] == "öppen"), "skipped": skipped, "pnl": float(sum(wins) + sum(losses)),
                    "win_rate": float(len(wins) / len(closed)) if closed else None, "avg_win": float(np.mean(wins)) if wins else None, "avg_loss": float(np.mean(losses)) if losses else None,
                    "profit_factor": float(sum(wins) / -sum(losses)) if losses and sum(losses) < 0 else None, "max_drawdown": float(mdd),
                    "best": float(max(wins)) if wins else None, "worst": float(min(losses)) if losses else None,
                    "stops": sum(1 for x in closed if x["reason"].startswith("stop")), "targets": sum(1 for x in closed if x["reason"].startswith("mål")), "timeouts": sum(1 for x in closed if x["reason"] == "tid")},
            "curve": curve, "months": [months[m] for m in sorted(months)],
            "by_class": grp(lambda x: x["cls"]), "by_strategy": grp(lambda x: x["strategy_name"]),
            "trades": [{"name": x["name"], "cls": x["cls"], "strategy_name": x["strategy_name"], "signal_ts": x["signal_ts"], "exit_ts": x.get("exit_ts"), "state": x["state"], "reason": x["reason"],
                        "bars": int(x["bars"]), "entry": x["entry"], "exit_px": x.get("exit_px"), "pnl": pnl(x), "ret": x["ret"][lev]} for x in taken[::-1][:300]]}


def time_to_target(cls: str, strategy_name: str, days: int = 1095, compute: bool = True) -> dict | None:
    """Hur många handelsdagar det brukat ta att nå målet (bara affärer som nådde målet) för just den här klassen/strategin."""
    allx = _trades_cached(days, compute=compute)
    if allx is None:
        return None
    closed = [x for x in allx if x["state"] == "stängd" and x["cls"] == cls and x["strategy_name"] == strategy_name]
    hits = sorted(x["bars"] for x in closed if str(x["reason"]).startswith("mål") and x.get("bars"))
    if len(hits) < 5:
        return None
    return {"median": float(np.median(hits)), "p75": float(np.quantile(hits, 0.75)), "n": len(hits), "of": len(closed), "hit_share": len(hits) / max(1, len(closed))}


def edge_for(cls: str, key: str, strategy_name: str, aid: str | None = None) -> dict | None:
    """Fördel mot slumpdagar för köpkort och notiser: den rättvisa mätningen på hela historiken (fair.py), annars beviskortets senaste."""
    from . import fair
    e = fair.lookup(cls, key, aid)
    if e:
        return {"excess": e["excess"], "ci": e["ci"], "n": e["n"], "confirmed": fair.confirmed(e)}
    e = cached_edge(cls, strategy_name)
    return {**e, "confirmed": e["ci"][0] > 0} if e else None


def cached_edge(cls: str, strategy_name: str) -> dict | None:
    """Överskott mot slumpköp för klass+strategi ur beviskortets cache (beräknas aldrig här – ska inte blockera en förfrågan)."""
    prof = strategies.profile_name()
    for k in sorted((k for k in _ECACHE if k[2] == prof), key=lambda k: -k[1])[:1]:         # senaste körningen för aktiv profil
        v = _ECACHE[k]
        for r in v.get("rows", []):
            if r["cls"] == cls and r["name"] == strategy_name:
                return {"excess": r["excess"], "ci": list(r["excess_ci"]), "p": r["p"], "n": r["n"], "control": r["control"], "holm": r["holm"]}
    sv = db.setting("edge_cache", None)
    if isinstance(sv, dict) and sv.get("profile") == prof and time.time() - sv.get("ts", 0) < 3 * 86400:     # efter omstart: senast sparade värden
        for r in sv.get("rows", []):
            if r["cls"] == cls and r["name"] == strategy_name:
                return {"excess": r["excess"], "ci": list(r["excess_ci"]), "p": r["p"], "n": r["n"], "control": r["control"], "holm": r["holm"]}
    return None


def track_record(cls: str, strategy_name: str, lev: int, days: int = 1095) -> dict | None:
    """Hur liknande lägen gått: samma klass och strategi, uppspelade över ~3 år med samma stop/mål/tid-regler och kostnader.
    Samma källa som Framåttestet, så siffrorna i köpkortet och i Framåttest alltid stämmer överens."""
    closed = [x for x in _trades_cached(days) if x["state"] == "stängd" and x["cls"] == cls and x["strategy_name"] == strategy_name]
    if len(closed) < 20:
        return None
    L = min(LEVS, key=lambda x: abs(x - lev))
    r = np.array([x["ret"][L] for x in closed])
    win, loss = r[r > 0].sum(), -r[r < 0].sum()
    ts = np.array([x["signal_ts"] for x in closed])
    span_w = max(1.0, (ts.max() - ts.min()) / 86400 / 7)
    yrs = {}
    for t, v in zip(ts, r):
        yrs.setdefault(datetime.fromtimestamp(int(t), timezone.utc).year, []).append(v)
    full = [np.mean(v) for v in yrs.values() if len(v) >= 10]
    reasons = [str(x["reason"]) for x in closed]
    return {"n": len(r), "lev": L, "win": float((r > 0).mean()), "mean": float(r.mean()), "median": float(np.median(r)), "pf": float(win / loss) if loss > 0 else None,
            "worst": float(r.min()), "p10": float(np.quantile(r, 0.10)), "per_week": float(len(r) / span_w), "from": datetime.fromtimestamp(int(ts.min()), timezone.utc).strftime("%Y-%m"),
            "years_pos": int(sum(1 for m in full if m > 0)), "years": len(full),
            "ended": {"mål": sum(1 for s in reasons if s.startswith("mål")) / len(r), "stop": sum(1 for s in reasons if s.startswith("stop")) / len(r), "tid": sum(1 for s in reasons if s == "tid") / len(r)},
            "edge": cached_edge(cls, strategy_name)}


_PC: dict = {"key": None, "val": None, "running": False, "err": None}
_PCLOCK = threading.Lock()


def profile_compare_bg() -> dict:
    """Profiljämförelsen tar minuter på en liten server: svara ALLTID direkt. Färdig (och högst en timme gammal) cache ges direkt; annars startas EN
    bakgrundsberäkning och sidan får {"pending": true} (eller förra versionen) och frågar igen om en stund."""
    from . import risk
    cap, rp = risk.sizing_inputs()
    key = (int(time.time() // HCACHE_SECS), cap, rp)
    with _PCLOCK:
        fresh = _PC["val"] is not None and _PC["key"] == key
        start = not fresh and not _PC["running"]
        if start:
            _PC["running"] = True
        val = _PC["val"]
    if start:
        def job():
            try:
                v = profile_compare()
                with _PCLOCK:
                    _PC.update(key=key, val=v, err=None)
            except Exception as e:  # noqa: BLE001
                with _PCLOCK:
                    _PC["err"] = f"{type(e).__name__}: {e}"
            finally:
                with _PCLOCK:
                    _PC["running"] = False
        threading.Thread(target=job, daemon=True, name="bg-profile-compare").start()
    if val is None:
        return {"current": strategies.profile_name(), "profiles": {}, "pending": True, "error": _PC["err"]}
    return {**val, "current": strategies.profile_name(), "pending": not fresh}


def profile_compare(days: int = 1095) -> dict:
    """Samma signaler under varje handelsprofil, uppspelade med samma kostnader: träff, snitt, profit factor och sämsta affär (x1)."""
    out = {}
    for name in strategies.PROFILES:
        _trades_cached(4000, name)                                                   # längsta fönstret först: kortare delas ur det (en beräkning i stället för tre)
        cl = [x for x in _trades_cached(days, name) if x["state"] == "stängd"]
        r = np.array([x["ret"][1] for x in cl])
        if len(r) < 20:
            continue
        rs = np.array([x["ret"][1] for x in cl if x["strategy"] == "bb_studs"])
        w, l = r[r > 0].sum(), -r[r < 0].sum()
        rp = replay(0, profile=name, days=4000, _cmp=False)                              # hela historiken (2018→): 3-årsperioden är för gynnsam
        out[name] = {"weekly": rp["weekly"], "year_pct": rp["kpi"]["pnl_pct"] / max(1.0, (time.time() - (rp["first_ts"] or time.time())) / 86400 / 365) if rp["kpi"]["pnl_pct"] is not None else None, "year_win": rp["kpi"]["win"], "mdd_pct": rp["kpi"]["max_drawdown"] / rp["capital"] * 100 if rp["capital"] else None, "n": len(r), "win": float((r > 0).mean()), "win_studs": float((rs > 0).mean()) if len(rs) >= 20 else None, "mean_studs": float(rs.mean()) if len(rs) >= 20 else None, "n_studs": len(rs), "mean": float(r.mean()), "pf": float(w / l) if l > 0 else None, "worst": float(r.min()), "text": strategies.PROFILE_TEXT[name]}
    return {"current": strategies.profile_name(), "profiles": out}


def weekly_stats(closed: list[dict], first_ts, now: float | None = None, capital: float | None = None) -> dict | None:
    """Resultat per vecka (avslutsvecka, veckor utan affär räknas som 0) – det som betyder något när man handlar dag/vecka."""
    if not closed or not first_ts:
        return None
    now = now or time.time()
    wk = lambda t: int((t + 3 * 86400) // (7 * 86400))      # måndag–söndag (epok 1970-01-01 var en torsdag)
    w0, w1 = wk(first_ts), wk(now) - 1                       # den pågående veckan är inte klar och räknas inte
    w1 = max(w1, w0)
    pnl = np.zeros(max(1, w1 - w0 + 1))
    n = np.zeros(len(pnl))
    for x in closed:
        wi = wk(x["exit_ts"])
        if wi > w1:                                          # avslutad i den pågående veckan: räknas när veckan är klar (inte in i sista färdiga veckan)
            continue
        i = max(0, wi - w0)
        pnl[i] += x["pnl"]
        n[i] += 1
    out = {"weeks": int(len(pnl)), "green": float((pnl > 0).mean()), "red": float((pnl < 0).mean()), "flat": float((pnl == 0).mean()), "avg": float(pnl.mean()), "median": float(np.median(pnl)),
           "worst": float(pnl.min()), "best": float(pnl.max()), "trades_per_week": float(n.mean()), "worst4": float(np.convolve(pnl, np.ones(4), "valid").min()) if len(pnl) >= 4 else None,
           "sharpe": float(pnl.mean() / pnl.std(ddof=1) * np.sqrt(52)) if len(pnl) >= 20 and pnl.std(ddof=1) > 0 else None}
    if len(pnl) >= 40:                                   # 95 % konfidensintervall för snittet per vecka (blockbootstrap, 4 veckor): säger om snittet går att skilja från 0
        from . import stats as _st
        ci = _st.bootstrap_ci(pnl, block=4, n_boot=2000)
        if ci:
            out["avg_ci"] = [float(ci[0]), float(ci[1])]
        d1, d22 = _st.deflated_sharpe(pnl, 1), _st.deflated_sharpe(pnl, 22)     # sannolikhet att sann veckovinst > 0: utan och med avdrag för att 22 strategier prövats (Bailey–López de Prado)
        if d1 and d22:
            out["dsr"] = {"prob_single": d1["prob"], "prob_after_22_trials": d22["prob"], "skew": d22["skew"], "kurt": d22["kurt"]}
    if capital and len(pnl) >= 40:                       # Monte Carlo: slumpa fram nya kvartal/halvår ur de faktiska veckorna (block om 4 veckor)
        from . import stats
        out["mc"] = {str(h): stats.drawdown_mc(pnl / capital, h, 1.0, n_paths=3000, ruin=0.2, block=4) for h in (4, 13, 26)}
    return out


def by_year(closed: list[dict]) -> list[dict]:
    out: dict = {}
    for x in closed:
        d = out.setdefault(datetime.fromtimestamp(int(x["exit_ts"]), timezone.utc).year, {"year": 0, "n": 0, "pnl": 0.0})
        d["n"] += 1
        d["pnl"] += x["pnl"]
    return [{**v, "year": y} for y, v in sorted(out.items())]


def replay(since_ts: int, max_positions: int | None = None, profile: str | None = None, days: int = 1095, ranked: bool = True, selection: str = "expanding", _cmp: bool = True, _seed: int | None = None) -> dict:
    """Köpkorten uppspelade sedan `since_ts`: samma strategier/profil, samma hävstångstak (risk.LEV_CAP), insats så att förlust vid stop ≈ din risk per affär,
    och samma platsregler som köpnotiserna (max samtidiga positioner och total öppen risk, först till kvarn i tid). Allt i kronor på ditt kapital."""
    from . import risk
    prof = risk.profile()
    cap, rpct = risk.sizing_inputs()
    risk_kr = cap * rpct / 100
    maxp = max_positions or int(prof["max_positions"])
    max_risk = float(prof["max_open_risk"])
    ts_all = [x for x in _trades_cached(days, profile, selection) if x["signal_ts"] >= since_ts and x["state"] in ("stängd", "öppen")]
    cfgp = load_config()["paper"]
    fee_pct, min_fee = float(cfgp.get("fee_pct", 0.069)), float(cfgp.get("min_fee", 1.0))
    fee_of = lambda stake: max(stake * fee_pct / 100, min_fee)             # courtage per sida på köpbeloppet
    taken, skipped, live = [], {"platser": 0, "risk": 0, "exponering": 0}, []
    max_exp = float(prof.get("max_leveraged_exposure") or 0)
    if _seed is not None:                                               # kontroll: slumpad turordning bland samma dags signaler (hur mycket beror resultatet på prioriteringen?)
        rg = np.random.default_rng(_seed)
        ts_all.sort(key=lambda x: (x["signal_ts"] // 86400, rg.random()))
    elif ranked:                                                        # samma dag: mest volatila först (samma prioritet som köpnotiserna)
        ts_all.sort(key=lambda x: (x["signal_ts"] // 86400, -x["atr_pct"]))
    for i_, x in enumerate(ts_all):
        if i_ % 150 == 0:
            YIELD()
        live = [t_ for t_ in live if t_[0] > x["signal_ts"]]
        if any(t_[3] == x["asset_id"] for t_ in live):                         # redan öppen i samma tillgång (köpnotiserna visar bara en)
            skipped["samma tillgång"] = skipped.get("samma tillgång", 0) + 1
            continue
        cap_l = min(risk.LEV_CAP.get(x["cls"], 2), int(prof["max_leverage"]))
        mlp = float(prof.get("max_loss_pct_of_stake") or 100) / 100
        cands = [v for v in LEVS if v <= cap_l and v * x["stop_atr"] * x["atr_pct"] / 100 <= mlp] or [1]      # samma regel som köpnotiserna: förlust vid stop får inte vara för stor andel av insatsen
        L = max(cands)
        stop_loss = L * x["stop_atr"] * x["atr_pct"] / 100                     # förlust vid stop som andel av insatsen (utan gap)
        spr = (float(cfgp.get("lev_spread_pct", 0.3)) if L > 1 else float(cfgp.get("spread_pct", 0.1))) + 2 * float(cfgp.get("slippage_pct", 0.05))     # som köpkortet: spread/slip ingår i förlusten vid stop
        stake = risk.stake_for(risk_kr, max(2.0, stop_loss * 100 + spr), L, prof, fees=(fee_pct, min_fee))     # samma storleksregel som köpnotiserna (avrundar nedåt, respekterar exponeringstaket)
        if len(live) >= maxp:
            skipped["platser"] += 1
            continue
        if sum(t_[1] for t_ in live) + risk_kr > max_risk + 1e-9:
            skipped["risk"] += 1
            continue
        if max_exp and sum(t_[2] for t_ in live) + stake * L > max_exp + 1e-9:
            skipped["exponering"] += 1
            continue
        live.append((x.get("exit_ts") or (x["signal_ts"] + max(1, int(x["hold"])) * 86400 * 1.5), risk_kr, stake * L, x["asset_id"]))
        fee = 2 * fee_of(stake)                                                 # köp + sälj
        taken.append({**x, "lev_used": L, "stake": stake, "fee": fee, "pnl": stake * x["ret"][L] - fee})
    closed = [x for x in taken if x["state"] == "stängd"]
    curve, cum, peak, mdd = [], 0.0, 0.0, 0.0
    for x in sorted(closed, key=lambda x: x["exit_ts"]):
        cum += x["pnl"]
        peak = max(peak, cum)
        mdd = min(mdd, cum - peak)
        curve.append({"ts": x["exit_ts"], "cum": cum})
    w = [x["pnl"] for x in closed if x["pnl"] > 0]
    l = [x["pnl"] for x in closed if x["pnl"] <= 0]
    open_ = [x for x in taken if x["state"] == "öppen"]
    years = by_year(closed)
    first = min((x["signal_ts"] for x in taken), default=None)
    wstat = weekly_stats(closed, first, capital=cap)
    sens = None
    if closed:                                                          # hur känsligt är resultatet för dyrare handel? (samma affärer, extra kostnad per affär)
        tot = float(sum(x["pnl"] for x in closed))
        scen = [("Courtage 0,25 % per sida", lambda x: 2 * max(x["stake"] * 0.0025, 1.0) - x["fee"]), ("Courtage minst 39 kr per sida", lambda x: 2 * max(x["stake"] * 0.0025, 39.0) - x["fee"]),
                ("Extra spread 0,5 % per affär", lambda x: x["stake"] * 0.005), ("Extra spread 1 % per affär", lambda x: x["stake"] * 0.01)]
        sens = [{"label": lab, "pnl": tot - float(sum(f(x) for x in closed))} for lab, f in scen]
        if tot > 0:
            sens.append({"label": "Brytpunkt: extra kostnad per affär som tar bort all vinst", "per_trade": tot / len(closed)})
    span = (max(x.get("exit_ts") or x["signal_ts"] for x in taken) - first) / 86400 if taken else 0
    expo = sum(x["stake"] * x["lev_used"] * max(1.0, ((x.get("exit_ts") or x["signal_ts"]) - x["signal_ts"]) / 86400) for x in taken) / span if span >= 14 else None
    hold = nasdaq_hold(first, None, expo) if first else None
    hind = None
    if _cmp and selection == "expanding":
        try:
            hind = replay(since_ts, max_positions, profile, days, ranked, "hindsight", _cmp=False)["kpi"]["pnl"]
        except Exception:                                               # noqa: BLE001 – jämförelsen är bara en kontroll
            hind = None
    omc = None
    if _cmp and selection == "expanding" and _seed is None and len(closed) >= 20:
        try:                                                            # 24 körningar med slumpad turordning samma dag: spridningen visar hur mycket som är tur i prioriteringen
            rs = [replay(since_ts, max_positions, profile, days, ranked, selection, _cmp=False, _seed=sd)["kpi"] for sd in range(24)]
            pn = np.array([q["pnl"] for q in rs], float)
            omc = {"runs": len(rs), "p05": float(np.percentile(pn, 5)), "median": float(np.median(pn)), "p95": float(np.percentile(pn, 95)), "share_positive": float((pn > 0).mean()),
                   "mdd_median": float(np.median([q["max_drawdown"] for q in rs]))}
        except Exception:                                               # noqa: BLE001 – kontrollen är extra
            omc = None
    return {"since_ts": since_ts, "selection": selection, "hindsight_pnl": hind, "order_mc": omc, "cost_sensitivity": sens, "nasdaq_hold": hold, "fees_total": float(sum(x["fee"] for x in closed)), "first_ts": first, "years": years, "weekly": wstat, "capital": cap, "risk_kr": risk_kr, "max_positions": maxp, "max_open_risk": max_risk, "skipped": skipped, "profile": profile or strategies.profile_name(),
            "kpi": {"signals": len(ts_all), "taken": len(taken), "closed": len(closed), "open": len(open_), "pnl": float(sum(w) + sum(l)), "pnl_pct": float((sum(w) + sum(l)) / cap * 100) if cap else None,
                    "open_pnl": float(sum(x["pnl"] for x in open_)), "win": float(len(w) / len(closed)) if closed else None, "avg_win": float(np.mean(w)) if w else None, "avg_loss": float(np.mean(l)) if l else None,
                    "max_drawdown": float(mdd), "stops": sum(1 for x in closed if str(x["reason"]).startswith("stop")), "targets": sum(1 for x in closed if str(x["reason"]).startswith("mål")),
                    "timeouts": sum(1 for x in closed if x["reason"] == "tid")},
            "curve": curve, "trades": [{"name": x["name"], "cls": x["cls"], "strategy_name": x["strategy_name"], "signal_ts": x["signal_ts"], "exit_ts": x.get("exit_ts"), "state": x["state"],
                                        "reason": x["reason"], "bars": int(x["bars"]), "lev": x["lev_used"], "stake": x["stake"], "pnl": x["pnl"], "entry": x["entry"], "exit_px": x.get("exit_px"),
                                        "hold": x["hold"]} for x in taken[::-1][:400]]}


_ECACHE: dict = {}


def _control_returns(aid: str, alt: dict, cfg: dict):
    """Slumpköp-kontroll: samma tillgång, samma utgång, samma trendläge och samma köpkurs (fair.day_returns), x1 efter kostnader. Ger (tidsstämplar, avkastning)."""
    rows = db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts", (aid,))
    rows, _ = consistent_suffix(rows, "1d")
    if len(rows) < 300:
        return None
    a = strategies.arrays(rows)
    n = len(a["c"])
    from . import fair
    E = np.arange(252, n - alt["hold"] - 1)
    E = E[np.isfinite(a["atr"][E]) & (a["o"][E + 1] > 0)]
    if alt["strategy"] in fair.NEEDS_TREND:
        E = E[a["c"][E] > a["sma200"][E]]
    if len(E) < 20:
        return None
    return a["ts"][E].astype(np.int64), fair.day_returns(a, alt, cfg, E)


def evidence_report(days: int = 4000) -> dict:
    """Matematisk bevisprövning av systemets historiska affärer (underliggande avkastning, x1, efter kostnader).
    Viktigt: ett test mot noll säger ingenting när marknaden driver uppåt (även slumpmässiga köp har snitt över noll i aktier).
    Därför mäts ÖVERSKOTTET mot slumpköp: samma tillgång, samma utgång (stop/mål/tid), samma trendläge och köp till den kurs man kan få. Inte per kalenderår: det gynnar dippar (se fair.py).
    - Per klass+strategi: snitt, överskott mot slump, 95 %-intervall och p-värde (klusterrobust per månad, inget golv), Holm över ALLA grupper.
    - Per tillgång+strategi: bara hur många som klarar korrigering (urval per tillgång är mest brus).
    - Dagsnivå: affärer samma dag medelvärdesbildas, eftersom de är korrelerade.
    Allt är in-sample (strategierna valdes på samma data) – visar styrkan i indikationen, inte en framtida vinst."""
    from . import stats
    key = (days, int(time.time() // HCACHE_SECS), strategies.profile_name())
    if key in _ECACHE:
        return _ECACHE[key]
    with _EVLOCK:                                                         # en beräkning åt gången: två samtidiga kostade ~110 MB var och minuter av CPU
        if key in _ECACHE:
            return _ECACHE[key]
        return _evidence_report(days, key)


_EVLOCK = threading.Lock()


def _evidence_report(days: int, key: tuple) -> dict:
    from . import stats
    cfg = load_config()["paper"]
    tr = [x for x in _trades_cached(days) if x["state"] == "stängd"]
    from . import fair
    # kontroll per (tillgång, strategi): medel av slumpdagar i samma trendläge
    ctrl: dict = {}
    alts = {(c, a["strategy"]): a for c in strategies.CLASS_STRATS for a in _class_alts(c, None)}
    for x in tr:
        k = (x["asset_id"], x["strategy"])
        if k in ctrl:
            continue
        al = alts.get((x["cls"], x["strategy"]))
        cr = _control_returns(x["asset_id"], {**al, "stop_atr": x["stop_atr"], "target_atr": x["target_atr"], "hold": x["hold"]}, cfg) if al else None
        if cr is None:
            ctrl[k] = None
            continue
        ctrl[k] = float(cr[1].mean())
    by_c: dict = {}
    by_a: dict = {}
    by_day: dict = {}
    for x in tr:
        c = ctrl.get((x["asset_id"], x["strategy"]))
        if c is None:
            continue
        r1 = x["ret"][1] if x["strategy"] in fair.CALENDAR else (1 + x["ret"][1]) / (1 + (x.get("next_open_slip") or 0.0)) - 1        # köp på nästa öppning
        ex = r1 - c
        mon = int(x["signal_ts"] // (30 * 86400))
        rec = (r1, ex, mon, c)
        by_c.setdefault((x["cls"], x["strategy"]), []).append(rec)
        by_a.setdefault((x["asset_id"], x["strategy"]), []).append(rec)
        by_day.setdefault(x["signal_ts"] // 86400, []).append(rec)
    rows = []
    for (cls, k), v in by_c.items():
        if len(v) < 15:
            continue
        r = np.array([t[0] for t in v]); ex = np.array([t[1] for t in v]); mo = [t[2] for t in v]
        cp = stats.cluster_p(ex, mo)
        if not cp:
            continue
        win = int((r > 0).sum())
        rows.append({"cls": cls, "strategy": k, "name": strategies.STRATS[k]["name"], "n": len(r), "mean": float(r.mean()), "mean_ci": stats.bootstrap_ci(r, n_boot=1500, block=5),
                     "win": win / len(r), "win_ci": stats.wilson(win, len(r)), "control": float(np.mean([t[3] for t in v])), "excess": cp["mean"], "excess_ci": cp["ci"], "p": cp["p"]})
    pa = []
    for k, v in by_a.items():
        if len(v) >= 15:
            cp = stats.cluster_p([t[1] for t in v], [t[2] for t in v])
            if cp:
                pa.append(cp["p"])
    allp = [r["p"] for r in rows] + pa
    hh = stats.holm(allp) if allp else []
    for i, r in enumerate(rows):
        r["holm"] = bool(hh[i])
        low = (r["excess_ci"] or (None, None))[0]
        r["verdict"] = "klarar korrigering" if r["holm"] else ("indikation" if (r["p"] or 1) < 0.05 and low is not None and low > 0 else ("svag indikation" if (r["p"] or 1) < 0.05 else "inget bevisat"))
    n_pa = len(pa)
    dm = [float(np.mean([t[1] for t in v])) for v in by_day.values()]
    dg = [int(next(iter(v))[2]) for v in by_day.values()]
    ev_day = stats.evidence(dm, n_trials=len(strategies.STRATS) * 45, block=5, groups=dg, label="överskottet mot slumpköp") if len(dm) >= 10 else None
    n_tr = sum(len(v) for v in by_c.values())
    out = {"rows": sorted(rows, key=lambda r: r["p"] if r["p"] is not None else 1), "n_trades": n_tr, "signal_days": len(by_day), "day_level": ev_day, "measure": "excess_vs_random",
           "per_asset": {"groups": n_pa, "p05": sum(1 for p in pa if p < 0.05), "expected_by_chance": round(n_pa * 0.05, 1), "holm": int(sum(hh[len(rows):])) if hh else 0},
           "note": "Överskott = affärens avkastning minus snittet av slumpköp (samma tillgång, samma utgång, samma trendläge). In-sample: strategierna valdes på samma historik. Överlevnadsbias i aktier. Räkna med sämre framåt."}
    if len(_ECACHE) > 6:
        _ECACHE.clear()
    _ECACHE[key] = out
    try:                                                                  # spara de fyra raderna så att köpnotisens förbehåll finns även direkt efter en omstart
        keep = {"profile": strategies.profile_name(), "ts": int(time.time()), "rows": [{k: r[k] for k in ("cls", "name", "excess", "excess_ci", "p", "n", "control", "holm")} for r in out["rows"]]}
        db.set_setting("edge_cache", keep)
    except Exception:                                                     # noqa: BLE001 – bara en bekvämlighet
        pass
    return out
