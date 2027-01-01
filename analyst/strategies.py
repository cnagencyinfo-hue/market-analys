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
HOLDS = (1, 3, 5, 10, 20)
COMBOS = [(s, t, h) for s in STOPS for t in TARGETS for h in HOLDS]
GAP = 5                       # minst 5 dagar mellan två affärer i samma strategi
MIN_IS_N, MIN_OOS_N = 20, 8
IS_T_MIN = 2.0
# Strategier som har haft mätbart överskott mot slumpkontroll på KLASSNIVÅ (månadsvis tidsserie-test, stabilt i båda halvorna av historiken).
# Valda efter att ha sett resultatet bland 22 strategier => indikation, inte bevis (kontrolleras framåt med live-/övningsresultat).
CLASS_STRATS = {
    "index": [("bb_studs", 2.0, 3.0, 10), ("manadsskifte", 2.0, 3.0, 3)],
    "aktier": [("bb_studs", 3.0, 6.0, 20)],
    "råvaror": [("djup_dipp", 1.0, 3.0, 3)],      # svag indikation (test t≈2,2 på andra halvan, valt av 4 strategier × 45 inställningar); 2× hävstångstak
}
# Avstängt efter djupanalysen 2027-01-01 (RESEARCH.md §20): studsen har inte slagit en slumpdag på Nasdaq (+0,03 % sedan 1985, −0,12 % sedan 1971).
LIVE_OFF = {("nasdaq-100", "bb_studs"), ("xixic", "bb_studs")}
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


def _pivot_series(x: np.ndarray, k: int, high: bool) -> np.ndarray:
    """Senaste bekräftade swing-punkt vid varje dag (k dagar på var sida; vid lika värden räknas den tidigaste). Vektoriserad – samma resultat som slingan
    `for i in range(2k, n): j = i-k; fönster x[j-k..j+k]; pivot om x[j] är fönstrets (första) max/min`, men utan Python-loop per dag."""
    n = len(x)
    out = np.full(n, np.nan)
    if n < 2 * k + 1:
        return out
    from numpy.lib.stride_tricks import sliding_window_view
    W = sliding_window_view(x, 2 * k + 1)                      # fönster för j = k .. n-k-1
    ext, arg = (W.max(axis=1), W.argmax(axis=1)) if high else (W.min(axis=1), W.argmin(axis=1))
    cand = np.where((x[k:n - k] == ext) & (arg == k), x[k:n - k], np.nan)
    seen = np.where(np.isnan(cand), -1, np.arange(len(cand)))   # index för senaste pivot hittills
    seen = np.maximum.accumulate(seen)
    filled = np.where(seen >= 0, cand[np.maximum(seen, 0)], np.nan)
    out[2 * k:] = filled
    return out


def pivots_high(h: np.ndarray, k: int = 5) -> np.ndarray:
    """Senaste bekräftade swinghög (k dagar på var sida) vid varje dag – ser aldrig framåt."""
    return _pivot_series(np.asarray(h, float), k, True)


def pivots_low(l: np.ndarray, k: int = 5) -> np.ndarray:
    return _pivot_series(np.asarray(l, float), k, False)


# ------------------------------------------------------------------ strategier (alla långa – du handlar BULL)
_PREP_CACHE: dict = {}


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


# ------------------------------------------------------------------ fler idéer: stängningsläge, kapitulation, kalender, säsong
def _ibs(a):
    rng = a["h"] - a["l"]
    with np.errstate(all="ignore"):
        return np.where(rng > 0, (a["c"] - a["l"]) / rng, 0.5)


@strat("ibs", "Stängde nära dagens lägsta (IBS)", "I uppåttrend stängde priset i nedre femtedelen av dagens spann – brukar studsa nästa dag (väl känt på index).")
def s_ibs(a, p):
    return _and(_ibs(a) < 0.2, gt(a["c"], p["sma200"]))


