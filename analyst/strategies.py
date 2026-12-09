"""Strategibibliotek: många handelsstrategier backtestas på varje tillgång, den som slår slumpen väljs – annars inget köp.

Ärlig metod (så att "bäst" inte bara blir tur):
  * Varje strategi ger en köpsignal (stängning). Utgången är samma gapmedvetna stop/mål/tid som spelboken (`playbook.exits`).
  * KONTROLL: samma utgång med slumpmässiga ingångar (var 5:e dag). Strategin måste slå kontrollen – annars är det bara marknadens uppgång.
  * URVAL på första 60 % av tillgångens historia (högsta t-värde för överskottet mot kontrollen), TEST på sista 40 %.
  * "Validerad" = överskott i urvalet (t ≥ 2) OCH plus + överskott i testet. Annars säger systemet: ingen strategi har visat fördel – inget köp.
Resultatet visas oavsett om det blev bra eller dåligt.
"""
from __future__ import annotations

import gzip
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import playbook

STOPS = (1.0, 1.5, 2.0)
TARGETS = (1.0, 2.0, 3.0)
HOLDS = (5, 10, 20)
COMBOS = [(s, t, h) for s in STOPS for t in TARGETS for h in HOLDS]
GAP = 5                       # minst 5 dagar mellan två affärer i samma strategi
MIN_IS_N, MIN_OOS_N = 20, 8
IS_T_MIN = 2.0
STATIC = Path(__file__).resolve().parent / "static_data" / "strategies.json.gz"


# ------------------------------------------------------------------ indikatorer
def _s(x):
    return pd.Series(x)


def rsi(c: np.ndarray, n: int) -> np.ndarray:
    d = _s(c).diff()
    up, dn = d.clip(lower=0), (-d).clip(lower=0)
    ru, rd = up.ewm(alpha=1 / n, adjust=False, min_periods=n).mean(), dn.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return (100 - 100 / (1 + ru / rd.replace(0, np.nan))).values


def hh(x: np.ndarray, n: int) -> np.ndarray:           # högsta av FÖREGÅENDE n dagar (utan idag)
    return _s(x).rolling(n).max().shift(1).values


def ll(x: np.ndarray, n: int) -> np.ndarray:
    return _s(x).rolling(n).min().shift(1).values


def sma(x, n):
    return _s(x).rolling(n).mean().values


def ema(x, n):
    return _s(x).ewm(span=n, adjust=False, min_periods=n).mean().values


def pivots_high(h: np.ndarray, k: int = 5) -> np.ndarray:
    """Senaste bekräftade swinghög (k dagar på var sida) vid varje dag – ser aldrig framåt."""
    n = len(h)
    out = np.full(n, np.nan)
    last = np.nan
    for i in range(2 * k, n):
        j = i - k
        w = h[j - k:j + k + 1]
        if h[j] == w.max() and np.argmax(w) == k:
            last = h[j]
        out[i] = last
    return out


def pivots_low(l: np.ndarray, k: int = 5) -> np.ndarray:
    n = len(l)
    out = np.full(n, np.nan)
    last = np.nan
    for i in range(2 * k, n):
        j = i - k
        w = l[j - k:j + k + 1]
        if l[j] == w.min() and np.argmin(w) == k:
            last = l[j]
        out[i] = last
    return out


# ------------------------------------------------------------------ strategier (alla långa – du handlar BULL)
def _prep(a: dict) -> dict:
    if "_p" in a:
        return a["_p"]
    c, h, l, o = a["c"], a["h"], a["l"], a["o"]
    p = {"sma50": sma(c, 50), "sma200": a["sma200"], "ema20": ema(c, 20), "ema50": ema(c, 50), "rsi2": rsi(c, 2), "rsi14": rsi(c, 14),
         "hh20": hh(h, 20), "hh55": hh(h, 55), "hh252": hh(h, 252), "ll20": ll(l, 20), "ph": pivots_high(h), "pl": pivots_low(l)}
    sd = _s(c).rolling(20).std().values
    p["bb_lo"], p["bb_w"] = sma(c, 20) - 2 * sd, 4 * sd / sma(c, 20)
    p["bbw_rank"] = _s(p["bb_w"]).rolling(120).rank(pct=True).values
    a["_p"] = p
    return p


