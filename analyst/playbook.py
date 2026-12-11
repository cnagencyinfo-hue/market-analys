"""Spelbok för hävstångsaffärer: miljontals historiska scenarier över ALL tillgänglig historik.

För varje marknad och varje måndag (entry på stängning) simuleras alla kombinationer av
  stop-avstånd (0,75–2 ATR) × mål (0,5–3 ATR) × max hålltid (3/5/10/20 dagar) × hävstång (x1–x15).
Utgångar är gapmedvetna (öppnar marknaden förbi stop/mål fylls på öppningskursen), stop går före mål samma dag, och produkten är
dagligen ombalanserad (kedjad avkastning) med spread, slippage, finansiering och avgift. Allt räknas per tillgångsklass
(råvaror / index / aktier) och regim (alla dagar / upptrend över 200-dagarssnitt).

Ärlighet: med ~100 inställningar per klass kommer några se bra ut av ren tur. Därför väljs inställning på första 60 % av tiden
(urval) och redovisas på sista 40 % (test) – och resultatet visas oavsett om det blev plus eller minus. Aggregeringen sker per månad så att
överlappande affärer och marknadsövergripande händelser inte ger falsk säkerhet.
"""
from __future__ import annotations

import time

import numpy as np
import pandas as pd

from . import db
from .config import load_config
from .marketdata import consistent_suffix

STOPS = (0.75, 1.0, 1.5, 2.0)
TARGETS = (0.5, 0.75, 1.0, 1.5, 2.0, 3.0)
HOLDS = (3, 5, 10, 20)
LEVS = (1, 2, 3, 5, 7, 10, 15)
COMBOS = [(s, t, h) for s in STOPS for t in TARGETS for h in HOLDS]
REGIMES = ("alla", "upptrend")
MIN_BARS = 600
N_MONTHS = 12 * 80                      # månader sedan 1960
MIN_N_IS, MIN_MONTHS_IS = 150, 48


def asset_class(grp: str) -> str:
    return "råvaror" if grp == "Råvaror" else "index" if grp == "Index" else "aktier"


def month_index(ts: np.ndarray) -> np.ndarray:
    d = pd.to_datetime(ts, unit="s")
    return ((d.year - 1960) * 12 + d.month - 1).values.astype(int)


def load_asset(aid: str) -> dict | None:
    rows = db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts", (aid,))
    rows, _ = consistent_suffix(rows, "1d")
    if len(rows) < MIN_BARS:
        return None
    ts = np.array([r["ts"] for r in rows], dtype=np.int64)
    keep = np.r_[True, np.diff(ts) > 0]
    a = {k: np.array([r[k] for r in rows], dtype=float)[keep] for k in ("o", "h", "l", "c")}
    a["ts"] = ts[keep]
    c = a["c"]
    prev = np.r_[c[0], c[:-1]]
    tr = np.maximum.reduce([a["h"] - a["l"], np.abs(a["h"] - prev), np.abs(a["l"] - prev)])
    a["atr"] = pd.Series(tr).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean().values
    a["sma200"] = pd.Series(c).rolling(200).mean().values
    r = np.r_[0.0, c[1:] / c[:-1] - 1]
    a["r"] = np.where(np.abs(r) > 0.35, 0.0, r)                      # dataglapp/kontraktsrullning
    return a


def exits(a: dict, E: np.ndarray, s: float, t: float, H: int):
    """Utgångsdag (1..H) och utgångspris för alla entries E (vektoriserat). Stop före mål; gap fylls på öppning."""
    o, h, l, c, atr = a["o"], a["h"], a["l"], a["c"], a["atr"]
    stop, tgt = c[E] - s * atr[E], c[E] + t * atr[E]
    done = np.zeros(len(E), bool)
    kx = np.full(len(E), H)
    px = c[E + H].copy()
    for k in range(1, H + 1):
        i = E + k
        op, lo, hi = o[i], l[i], h[i]
        free = ~done
        g_dn = free & (op <= stop)
        g_up = free & ~g_dn & (op >= tgt)
        h_s = free & ~g_dn & ~g_up & (lo <= stop)
        h_t = free & ~g_dn & ~g_up & ~h_s & (hi >= tgt)
        for m, price in ((g_dn, op), (g_up, op), (h_s, stop), (h_t, tgt)):
            kx[m] = k
            px[m] = price[m]
        done |= g_dn | g_up | h_s | h_t
    return kx, px


def lev_tables(a: dict) -> dict[int, np.ndarray]:
    out = {}
    for L in LEVS:
        x = 1 + L * a["r"]
        out[L] = np.cumsum(np.where(x > 1e-9, np.log(np.maximum(x, 1e-9)), -50.0))      # daglig kedjad avkastning; död produkt => ca 0
    return out