@strat("kapitulation", "Kapitulation (stor panikdag)", "Dagens spann är över 1,8 × normalt och priset stänger nära botten i uppåttrend – panik som ofta vänder.")
def s_cap(a, p):
    rng = a["h"] - a["l"]
    return _and(gt(rng, 1.8 * np.r_[np.nan, a["atr"][:-1]]), _ibs(a) < 0.25, gt(a["c"], p["sma200"]))


@strat("djup_dipp", "Djup dipp på fem dagar", "Priset har fallit mer än 3 × normal dagsrörelse på fem dagar i uppåttrend – överdrivet nedåt.")
def s_deep(a, p):
    c5 = np.r_[np.full(5, np.nan), a["c"][:-5]]
    return _and(lt(a["c"], c5 - 3 * a["atr"]), gt(a["c"], p["sma200"]))


def _cal(a):
    """Kalenderfält på BÖRSENS dag. Yahoo stämplar dagsstaplar vid sessionens start: ASX/NZX hamnar på föregående UTC-dag (kl 21–23 UTC),
    därför flyttas staplar stämplade efter 20:00 UTC fram till nästa dag. Månadsskifte = sista stapeln före en stapel i en annan månad
    (klarar helgdagar); för den allra sista (levande) stapeln används nästa vardag."""
    if "_cal" not in a:
        ts = np.asarray(a["ts"], dtype=np.int64)
        hr = (ts % 86400) // 3600
        ts = np.where(hr >= 20, ts + 4 * 3600, ts)
        d = pd.to_datetime(ts, unit="s")
        nxt = np.asarray((d + pd.offsets.BDay(1)).month != d.month)
        month = np.asarray(d.month)
        gap_days = np.diff(ts // 86400)                      # hela kalenderdagar (inte råa sekunder: sommartidsskiften gav 5,04 dagar efter påsk)
        tom = nxt.copy()
        if len(ts) > 1:
            tom[:-1] = (month[1:] != month[:-1]) & (gap_days <= 5)
        a["_cal"] = {"dom": np.asarray(d.day), "wd": np.asarray(d.weekday), "month": month, "tom": tom}
    return a["_cal"]


@strat("manadsskifte", "Månadsskifte", "Köp sista handelsdagen i månaden – nya pengar kommer in kring månadsskiftet (kalendereffekt).")
def s_tom(a, p):
    return _cal(a)["tom"].copy()


@strat("fredag", "Fredagsköp", "Köp på fredagens stängning – helgen har historiskt varit snällare än den är otäck (kalendereffekt).")
def s_fri(a, p):
    return _cal(a)["wd"] == 4


@strat("saeson_nov_apr", "Vinterhalvåret (nov–apr)", "Bara under november–april – 'sälj i maj och gå bort' (säsongseffekt).")
def s_season(a, p):
    m = _cal(a)["month"]
    return (m >= 11) | (m <= 4)


@strat("tisdag_efter_ner", "Efter nedåtmåndag", "Måndagen stängde ner i uppåttrend – tisdagen brukar studsa (kalendereffekt).")
def s_tue(a, p):
    c = a["c"]
    return _and(_cal(a)["wd"] == 0, lt(c, np.r_[np.nan, c[:-1]]), gt(c, p["sma200"]))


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


def _own(a: dict, cfg: dict, key: str, stop: float, tgt: float, hold: int) -> dict:
    n = len(a["c"])
    with np.errstate(all="ignore"):
        sig = np.asarray(STRATS[key]["fn"](a, _prep(a)), bool)
    E = _entries(sig, n, a["atr"])
    if len(E) < 5:
        return {"n": len(E), "mean": None, "win": None}
    kx, px = playbook.exits(a, E, stop, tgt, hold)
    ret = playbook.product_returns(a, playbook.lev_tables(a)[1], 1, E, kx, px, cfg)
    return {"n": int(len(E)), "mean": float(ret.mean()), "win": float((ret > 0).mean())}


CUSUM_K, CUSUM_H = 0.5, 4.0


def cusum(d: "pd.Series") -> dict:
    """Ensidig CUSUM för NEDGÅNG i strategins månadsvisa överskott mot slump.
    Referens (medel, spridning) tas från första halvan av serien; larm räknas bara i andra halvan (ingen framtidsläcka).
    Kontrollerar också om larm faktiskt föregått sämre månader (annars är larmet värdelöst)."""
    x = d.values.astype(float); n = len(x); h0 = n // 2
    if n < 40 or x[:h0].std(ddof=1) <= 0:
        return {"ok": False}
    mu, sd = float(x[:h0].mean()), float(x[:h0].std(ddof=1))
    S = np.zeros(n); alarm = np.zeros(n, bool)
    for i in range(h0, n):
        S[i] = max(0.0, (S[i - 1] if i > h0 else 0.0) + (mu - x[i]) / sd - CUSUM_K)
        alarm[i] = S[i] > CUSUM_H
        if alarm[i]:
            S[i] = 0.0                                                    # återställ efter larm
    nxt = lambda i: x[i + 1:i + 7].mean() if i + 1 < n else np.nan
    after = [nxt(i) for i in range(h0, n - 1) if alarm[i]]
    base = [nxt(i) for i in range(h0, n - 1) if not alarm[i]]
    after = [v for v in after if np.isfinite(v)]; base = [v for v in base if np.isfinite(v)]
    return {"ok": True, "mu": mu, "sd": sd, "alarms": int(alarm.sum()), "months_tested": int(n - h0), "last": float(S[-1]),
            "alarm_now": bool(alarm[-3:].any()), "after_alarm_6m": float(np.mean(after)) if after else None, "other_6m": float(np.mean(base)) if base else None,
            "alarm_months": [int(1960 + d.index[i] // 12) * 100 + int(d.index[i] % 12 + 1) for i in np.where(alarm)[0]][-8:]}


def class_evidence(rows: list[dict], cfg: dict) -> dict:
    """Månadsvis tidsserie-test per klass: strategins snittavkastning minus slumpkontrollens, medelvärde över tillgångar per månad
    (så att marknadsövergripande månader inte räknas som många oberoende observationer)."""
    out, bucket = {}, {}
    for r in rows:
        a = playbook.load_asset(r["id"])
        cls = playbook.asset_class(r["grp"])
        if a is None or not CLASS_STRATS.get(cls):
            continue
        n = len(a["c"])
        cs1 = playbook.lev_tables(a)[1]
        ctrl = np.zeros(n, bool)
        ctrl[::GAP] = True
        for key, stop, tgt, hold in CLASS_STRATS[cls]:
            with np.errstate(all="ignore"):
                sig = np.asarray(STRATS[key]["fn"](a, _prep(a)), bool)
            for lab, sg in (("s", sig), ("c", ctrl)):
                E = _entries(sg, n, a["atr"])
                if len(E) < 10:
                    continue
                kx, px = playbook.exits(a, E, stop, tgt, hold)
                ret = playbook.product_returns(a, cs1, 1, E, kx, px, cfg)
                bucket.setdefault((cls, key, lab), []).append(pd.DataFrame({"m": playbook.month_index(a["ts"][E]), "r": ret}))
    for (cls, key, lab), v in list(bucket.items()):
        if lab != "s" or (cls, key, "c") not in bucket:
            continue
        s_ = pd.concat(v).groupby("m")["r"].mean()
        c_ = pd.concat(bucket[(cls, key, "c")]).groupby("m")["r"].mean()
        d = (s_ - c_.reindex(s_.index)).dropna()
        h = len(d) // 2
        tt = lambda x: float(x.mean() / (x.std(ddof=1) / np.sqrt(len(x)))) if len(x) > 3 and x.std() > 0 else None
        rec = {}
        for w in (12, 24):
            x = d[d.index > d.index.max() - w]
            rec[str(w)] = {"months": int(len(x)), "excess": float(x.mean()) if len(x) else None, "t": tt(x) if len(x) > 3 else None}
        cu = cusum(d)
        e12, e24, t12 = rec["12"]["excess"], rec["24"]["excess"], rec["12"]["t"]
        status = "OK"
        if e12 is not None and e12 < 0:
            status = "AV" if (t12 is not None and t12 < -2 and e24 is not None and e24 < 0) else "SVAG"
        # CUSUM (cu) visas som information men styr INTE status: larmen har inte förutsagt sämre månader (se RESEARCH.md §11)
        sp, cp_ = pd.concat(v)["r"], pd.concat(bucket[(cls, key, "c")])["r"]
        out.setdefault(cls, {})[key] = {"pooled": {"strategy": float(sp.mean()), "control": float(cp_.mean()), "excess": float(sp.mean() - cp_.mean()), "n": int(len(sp))},
                                        "health": {**rec, "cusum": cu, "status": status, "until": int(1960 + d.index.max() // 12), "until_month": int(d.index.max() % 12 + 1)},
                                        "months": int(len(d)), "excess": float(d.mean()), "t": tt(d), "first_half": float(d.iloc[:h].mean()), "t1": tt(d.iloc[:h]),
                                        "second_half": float(d.iloc[h:].mean()), "t2": tt(d.iloc[h:]), "avg_trade": float(pd.concat(v)["r"].mean()),
                                        "from": int(1960 + d.index.min() // 12), "to": int(1960 + d.index.max() // 12)}
    return out


def economics(rows: list[dict], cfg: dict) -> dict:
    """Realistisk förväntan per klass/strategi/hävstång (senaste 60 % av historiken): snitt, median, vinstandel, p10, chans till stor vinst/förlust."""
    acc: dict = {}
    for r in rows:
        a = playbook.load_asset(r["id"])
        cls = playbook.asset_class(r["grp"])
        if a is None or not CLASS_STRATS.get(cls):
            continue
        n = len(a["c"])
        cs = playbook.lev_tables(a)
        for key, stop, tgt, hold in CLASS_STRATS[cls]:
            with np.errstate(all="ignore"):
                sig = np.asarray(STRATS[key]["fn"](a, _prep(a)), bool)
            E = _entries(sig, n, a["atr"])
            E = E[E >= int(n * 0.4)]
            if len(E) < 3:
                continue
            kx, px = playbook.exits(a, E, stop, tgt, hold)
            for L in (1, 3, 5, 10):
                acc.setdefault(f"{cls}|{key}|{L}", []).append(playbook.product_returns(a, cs[L], L, E, kx, px, cfg))
    out = {}
    for k, v in acc.items():
        x = np.concatenate(v)
        out[k] = {"n": int(len(x)), "mean": float(x.mean()), "median": float(np.median(x)), "win": float((x > 0).mean()), "p10": float(np.quantile(x, 0.1)),
                  "big_win": float((x >= 0.4).mean()), "big_loss": float((x <= -0.25).mean())}
    return out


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
    by_cs: dict[str, dict[str, list]] = {}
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
        alts = []
        for key, stop, tgt, hold in CLASS_STRATS.get(pk["cls"], []):
            o = _own(a, cfg, key, stop, tgt, hold)
            if o["n"] >= 15 and o["mean"] is not None and o["mean"] > 0:
                alts.append({"strategy": key, "stop_atr": stop, "target_atr": tgt, "hold": hold, **o})
        pk["alts"] = alts
        pk["picked_noise"] = {k: pk[k] for k in ("strategy", "stop_atr", "target_atr", "hold", "is", "oos", "ranking") if k in pk}    # forskning: bästa-per-tillgång (≈ slump)
        if alts:                                                          # det som styr signalerna: klassens bevisade strategi, om tillgången själv inte går emot
            f = alts[0]
            pk.update({"validated": True, "strategy": f["strategy"], "stop_atr": f["stop_atr"], "target_atr": f["target_atr"], "hold": f["hold"],
                       "oos": {"n": f["n"], "mean": f["mean"], "win": f["win"], "excess": None}, "scope": "hela historiken"})
        else:
            pk["validated"] = False
        per[r["id"]] = pk
        scen += sum((s[0]["n"] + s[1]["n"]) for s in ev["stats"].values())
        # slumpvalsreferens: genomsnittligt testresultat över ALLA kandidater (utan urval)
        oo = [o["mean"] - ev["stats"][("_kontroll", ci)][1]["mean"] for (kk, ci), (i, o) in ev["stats"].items() if kk != "_kontroll" and o["n"] >= MIN_OOS_N and ev["stats"].get(("_kontroll", ci), (0, {"n": 0}))[1]["n"]]
        for kk in STRATS:
            xs = [o["mean"] - ev["stats"][("_kontroll", ci)][1]["mean"] for (k2, ci), (i, o) in ev["stats"].items() if k2 == kk and o["n"] >= MIN_OOS_N and ("_kontroll", ci) in ev["stats"] and ev["stats"][("_kontroll", ci)][1]["n"]]
            if xs:
                by_s.setdefault(kk, []).append(float(np.mean(xs)))
                by_cs.setdefault(pk["cls"], {}).setdefault(kk, []).append(float(np.mean(xs)))
        pn_ex = (pk.get("picked_noise", {}).get("oos") or {}).get("excess")
        if oo and pn_ex is not None:
            rand_oos.append(float(np.mean(oo)))
            picks_oos.append(pn_ex)
    nval = sum(1 for v in per.values() if v["validated"])
    cev = class_evidence(rows, cfg)
    eco = economics(rows, cfg)
    out = {"ok": True, "ts": int(time.time()), "seconds": round(time.time() - t0), "assets": len(per), "validated": nval, "trades": int(scen),
           "strategies": {k: {"name": v["name"], "rule": v["rule"]} for k, v in STRATS.items()}, "combos": [list(c) for c in COMBOS],
           "selection_test": {"n": len(picks_oos), "picked_oos_excess_mean": float(np.mean(picks_oos)) if picks_oos else None,
                              "unselected_oos_excess_mean": float(np.mean(rand_oos)) if rand_oos else None,
                              "picked_better_than_unselected": float(np.mean(np.array(picks_oos) > np.array(rand_oos))) if picks_oos else None},
           "by_strategy": {k: {"assets": len(v), "oos_excess_mean": float(np.mean(v)), "share_positive": float(np.mean(np.array(v) > 0)), "t": float(np.mean(v) / (np.std(v, ddof=1) / np.sqrt(len(v)))) if len(v) > 2 else None} for k, v in by_s.items()},
           "by_class_strategy": {c: {k: {"assets": len(v), "oos_excess_mean": float(np.mean(v)), "t": float(np.mean(v) / (np.std(v, ddof=1) / np.sqrt(len(v)))) if len(v) > 2 and np.std(v) > 0 else None} for k, v in d.items()} for c, d in by_cs.items()},
           "class_evidence": cev, "economics": eco, "class_strats": {c: [list(x) for x in v] for c, v in CLASS_STRATS.items()},
           "per_asset": per,
           "note": "22 strategier mot slumpkontroll. Signalerna styrs av klassens strategi (månadsvis tidsserie-test, stabil i båda halvorna) om tillgången själv inte går emot. Valdes efter att resultaten setts => indikation, inte bevis."}
    return out


# ------------------------------------------------------------------ lagring + live
_CACHE: dict = {"v": None}


def save_static(out: dict) -> None:
    STATIC.parent.mkdir(exist_ok=True)
    with gzip.open(STATIC, "wt", encoding="utf-8") as f:
        f.write(json.dumps(out, ensure_ascii=False, default=float))


def apply_off(t: dict) -> dict:
    """Tar bort avstängda strategier (LIVE_OFF) ur tabellen: inga signaler, inga notiser, ingen uppspelning för dem."""
    for aid, key in LIVE_OFF:
        pk = (t.get("per_asset") or {}).get(aid)
        if not pk or not pk.get("alts") or all(x["strategy"] != key for x in pk["alts"]):
            continue
        pk["alts"] = [x for x in pk["alts"] if x["strategy"] != key]
        if pk["alts"]:
            f = pk["alts"][0]
            pk.update({k: f[k] for k in ("strategy", "stop_atr", "target_atr", "hold")})
            pk["oos"] = {**{k: f.get(k) for k in ("n", "mean", "win")}, "excess": None}
        else:
            pk["validated"] = False
    return t


def table() -> dict | None:
    if _CACHE["v"] is None and STATIC.exists():
        with gzip.open(STATIC, "rt", encoding="utf-8") as f:
            _CACHE["v"] = apply_off(json.load(f))
    return _CACHE["v"]


def for_asset(aid: str) -> dict | None:
    t = table()
    return (t or {}).get("per_asset", {}).get(aid)


def arrays(rows: list[dict]) -> dict:
    ts = np.array([r["ts"] for r in rows], dtype=np.int64)
    a = {k: np.array([r[k] for r in rows], dtype=float) for k in ("o", "h", "l", "c")}
    a["ts"] = ts
    c = a["c"]
    prev = np.r_[c[0], c[:-1]]
    tr = np.maximum.reduce([a["h"] - a["l"], np.abs(a["h"] - prev), np.abs(a["l"] - prev)])
    a["atr"] = pd.Series(tr).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean().values
    a["sma200"] = pd.Series(c).rolling(200).mean().values
    r = np.r_[0.0, c[1:] / c[:-1] - 1]
    a["r"] = np.where(np.abs(r) > 0.35, 0.0, r)
    return a


# Handelsprofiler: samma signaler, olika stop/mål. "jamn" = litet mål, bred stop, ofta vinst (testat över hela historiken, se RESEARCH.md §13).
DEFAULT_PROFILE = "vecka"      # ägarens regel: aldrig längre än 7 dagars hållning (byt under Framåttest → Handelsprofil)
PROFILES = {"standard": {}, "stabil": {"bb_studs": (3.0, 3.0, 5)}, "jamn": {"bb_studs": (3.0, 1.5, 20)}, "vecka": {"bb_studs": (2.0, 3.0, 7)}}
PROFILE_TEXT = {"stabil": "Bred stop, mål 3 ATR, 5 dagars hållning för Studs från nedre bandet: ungefär hälften så stora nedgångar över hela historiken, snabbare affärer.", "standard": "Större mål, vinst oftast i ungefär hälften av affärerna.", "vecka": "Max 7 dagars hållning (stop 2 ATR, mål 3 ATR) för Studs från nedre bandet – för dig som aldrig vill hålla en position längre än en vecka.", "jamn": "Litet mål och bred stop för Studs från nedre bandet: oftare vinst, men klart mindre pengar per vecka när insatsen styrs av risken."}


def profile_name() -> str:
    from . import db
    try:
        n = db.setting("trade_profile", DEFAULT_PROFILE)
    except Exception:  # noqa: BLE001 – ingen inställningstabell (t.ex. minimal testdatabas) ⇒ standard
        return DEFAULT_PROFILE
    return n if n in PROFILES else DEFAULT_PROFILE


def _alts(pk: dict, profile: str | None = None) -> list[dict]:
    base = pk.get("alts") or [{"strategy": pk["strategy"], "stop_atr": pk["stop_atr"], "target_atr": pk["target_atr"], "hold": pk["hold"]}]
    ov = PROFILES.get(profile or profile_name()) or {}
    out = []
    for alt in base:
        o = ov.get(alt["strategy"])
        out.append({**alt, "stop_atr": o[0], "target_atr": o[1], "hold": o[2]} if o else alt)
    return out


def health(cls: str, key: str) -> dict | None:
    """Strategins senaste 12/24 månader mot slump – styr om signalen visas, varnas eller stängs av."""
    return ((((table() or {}).get("class_evidence") or {}).get(cls) or {}).get(key) or {}).get("health")


def _drop_partial(aid: str, rows: list[dict], now: float | None = None) -> list[dict]:
    """Strategierna är definierade på *avslutade* dagsstaplar. Dagens pågående stapel (Yahoo levererar den medan börsen är öppen) får inte ge signal:
    den kan försvinna till stängning (repaint) och gav annars köpnotis på ett läge som aldrig fanns. Kapar sista stapeln om den är pågående."""
    if not rows:
        return rows
    import json as _json
    from . import db
    now = now or time.time()
    last = rows[-1]["ts"]
    try:
        fm = db.one("SELECT json,fetched_at FROM feed_meta WHERE asset_id=? AND tf='1d'", (aid,))
        meta = _json.loads(fm["json"]) if fm else {}
    except Exception:  # noqa: BLE001
        meta = {}
    rs, re_ = meta.get("reg_start"), meta.get("reg_end")
    if rs and re_:
        partial = rs <= now < re_ and last >= rs - 3600
        if not partial and now >= re_ and last >= rs - 3600 and fm and (fm.get("fetched_at") or 0) < re_:
            partial = True                                  # sessionen är slut men stapeln hämtades innan stängning: slutkursen är inte hämtad än (signalen väntar till nästa hämtning)
    else:                                                   # ingen sessionsdata: stapel från idag (UTC) före 22:00 UTC räknas som pågående
        d = time.gmtime(now)
        partial = time.gmtime(last)[:3] == d[:3] and d.tm_hour < 22
    return rows[:-1] if partial else rows


def fires(aid: str, rows: list[dict] | None = None) -> dict | None:
    """Ger någon av tillgångens strategier köpsignal på senaste stapeln? Returnerar plan i ATR-termer."""
    pk = for_asset(aid)
    if not pk or not pk.get("validated"):
        return None
    from . import db
    from .marketdata import consistent_suffix
    rows = rows or db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts DESC LIMIT 700", (aid,))[::-1]
    rows, _ = consistent_suffix(rows, "1d")
    rows = _drop_partial(aid, rows)
    if len(rows) < 300:
        return None
    a = arrays(rows)
    ts, c = a["ts"], a["c"]
    pk_ = (aid, int(ts[-1]), float(c[-1]), len(c))                 # indikatorerna (pandas-rullningar) är dyra: räkna bara om när stapeldatan ändrats, inte vid varje 15-minutersbyte
    hit = _PREP_CACHE.get(aid)
    if hit and hit[0] == pk_:
        a["_p"] = hit[1]
    p = _prep(a)
    if not hit or hit[0] != pk_:
        if len(_PREP_CACHE) > 400:
            _PREP_CACHE.clear()
        _PREP_CACHE[aid] = (pk_, p)
    first = _alts(pk)[0]
    from . import regime
    reg = regime.current(a)
    blocked = None
    for alt in _alts(pk):
        with np.errstate(all="ignore"):
            sig = np.asarray(STRATS[alt["strategy"]]["fn"](a, p), bool)
        if sig[-1] and np.isfinite(a["atr"][-1]):
            hl = health(pk.get("cls"), alt["strategy"])
            why = regime.blocked(pk.get("cls"), alt["strategy"], reg) or ("Strategin har de senaste 12 månaderna varit sämre än slump och är tillfälligt avstängd." if hl and hl.get("status") == "AV" else None)
            if why:
                blocked = blocked or {"strategy": alt["strategy"], "reason": why}
                continue
            e, atr = float(c[-1]), float(a["atr"][-1])
            return {"fires": True, "regime": reg, "health": hl, "strategy": alt["strategy"], "name": STRATS[alt["strategy"]]["name"], "rule": STRATS[alt["strategy"]]["rule"], "entry": e,
                    "stop": e - alt["stop_atr"] * atr, "target": e + alt["target_atr"] * atr, "hold": alt["hold"], "atr": atr, "bar_ts": int(ts[-1]), "pk": pk, "cls": pk.get("cls")}
    return {"fires": False, "regime": reg, "blocked": blocked, "strategy": first["strategy"], "name": STRATS[first["strategy"]]["name"], "rule": STRATS[first["strategy"]]["rule"], "pk": pk}


def plan_now(aid: str, strat_key: str, price: float) -> dict | None:
    """Plan för en kalenderstrategi INNAN dagens stapel är klar (t.ex. månadsskifte ~20 min före stängning): ingång = aktuell kurs,
    stop/mål/tid enligt profilens värden och ATR från senaste AVSLUTADE stapeln. Samma form som fires(). None om något saknas."""
    pk = for_asset(aid)
    if not pk or not pk.get("validated") or not price or price <= 0:
        return None
    alt = next((x for x in _alts(pk) if x["strategy"] == strat_key), None)
    if not alt:
        return None
    from . import db
    from .marketdata import consistent_suffix
    rows = db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts DESC LIMIT 700", (aid,))[::-1]
    rows, _ = consistent_suffix(rows, "1d")
    rows = _drop_partial(aid, rows)
    if len(rows) < 300:
        return None
    a = arrays(rows)
    atr = float(a["atr"][-1])
    if not np.isfinite(atr) or atr <= 0:
        return None
    e = float(price)
    return {"fires": True, "strategy": strat_key, "name": STRATS[strat_key]["name"], "rule": STRATS[strat_key]["rule"], "entry": e,
            "stop": e - alt["stop_atr"] * atr, "target": e + alt["target_atr"] * atr, "hold": alt["hold"], "atr": atr, "pre_close": True,
            "pk": pk, "cls": pk.get("cls"), "last_bar_ts": int(a["ts"][-1])}


# ------------------------------------------------------------------ integration: signal, plan, hävstångsprodukt
_SIG_CACHE: dict = {}
MAX_SIGNAL_AGE_DAYS = 6          # helg + helgdag ryms; längre än så = datat är inte färskt


def signal_for(aid: str) -> dict | None:
    """Cachad (per senaste stapel) – billig att anropa för hela listan."""
    pk = for_asset(aid)
    if not pk or not pk.get("validated"):
        return None
    from . import db
    last = db.one("SELECT MAX(ts) AS t FROM bars WHERE asset_id=? AND tf='1d'", (aid,))
    key = (last or {}).get("t")
    if key is None or time.time() - key > MAX_SIGNAL_AGE_DAYS * 86400:      # gammal data (källa nere/avnoterad) får aldrig ge köpnotis
        return None
    key = (key, profile_name(), int(time.time() // 900))    # 15-min-hink: dagens stapel kan gå från pågående till avslutad utan att få ny tidsstämpel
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


def expectation(cls: str, key: str, lev: int) -> dict | None:
    eco = (table() or {}).get("economics") or {}
    L = min((1, 3, 5, 10), key=lambda x: abs(x - lev))
    e = eco.get(f"{cls}|{key}|{L}")
    return {**e, "lev": L} if e else None


def evidence_text(pk: dict, key: str | None = None, aid: str | None = None) -> str:
    """Rättvis mätning (fair.py) i stället för den gamla månadsviktade, som var ungefär dubbelt så snäll mot studsen."""
    from . import fair
    cls, key = pk.get("cls"), key or pk.get("strategy")
    own = pk.get("oos") or {}
    sv = lambda x: f"{x:+.2f}".replace(".", ",")
    mine = f"På {pk.get('name', 'den här tillgången')} har den gett snitt {sv(own['mean'] * 100)} % per affär, vinst i {(own.get('win') or 0) * 100:.0f} % ({own.get('n', 0)} affärer). Där ingår marknadens egen uppgång. " if own.get("n") and own.get("mean") is not None else ""
    warn = " Ärligt: valdes efter att vi sett resultatet bland 22 strategier (indikation, inte bevis)" + (", och aktieurvalet är dagens storbolag (överlevnadsbias)" if cls == "aktier" else "") + "."
    return mine + fair.text(cls, key, aid, pk.get("name", "")) + warn