def _f(x):
    return np.nan_to_num(np.asarray(x, float), nan=0.0).astype(bool)


def _and(*m):
    r = np.ones(len(m[0]), bool)
    for x in m:
        r &= np.asarray(x, bool)
    return r


def _cmp(a, b, op):
    with np.errstate(invalid="ignore"):
        return op(a, b) & np.isfinite(a) & np.isfinite(b)


gt = lambda a, b: _cmp(a, b, np.greater)
lt = lambda a, b: _cmp(a, b, np.less)

STRATS: dict[str, dict] = {}


def strat(key, name, rule):
    def deco(fn):
        STRATS[key] = {"name": name, "rule": rule, "fn": fn}
        return fn
    return deco


@strat("brytning20", "Brytning över 20-dagarshögsta", "Köp när priset stänger över högsta nivån de senaste 20 dagarna. Faller det ner igen ska du inte köpa.")
def s_break20(a, p):
    return gt(a["c"], p["hh20"])


@strat("brytning55", "Brytning över 55-dagarshögsta", "Köp när priset stänger över högsta nivån de senaste 55 dagarna (stor utbrytning).")
def s_break55(a, p):
    return gt(a["c"], p["hh55"])


@strat("brytning_upp", "Brytning i uppåttrend", "Priset stänger över 20-dagarshögsta OCH ligger över 200-dagarssnittet (bara när trenden är upp).")
def s_break_up(a, p):
    return _and(gt(a["c"], p["hh20"]), gt(a["c"], p["sma200"]))


@strat("swinghog", "Brytning över senaste svänghögsta", "Priset har gått upp–ner–upp och stänger nu över den senaste toppen (swinghög) – då brukar det fortsätta uppåt.")
def s_swing(a, p):
    c = a["c"]
    fresh = ~gt(np.r_[np.nan, c[:-1]], np.r_[np.nan, p["ph"][:-1]])          # först idag
    return _and(gt(c, p["ph"]), fresh, gt(c, p["sma50"]))


@strat("hogre_botten", "Högre botten + brytning", "Den senaste bottnen är högre än bottnen före och priset bryter över toppen: klassisk upptrendsstruktur.")
def s_hl(a, p):
    pl = p["pl"]
    chg = np.r_[False, pl[1:] != pl[:-1]]
    idx = np.where(chg & np.isfinite(pl))[0]
    prev_low = np.full(len(pl), np.nan)
    last, before = np.nan, np.nan
    j = 0
    idxset = set(idx.tolist())
    for i in range(len(pl)):
        if i in idxset:
            before, last = last, pl[i]
        prev_low[i] = before
    higher = gt(pl, prev_low)
    return _and(higher, gt(a["c"], p["ph"]))


@strat("pullback", "Dipp i uppåttrend", "I uppåttrend (över 200-dagarssnittet) har priset fallit tre dagar i rad – köp dippen.")
def s_pull(a, p):
    c = a["c"]
    d3 = (c < np.r_[np.nan, c[:-1]]) & (np.r_[np.nan, c[:-1]] < np.r_[np.nan, np.nan, c[:-2]]) & (np.r_[np.nan, np.nan, c[:-2]] < np.r_[np.nan, np.nan, np.nan, c[:-3]])
    return _and(gt(c, p["sma200"]), d3)


@strat("rsi2", "Översåld studs (RSI2)", "I uppåttrend har priset sjunkit hårt på kort tid (RSI2 under 10) – brukar studsa tillbaka.")
def s_rsi2(a, p):
    return _and(lt(p["rsi2"], 10), gt(a["c"], p["sma200"]))


