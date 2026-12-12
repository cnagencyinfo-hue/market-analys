"""Efterhandsanalys av varje köpläge: (1) samma signal testad med olika köp (ingång och utgång), (2) vad charten faktiskt gjorde och vad som skilde läget från det vanliga.

Allt är BESKRIVNING av det som hänt (OBSERVERAT) – aldrig ett påstående om orsak eller om vad någon aktör ville. Siffrorna är på underliggande tillgång och i daglig-nollställda produkter
(x3/x5/x10), före spread och courtage. Varianterna är tänkta att visa HUR KÄNSLIG affären är för hur man köper och går ur – inte att välja vinnaren i efterhand
(med ett fåtal affärer är den bästa varianten mest tur; en slutsats kräver minst 30 oberoende affärer, se 'enough')."""
from __future__ import annotations

import numpy as np

from . import db, memory, strategies
from .marketdata import consistent_suffix

ENTRIES = (("close", "Signaldagens stängning"), ("open1", "Nästa dags öppning"), ("close1", "Dagen efter, stängning"))
EXITS = ((None, "Systemets plan"), ((1.0, 2.0, 5), "Tajtare: stop 1 / mål 2 ATR / 5 d"), ((2.0, 4.0, 7), "Bredare: stop 2 / mål 4 ATR / 7 d"),
         ((99.0, 99.0, 3), "Bara tid: 3 dagar"), ((99.0, 99.0, 7), "Bara tid: 7 dagar"))
LEVS = (1, 3, 5, 10)


def _bars(aid: str) -> list[dict]:
    rows = db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts", (aid,))
    rows, _ = consistent_suffix(rows, "1d")
    return rows


def _run(rows: list[dict], e: int, ent: str, ex, atr: float, plan: tuple) -> dict | None:
    """En variant. Ingång/utgång som i memory.resolve (stop före mål samma dag, gap fyller vid öppning). Obestämd => 'pågår' värderad på senaste stängning."""
    stop_atr, tgt_atr, hold = ex or plan
    if ent == "close":
        entry, start = rows[e]["c"], e + 1
    elif ent == "open1":
        if e + 1 >= len(rows):
            return None
        entry, start = rows[e + 1]["o"], e + 1
    else:
        if e + 1 >= len(rows):
            return None
        entry, start = rows[e + 1]["c"], e + 2
    bars = rows[start:]
    if not bars:
        return None
    r = memory.resolve(bars, entry, entry - stop_atr * atr, entry + tgt_atr * atr, int(hold))
    if r:
        lr = memory.lev_returns(r["path"], LEVS)
        return {"state": r["state"], "days": r["days"], "ret": r["exit_price"] / entry - 1, "lev": lr, "entry_price": entry}
    path, prev = [], entry
    for b in bars[:int(hold)]:
        path.append(b["c"] / prev - 1)
        prev = b["c"]
    lr = memory.lev_returns(path, LEVS)
    return {"state": "pågår", "days": len(path), "ret": prev / entry - 1, "lev": lr, "entry_price": entry}


def variants(rows: list[dict], e: int, atr: float, plan: tuple) -> list[dict]:
    out = []
    for ent, en_l in ENTRIES:
        for ex, ex_l in EXITS:
            v = _run(rows, e, ent, ex, atr, plan)
            if v:
                out.append({"entry_key": ent, "entry": en_l, "exit_key": ex_l, "exit": ex_l, **v})
    return out


def _benchmark_ret(t0: int, t1: int) -> tuple[str, float] | None:
    for bid, name in (("sp500", "S&P 500"), ("xgspc", "S&P 500")):
        r = db.q("SELECT ts,c FROM bars WHERE asset_id=? AND tf='1d' AND ts BETWEEN ? AND ? ORDER BY ts", (bid, t0 - 5 * 86400, t1 + 86400))
        a = [x for x in r if x["ts"] <= t0 + 43200]
        b = [x for x in r if x["ts"] <= t1 + 43200]
        if a and b:
            return name, b[-1]["c"] / a[-1]["c"] - 1
    return None


def _pct_lines(rows: list[dict], e: int) -> list[str]:
    """Vilka chartegenskaper var ovanliga vid signalen jämfört med tillgångens egen historik fram till dess (ingen framtid)."""
    try:
        a = strategies.arrays(rows[:e + 1])
        fs = memory.features_series(a, strategies._prep(a))
    except Exception:  # noqa: BLE001
        return []
    out = []
    for k in memory.FEATURES:
        s = fs[k][:e + 1]
        v = s[e]
        hist = s[:e][np.isfinite(s[:e])]
        if not np.isfinite(v) or len(hist) < 250 or len(np.unique(np.round(hist, 4))) < 12:
            continue                                                                        # ja/nej- och heltalsegenskaper (Heikin Ashi-serier m.fl.) går inte att rangordna meningsfullt
        pr = float((hist < v).mean())
        if pr <= 0.08 or pr >= 0.92:
            out.append(f"{memory.FLABEL[k]} var {v:.2f} – {'lägre' if pr <= 0.5 else 'högre'} än {max(pr, 1 - pr) * 100:.0f} % av tidigare dagar")
    return out[:5]