def product_returns(a: dict, cs: np.ndarray, L: int, E: np.ndarray, kx: np.ndarray, px: np.ndarray, cfg: dict) -> np.ndarray:
    c = a["c"]
    last = E + kx - 1
    val = np.exp(cs[last] - cs[E]) * np.maximum(0.0, 1 + L * (px / c[last] - 1))
    rt = ((cfg["lev_spread_pct"] if L > 1 else cfg["spread_pct"]) + 2 * cfg["slippage_pct"]) / 100
    days = (a["ts"][E + kx] - a["ts"][E]) / 86400.0
    fin = ((L - 1) * cfg["financing_rate_pct"] + (cfg["product_fee_pct"] if L > 1 else 0)) / 100 / 365 * days
    return val * (1 - rt) * (1 - fin) - 1


class Acc:
    """Månadsaggregat per (klass, regim): summa, antal, vinster, stora förluster per (kombination, hävstång, månad)."""

    def __init__(self):
        shp = (len(COMBOS), len(LEVS), N_MONTHS)
        self.s = np.zeros(shp)
        self.n = np.zeros(shp, np.int32)
        self.w = np.zeros(shp, np.int32)
        self.b = np.zeros(shp, np.int32)


def simulate_asset(a: dict, acc: dict, cfg: dict) -> int:
    n = len(a["c"])
    maxh = max(HOLDS)
    wd = pd.to_datetime(a["ts"], unit="s").weekday.values
    idx = np.arange(n)
    E = np.where((wd == 0) & (idx >= 252) & (idx < n - maxh - 1) & np.isfinite(a["atr"]) & np.isfinite(a["sma200"]))[0]
    if len(E) < 50:
        return 0
    up = a["c"][E] > a["sma200"][E]
    months = month_index(a["ts"][E])
    cs = lev_tables(a)
    cnt = 0
    for ci, (s, t, h) in enumerate(COMBOS):
        kx, px = exits(a, E, s, t, h)
        for li, L in enumerate(LEVS):
            ret = product_returns(a, cs[L], L, E, kx, px, cfg)
            for reg, mask in (("alla", slice(None)), ("upptrend", up)):
                A = acc[reg]
                m, r = months[mask], ret[mask]
                np.add.at(A.s[ci, li], m, r)
                np.add.at(A.n[ci, li], m, 1)
                np.add.at(A.w[ci, li], m, (r > 0).astype(np.int32))
                np.add.at(A.b[ci, li], m, (r <= -0.5).astype(np.int32))
            cnt += len(E)
    return cnt


def summarize(A: Acc, split_month: int) -> dict:
    """Per hävstång och kombination: urval (IS) vs test (OOS)."""
    out = {}
    months = np.arange(N_MONTHS)
    is_m, oos_m = months < split_month, months >= split_month
    for li, L in enumerate(LEVS):
        for ci, (s, t, h) in enumerate(COMBOS):
            row = {}
            for name, msk in (("is", is_m), ("oos", oos_m)):
                n = A.n[ci, li][msk]
                tot = int(n.sum())
                if tot < 30:
                    row[name] = None
                    continue
                mm = (A.s[ci, li][msk] / np.maximum(n, 1))[n >= 3]
                se = mm.std(ddof=1) / np.sqrt(len(mm)) if len(mm) > 3 else np.nan
                row[name] = {"n": tot, "mean": float(A.s[ci, li][msk].sum() / tot), "win": float(A.w[ci, li][msk].sum() / tot), "big_loss": float(A.b[ci, li][msk].sum() / tot),
                             "months": int(len(mm)), "t": float(mm.mean() / se) if se and np.isfinite(se) and se > 0 else None}
            out[f"{L}|{s}|{t}|{h}"] = row
    return out


def select(summary: dict) -> dict:
    """Per hävstång: bästa inställning på urvalet (högst t-värde) och dess resultat på testet."""
    best = {}
    for L in LEVS:
        cand = []
        for (s, t, h) in COMBOS:
            r = summary.get(f"{L}|{s}|{t}|{h}", {})
            i = r.get("is")
            if i and i["n"] >= MIN_N_IS and i["months"] >= MIN_MONTHS_IS and i["t"] is not None:
                cand.append((i["t"], (s, t, h), r))
        if cand:
            cand.sort(key=lambda x: -x[0])
            _, combo, r = cand[0]
            best[str(L)] = {"stop_atr": combo[0], "target_atr": combo[1], "hold": combo[2], "is": r["is"], "oos": r["oos"]}
    return best