@strat("bb_studs", "Studs från nedre bandet", "Priset stänger under nedre Bollinger-bandet i uppåttrend – överdrivet nedåt, köp studsen.")
def s_bb(a, p):
    return _and(lt(a["c"], p["bb_lo"]), gt(a["c"], p["sma200"]))


@strat("squeeze", "Utbrott efter tyst period", "Rörelsen har varit ovanligt liten (volatilitetskläm) och priset bryter nu över 20-dagarshögsta.")
def s_sq(a, p):
    return _and(lt(p["bbw_rank"], 0.25), gt(a["c"], p["hh20"]))


@strat("hog52", "Nytt 52-veckorshögsta", "Priset gör ny årstopp – styrka drar till sig mer styrka (momentum).")
def s_52(a, p):
    return gt(a["c"], p["hh252"])


@strat("ma_kors", "Kurs över 50-dagarssnittet", "Priset korsar upp över 50-dagarssnittet medan 50 ligger över 200-snittet.")
def s_ma(a, p):
    c = a["c"]
    cross = gt(c, p["sma50"]) & ~gt(np.r_[np.nan, c[:-1]], np.r_[np.nan, p["sma50"][:-1]])
    return _and(cross, gt(p["sma50"], p["sma200"]))


@strat("inside", "Inside-dag-utbrott", "Gårdagen var en 'inside day' (mindre än dagen före) och priset stänger över gårdagens högsta i uppåttrend.")
def s_in(a, p):
    h, l, c = a["h"], a["l"], a["c"]
    ph, pl = np.r_[np.nan, h[:-1]], np.r_[np.nan, l[:-1]]
    pph, ppl = np.r_[np.nan, np.nan, h[:-2]], np.r_[np.nan, np.nan, l[:-2]]
    inside_prev = lt(ph, pph) & gt(pl, ppl)
    return _and(inside_prev, gt(c, ph), gt(c, p["sma200"]))


@strat("ema_dipp", "Studs på 20-dagars-EMA", "I stark uppåttrend (EMA20 över EMA50) rör sig priset ner till EMA20 och stänger över den igen.")
def s_ema(a, p):
    return _and(gt(p["ema20"], p["ema50"]), lt(a["l"], p["ema20"]), gt(a["c"], p["ema20"]), gt(a["c"], p["sma200"]))


@strat("fakeout", "Falsk nedbrytning (stop-hunt)", "Priset går under 20-dagarslägsta men stänger tillbaka över – svaga händer är utsköljda, köp.")
def s_fake(a, p):
    return _and(lt(a["l"], p["ll20"]), gt(a["c"], p["ll20"]), gt(a["c"], p["sma200"]))


@strat("gap_ner_uppt", "Gap-ner i uppåttrend", "Marknaden öppnar klart lägre (gap) i uppåttrend men stänger över öppningen – panik som släpper.")
def s_gap(a, p):
    c, o = a["c"], a["o"]
    pc = np.r_[np.nan, c[:-1]]
    return _and(lt(o, pc * (1 - 0.01)), gt(c, o), gt(c, p["sma200"]))


# ------------------------------------------------------------------ backtest
def _entries(sig: np.ndarray, n: int, atr: np.ndarray) -> np.ndarray:
    ok = sig.copy()
    ok[:252] = False
    ok[n - max(HOLDS) - 1:] = False
    ok &= np.isfinite(atr)
    E = np.where(ok)[0]
    if len(E) == 0:
        return E
    keep = [E[0]]
    for e in E[1:]:
        if e - keep[-1] >= GAP:
            keep.append(e)
    return np.array(keep)


def _stat(x: np.ndarray):
    n = len(x)
    if n == 0:
        return {"n": 0}
    m = float(x.mean())
    sd = float(x.std(ddof=1)) if n > 1 else 0.0
    return {"n": n, "mean": m, "win": float((x > 0).mean()), "sd": sd}