def signal(aid: str, signal_ts: int, strategy: str | None = None, stop_atr: float = 2.0, target_atr: float = 3.0, hold: int = 7, plan_abs: tuple | None = None) -> dict | None:
    rows = _bars(aid)
    idx = [i for i, r in enumerate(rows) if r["ts"] == signal_ts]
    if not idx:
        return None
    e = idx[0]
    a = strategies.arrays(rows)
    atr = float(a["atr"][e])
    if not np.isfinite(atr) or atr <= 0:
        return None
    entry = rows[e]["c"]
    if plan_abs:                                                                   # (ingång, stop, mål) i kurs: räkna om till ATR-multiplar
        stop_atr, target_atr = (plan_abs[0] - plan_abs[1]) / atr, (plan_abs[2] - plan_abs[0]) / atr
    vs = variants(rows, e, atr, (stop_atr, target_atr, hold))
    base = next((v for v in vs if v["entry_key"] == "close" and v["exit_key"] == EXITS[0][1]), None)
    after = rows[e + 1:e + 1 + (base["days"] if base else hold)]
    lines = []
    if strategy in strategies.STRATS:
        lines.append(f"OBSERVERAT: signalen kom från ”{strategies.STRATS[strategy]['name']}”: {strategies.STRATS[strategy]['rule']}")
    if after:
        hi = max(b["h"] for b in after)
        lo = min(b["l"] for b in after)
        d_hi = 1 + max(range(len(after)), key=lambda j: after[j]["h"])
        d_lo = 1 + min(range(len(after)), key=lambda j: after[j]["l"])
        lines.append(f"OBSERVERAT: högsta punkt +{(hi - entry) / atr:.1f} ATR (dag {d_hi}), lägsta −{(entry - lo) / atr:.1f} ATR (dag {d_lo}) jämfört med ingången – en ATR är en normal dagsrörelse.")
        gap = (after[0]["o"] - entry) / atr
        if abs(gap) >= 0.3:
            lines.append(f"OBSERVERAT: första dagen öppnade {abs(gap):.1f} ATR {'över' if gap > 0 else 'under'} signaldagens stängning (gap) – det går inte att köpa till signalkursen.")
        mv = np.mean([abs(b["c"] / p - 1) for b, p in zip(after, [rows[e]["c"]] + [x["c"] for x in after[:-1]])])
        norm = atr / entry
        lines.append(f"OBSERVERAT: dagsrörelserna var i snitt {mv / norm:.1f}× en normal dag ({'oroligare' if mv / norm > 1.25 else 'lugnare' if mv / norm < 0.75 else 'normalt'}).")
        bm = _benchmark_ret(rows[e]["ts"], after[-1]["ts"])
        move = after[-1]["c"] / entry - 1
        if bm:
            same = (bm[1] > 0) == (move > 0) and abs(bm[1]) >= 0.4 * abs(move)
            lines.append(f"OBSERVERAT: tillgången rörde sig {move * 100:+.1f} % medan {bm[0]} rörde sig {bm[1] * 100:+.1f} % under samma dagar – {'följde marknaden' if same else 'gick sin egen väg'}.")
    pl = _pct_lines(rows, e)
    if pl:
        lines.append("OBSERVERAT: ovanligt vid signalen: " + "; ".join(pl) + ".")
    if vs:
        rets = [v["ret"] for v in vs if v["state"] != "pågår"]
        if rets:
            lines.append(f"OBSERVERAT: samma signal med olika köp (ingång/utgång) gav {min(rets) * 100:+.1f} % till {max(rets) * 100:+.1f} % på tillgången – spridningen visar hur känslig affären var för hur man köper.")
    lines.append("Detta beskriver vad som hände. Det bevisar inte varför, och en enskild affär säger lite – titta på många.")
    return {"asset_id": aid, "signal_ts": signal_ts, "variants": vs, "lines": lines, "atr_pct": atr / entry * 100}


def window_report(trades: list[dict]) -> dict:
    """Alla signaler i testfönstret: per signal förklaring + varianter, och en sammanfattning per variant. Få affärer ⇒ ingen vinnare får utses (enough=False)."""
    sigs, agg = [], {}
    for t in trades:
        if t.get("state") == "ny":
            continue
        s = signal(t["asset_id"], t["signal_ts"], t.get("strategy"), t.get("stop_atr", 2.0), t.get("target_atr", 3.0), t.get("hold", 7))
        if not s:
            continue
        sigs.append({"asset_id": t["asset_id"], "name": t["name"], "strategy_name": t.get("strategy_name"), "signal_ts": t["signal_ts"], "lines": s["lines"], "variants": s["variants"]})
        for v in s["variants"]:
            k = (v["entry"], v["exit"])
            if v["state"] != "pågår":
                agg.setdefault(k, []).append(v)
    rows = []
    for (en, ex), v in agg.items():
        r = np.array([x["ret"] for x in v])
        l5 = np.array([x["lev"]["5"] for x in v])
        rows.append({"entry": en, "exit": ex, "n": len(v), "win": float((r > 0).mean()), "mean": float(r.mean()), "mean_x5": float(l5.mean()), "worst_x5": float(l5.min())})
    rows.sort(key=lambda x: (-x["mean_x5"]))
    n_ind = len({t["signal_ts"] // 86400 for t in trades})
    return {"signals": sigs, "variant_summary": rows, "independent_days": n_ind, "enough": len(trades) >= 30 and n_ind >= 8,
            "note": ("För få oberoende signaldagar för att utse en bästa variant – tabellen visar bara hur känslig utfallet är för hur man köper. " if not (len(trades) >= 30 and n_ind >= 8) else "")
                    + "Före spread och courtage. Affärer samma dag rör sig tillsammans, så antalet affärer överdriver antalet oberoende observationer."}