def run(asset_ids: list[str] | None = None, progress=None) -> dict:
    cfg = load_config()["paper"]
    rows = db.q("SELECT id,grp FROM assets ORDER BY id")
    if asset_ids:
        rows = [r for r in rows if r["id"] in set(asset_ids)]
    acc = {cls: {reg: Acc() for reg in REGIMES} for cls in ("råvaror", "index", "aktier")}
    counts = {c: 0 for c in acc}
    n_assets = {c: 0 for c in acc}
    t0, scen = time.time(), 0
    first, last = {c: 10**12 for c in acc}, {c: 0 for c in acc}
    for k, r in enumerate(rows):
        if progress:
            progress(f"{r['id']} ({k + 1}/{len(rows)})")
        a = load_asset(r["id"])
        if a is None:
            continue
        cls = asset_class(r["grp"])
        got = simulate_asset(a, acc[cls], cfg)
        if got:
            scen += got
            counts[cls] += got
            n_assets[cls] += 1
            first[cls], last[cls] = min(first[cls], int(a["ts"][0])), max(last[cls], int(a["ts"][-1]))
    out = {"ok": True, "ts": int(time.time()), "scenarios": scen, "assets": n_assets, "classes": {}, "levs": list(LEVS), "seconds": round(time.time() - t0),
           "grid": {"stops": STOPS, "targets": TARGETS, "holds": HOLDS},
           "note": "Urval på första 60 % av tiden, redovisning på sista 40 %, efter spread, slippage, finansiering och avgift, men före courtage, skatt och valuta. Alla veckor, ingen timing – snittet motsvarar i huvudsak marknadens vanliga uppgång (ca 0,15 % på 4 dagar) gånger hävstången, inte bevisad träffsäkerhet. Aktieurvalet är dagens storbolag (överlevnadsbias). Affärer överlappar mellan marknader och är inte oberoende."}
    for cls, regs in acc.items():
        if not n_assets[cls]:
            continue
        for reg, A in regs.items():
            used = np.where(A.n.sum(axis=(0, 1)) > 0)[0]
            if len(used) < 24:
                continue
            split = int(used[int(len(used) * 0.6)])
            summ = summarize(A, split)
            ym = lambda m: f"{1960 + int(m) // 12}-{int(m) % 12 + 1:02d}"
            out["classes"].setdefault(cls, {"assets": n_assets[cls], "scenarios": counts[cls], "from": ym(used[0]), "to": ym(used[-1])})
            out["classes"][cls].setdefault("regimes", {})[reg] = {"split": ym(split), "best": select(summ), "grid": {k: v for k, v in summ.items()}}
    db.x("INSERT INTO research_runs(ts,kind,json) VALUES(?,?,?)", (out["ts"], "playbook", db.dumps(out)))
    return out


def latest() -> dict | None:
    import json
    r = db.one("SELECT json FROM research_runs WHERE kind='playbook' ORDER BY id DESC LIMIT 1")
    return json.loads(r["json"]) if r else None


def lookup(pb: dict, cls: str, regime: str, lev: int, stop_atr: float, target_atr: float, hold_days: int) -> dict | None:
    """Historiskt utfall för närmaste inställning i spelboken."""
    reg = ((pb or {}).get("classes", {}).get(cls) or {}).get("regimes", {}).get(regime)
    if not reg:
        return None
    L = min(LEVS, key=lambda x: abs(x - lev))
    s = min(STOPS, key=lambda x: abs(x - stop_atr))
    t = min(TARGETS, key=lambda x: abs(x - target_atr))
    h = min(HOLDS, key=lambda x: abs(x - hold_days))
    r = reg["grid"].get(f"{L}|{s}|{t}|{h}")
    if not r:
        return None
    return {"cls": cls, "regime": regime, "lev": L, "stop_atr": s, "target_atr": t, "hold": h, "is": r.get("is"), "oos": r.get("oos"), "split": reg["split"],
            "from": pb["classes"][cls]["from"], "to": pb["classes"][cls]["to"]}


STATIC = __import__("pathlib").Path(__file__).resolve().parent / "static_data" / "playbook.json.gz"


def save_static(out: dict) -> None:
    import gzip, json
    STATIC.parent.mkdir(exist_ok=True)
    with gzip.open(STATIC, "wt", encoding="utf-8") as f:
        f.write(json.dumps(out, ensure_ascii=False, default=float))


def load_static() -> bool:
    """Förberäknad spelbok (djup historik) följer med koden – Render behöver inte hämta 50 år data. Används bara om ingen egen körning finns."""
    import gzip, json
    if latest() or not STATIC.exists():
        return False
    with gzip.open(STATIC, "rt", encoding="utf-8") as f:
        out = json.load(f)
    db.x("INSERT INTO research_runs(ts,kind,json) VALUES(?,?,?)", (out["ts"], "playbook", db.dumps(out)))
    return True