def evaluate_asset(a: dict, cfg: dict) -> dict:
    """Alla strategier × alla utgångar på en tillgång. Returnerar per (strategi, kombination) stats i urval/test samt kontrollens."""
    n = len(a["c"])
    cut = int(n * 0.6)
    p = _prep(a)
    cs1 = playbook.lev_tables(a)[1]
    ctrl_sig = np.zeros(n, bool)
    ctrl_sig[::GAP] = True
    sigs = {"_kontroll": ctrl_sig}
    for k, s in STRATS.items():
        with np.errstate(all="ignore"):
            sigs[k] = np.asarray(s["fn"](a, p), bool)
    res = {}
    for k, sig in sigs.items():
        E = _entries(sig, n, a["atr"])
        if len(E) < MIN_IS_N // 2:
            continue
        for ci, (s, t, h) in enumerate(COMBOS):
            kx, px = playbook.exits(a, E, s, t, h)
            ret = playbook.product_returns(a, cs1, 1, E, kx, px, cfg)
            res[(k, ci)] = (E, ret)
    out = {}
    for (k, ci), (E, ret) in res.items():
        isn, oosn = E < cut, E >= cut
        out[(k, ci)] = (_stat(ret[isn]), _stat(ret[oosn]))
    return {"stats": out, "cut_ts": int(a["ts"][cut]), "n": n}


def _excess_t(s: dict, c: dict) -> float:
    if s["n"] < 2 or not c or c["n"] < 2:
        return -9.0
    se = np.sqrt(s["sd"] ** 2 / s["n"] + c["sd"] ** 2 / c["n"])
    return (s["mean"] - c["mean"]) / se if se > 0 else -9.0


def pick_asset(ev: dict) -> dict:
    """Välj bästa (strategi, utgång) på urvalet; redovisa testet."""
    st = ev["stats"]
    cand = []
    for (k, ci), (i, o) in st.items():
        if k == "_kontroll" or i["n"] < MIN_IS_N or ("_kontroll", ci) not in st:
            continue
        ci_ctrl, co_ctrl = st[("_kontroll", ci)]
        t = _excess_t(i, ci_ctrl)
        cand.append((t, k, ci, i, o, ci_ctrl, co_ctrl))
    if not cand:
        return {"validated": False, "reason": "för få signaler"}
    cand.sort(key=lambda x: -x[0])
    t, k, ci, i, o, ic, oc = cand[0]
    s, tg, h = COMBOS[ci]
    ex_is, ex_oos = i["mean"] - ic["mean"], (o["mean"] - oc["mean"]) if o["n"] and oc["n"] else None
    val = bool(t >= IS_T_MIN and i["mean"] > 0 and o["n"] >= MIN_OOS_N and o["mean"] > 0 and ex_oos is not None and ex_oos > 0)
    allc = [(c[0], c[4]) for c in cand]
    return {"validated": val, "strategy": k, "stop_atr": s, "target_atr": tg, "hold": h, "is": {**{x: i[x] for x in ("n", "mean", "win")}, "t": float(t), "excess": ex_is},
            "oos": {**{x: o.get(x) for x in ("n", "mean", "win")}, "excess": ex_oos}, "n_candidates": len(cand),
            "ranking": [{"strategy": c[1], "stop_atr": COMBOS[c[2]][0], "target_atr": COMBOS[c[2]][1], "hold": COMBOS[c[2]][2], "is_t": float(c[0]), "oos_mean": c[4].get("mean"), "oos_n": c[4]["n"]} for c in cand[:5]]}


def run(asset_ids: list[str] | None = None, progress=None) -> dict:
    from . import db
    from .config import load_config
    cfg = load_config()["paper"]
    rows = db.q("SELECT id,name,grp FROM assets ORDER BY id")
    if asset_ids:
        rows = [r for r in rows if r["id"] in set(asset_ids)]
    t0 = time.time()
    per, rand_oos, picks_oos, scen = {}, [], [], 0
    by_s: dict[str, list] = {}
    for k, r in enumerate(rows):
        if progress:
            progress(f"{r['id']} ({k + 1}/{len(rows)})")
        a = playbook.load_asset(r["id"])
        if a is None:
            continue
        ev = evaluate_asset(a, cfg)
        pk = pick_asset(ev)
        pk["cls"] = playbook.asset_class(r["grp"])
        pk["name"] = r["name"]
        pk["bars"] = ev["n"]
        pk["from"] = pd.Timestamp(a["ts"][0], unit="s").strftime("%Y-%m")
        pk["split"] = pd.Timestamp(ev["cut_ts"], unit="s").strftime("%Y-%m")
        per[r["id"]] = pk
        scen += sum((s[0]["n"] + s[1]["n"]) for s in ev["stats"].values())
        # slumpvalsreferens: genomsnittligt testresultat över ALLA kandidater (utan urval)
        oo = [o["mean"] - ev["stats"][("_kontroll", ci)][1]["mean"] for (kk, ci), (i, o) in ev["stats"].items() if kk != "_kontroll" and o["n"] >= MIN_OOS_N and ev["stats"].get(("_kontroll", ci), (0, {"n": 0}))[1]["n"]]
        for kk in STRATS:
            xs = [o["mean"] - ev["stats"][("_kontroll", ci)][1]["mean"] for (k2, ci), (i, o) in ev["stats"].items() if k2 == kk and o["n"] >= MIN_OOS_N and ("_kontroll", ci) in ev["stats"] and ev["stats"][("_kontroll", ci)][1]["n"]]
            if xs:
                by_s.setdefault(kk, []).append(float(np.mean(xs)))
        if oo and pk.get("oos") and pk["oos"].get("excess") is not None:
            rand_oos.append(float(np.mean(oo)))
            picks_oos.append(pk["oos"]["excess"])
    nval = sum(1 for v in per.values() if v["validated"])
    out = {"ok": True, "ts": int(time.time()), "seconds": round(time.time() - t0), "assets": len(per), "validated": nval, "trades": int(scen),
           "strategies": {k: {"name": v["name"], "rule": v["rule"]} for k, v in STRATS.items()}, "combos": [list(c) for c in COMBOS],
           "selection_test": {"n": len(picks_oos), "picked_oos_excess_mean": float(np.mean(picks_oos)) if picks_oos else None,
                              "unselected_oos_excess_mean": float(np.mean(rand_oos)) if rand_oos else None,
                              "picked_better_than_unselected": float(np.mean(np.array(picks_oos) > np.array(rand_oos))) if picks_oos else None},
           "by_strategy": {k: {"assets": len(v), "oos_excess_mean": float(np.mean(v)), "share_positive": float(np.mean(np.array(v) > 0)), "t": float(np.mean(v) / (np.std(v, ddof=1) / np.sqrt(len(v)))) if len(v) > 2 else None} for k, v in by_s.items()},
           "per_asset": per,
           "note": "Varje tillgång: många strategier mot slumpkontroll. Urval på första 60 % av historiken, test på sista 40 %. 'Validerad' kräver överskott mot slump i båda."}
    return out


# ------------------------------------------------------------------ lagring + live
_CACHE: dict = {"v": None}


def save_static(out: dict) -> None:
    STATIC.parent.mkdir(exist_ok=True)
    with gzip.open(STATIC, "wt", encoding="utf-8") as f:
        f.write(json.dumps(out, ensure_ascii=False, default=float))


def table() -> dict | None:
    if _CACHE["v"] is None and STATIC.exists():
        with gzip.open(STATIC, "rt", encoding="utf-8") as f:
            _CACHE["v"] = json.load(f)
    return _CACHE["v"]


def for_asset(aid: str) -> dict | None:
    t = table()
    return (t or {}).get("per_asset", {}).get(aid)


def fires(aid: str, rows: list[dict] | None = None) -> dict | None:
    """Ger tillgångens validerade strategi köpsignal på senaste stapeln? Returnerar plan i ATR-termer."""
    pk = for_asset(aid)
    if not pk or not pk.get("validated"):
        return None
    from . import db
    from .marketdata import consistent_suffix
    rows = rows or db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts DESC LIMIT 700", (aid,))[::-1]
    rows, _ = consistent_suffix(rows, "1d")
    if len(rows) < 300:
        return None
    ts = np.array([r["ts"] for r in rows], dtype=np.int64)
    a = {k: np.array([r[k] for r in rows], dtype=float) for k in ("o", "h", "l", "c")}
    a["ts"] = ts
    c = a["c"]
    prev = np.r_[c[0], c[:-1]]
    tr = np.maximum.reduce([a["h"] - a["l"], np.abs(a["h"] - prev), np.abs(a["l"] - prev)])
    a["atr"] = pd.Series(tr).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean().values
    a["sma200"] = pd.Series(c).rolling(200).mean().values
    p = _prep(a)
    with np.errstate(all="ignore"):
        sig = np.asarray(STRATS[pk["strategy"]]["fn"](a, p), bool)
    if not sig[-1] or not np.isfinite(a["atr"][-1]):
        return {"fires": False, "strategy": pk["strategy"], "name": STRATS[pk["strategy"]]["name"], "rule": STRATS[pk["strategy"]]["rule"], "pk": pk}
    e, atr = float(c[-1]), float(a["atr"][-1])
    return {"fires": True, "strategy": pk["strategy"], "name": STRATS[pk["strategy"]]["name"], "rule": STRATS[pk["strategy"]]["rule"], "entry": e,
            "stop": e - pk["stop_atr"] * atr, "target": e + pk["target_atr"] * atr, "hold": pk["hold"], "atr": atr, "bar_ts": int(ts[-1]), "pk": pk}


# ------------------------------------------------------------------ integration: signal, plan, hävstångsprodukt
_SIG_CACHE: dict = {}


def signal_for(aid: str) -> dict | None:
    """Cachad (per senaste stapel) – billig att anropa för hela listan."""
    pk = for_asset(aid)
    if not pk or not pk.get("validated"):
        return None
    from . import db
    last = db.one("SELECT MAX(ts) AS t FROM bars WHERE asset_id=? AND tf='1d'", (aid,))
    key = (last or {}).get("t")
    hit = _SIG_CACHE.get(aid)
    if hit and hit[0] == key:
        return hit[1]
    sf = fires(aid)
    _SIG_CACHE[aid] = (key, sf)
    return sf


def plan_of(sf: dict) -> dict:
    """Strategins plan i samma form som motorns plan, så hävstångstabellen kan räknas på den."""
    e, st, t = sf["entry"], sf["stop"], sf["target"]
    return {"entries": [{"price": e}], "stop": st, "t1": t, "t2": t + (t - e) * 0.5, "horizon_bars": sf["hold"]}


def evidence_text(pk: dict) -> str:
    sel = (table() or {}).get("selection_test") or {}
    o = pk.get("oos") or {}
    own = f"Testad på de senaste 40 % av {pk.get('name', 'tillgångens')} historik: snitt {o.get('mean', 0) * 100:+.2f} % per affär, vinst i {(o.get('win') or 0) * 100:.0f} % ({o.get('n', 0)} affärer). " if o.get("n") else ""
    ex = sel.get("picked_oos_excess_mean")
    glob = (f"Men över alla {sel.get('n')} marknader gav 'bästa strategin' i snitt {ex * 100:+.2f} % mer än slumpmässiga köp i testet – alltså ingen bevisad fördel. " if ex is not None else "")
    return own + glob + "Behandla som ett strukturerat underlag, inte en garanti."
