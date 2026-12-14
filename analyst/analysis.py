"""Analys, handelsplan och historisk validering.

Viktigt: `score` är en heuristisk styrkepoäng (0-100), INTE en statistisk sannolikhet.
Den empiriska träffbilden kommer från `backtest()` och är in-sample för just dessa regler.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import context as ctxmod
from .indicators import add_indicators, cluster_levels, pivots

MIN_BARS = 220
MAX_SCORE = 90.0

ENTRY = "MÖJLIG ENTRY"
WATCH = "BEVAKA"
WAIT = "AVVAKTA"
NOBUY = "KÖP INTE"


def _levels(d: pd.DataFrame, i: int):
    highs, lows = pivots(d, i)
    atr = float(d["atr"].iloc[i])
    lv = cluster_levels([p for _, p in highs] + [p for _, p in lows], tol=0.75 * atr)
    close = float(d["close"].iloc[i])
    sup = sorted([x for x in lv if x[0] < close], key=lambda x: -x[0])  # närmast först
    res = sorted([x for x in lv if x[0] > close], key=lambda x: x[0])
    return sup, res, lows


DEFAULT_PARAMS = {"score_entry": 65.0, "rr_entry": 2.0, "score_watch": 45.0}


def classify(score: float, confirmed: bool, rr_net: float, downtrend: bool, rsi_v: float, P: dict) -> str:
    """Beslutsregeln, utbruten så att forskningsmodulen kan pröva parametrar utan att räkna om analysen."""
    if rr_net < 1.5 or rsi_v > 75:
        return NOBUY if rsi_v > 75 or (downtrend and score < 30) else WAIT
    if score >= P["score_entry"] and confirmed and rr_net >= P["rr_entry"] and not downtrend:
        return ENTRY
    if score >= P["score_watch"]:
        return WATCH
    if downtrend and score < 30:
        return NOBUY
    return WAIT


def evaluate(d: pd.DataFrame, i: int, cost_pct: float = 0.10, capital: float = 0.0, risk_pct: float = 1.0, params: dict | None = None) -> dict:
    """Analysera bar `i` i ett DataFrame som redan har indikatorer."""
    P = {**DEFAULT_PARAMS, **(params or {})}
    row = d.iloc[i]
    close, atr_v = float(row["close"]), float(row["atr"])
    sup, res, lows = _levels(d, i)
    pts: list[tuple[str, float, str]] = []  # (komponent, poäng, motivering)
    against: list[str] = []

    # 1. Trend (20)
    sma200_rising = d["sma200"].iloc[i] > d["sma200"].iloc[i - 20]
    uptrend = close > row["sma200"] and row["sma50"] > row["sma200"]
    downtrend = close < row["sma200"] and row["sma50"] < row["sma200"]
    if close > row["sma200"] and sma200_rising:
        pts.append(("Trend", 20, "Pris över stigande SMA200 – långsiktig upptrend."))
    elif close > row["sma200"]:
        pts.append(("Trend", 10, "Pris över SMA200 men SMA200 är inte stigande."))
    else:
        against.append("Pris under SMA200 – motström mot långsiktig trend.")

    # 2. Läge: stöd/återtest eller utbrott (20)
    near_sup = bool(sup) and (close - sup[0][0]) <= 1.0 * atr_v
    touched = bool(sup) and float(d["low"].iloc[i - 2 : i + 1].min()) <= sup[0][0] + 0.25 * atr_v
    vol_conf = bool(row["has_volume"]) and row["vol_ratio"] > 1.2
    breakout = close > row["hh20"] and (vol_conf or not row["has_volume"])
    if breakout:
        pts.append(("Läge", 20 if vol_conf else 14, "Utbrott över 20-dagars högsta" + (" på förhöjd volym." if vol_conf else " (ingen volymdata att bekräfta med).")))
    elif near_sup and touched:
        pts.append(("Läge", 20, f"Återtest av stöd ≈ {sup[0][0]:.2f} ({sup[0][1]} beröringar)."))
    elif uptrend and abs(close - row["sma50"]) <= 1.0 * atr_v:
        pts.append(("Läge", 12, "Pullback mot SMA50 i upptrend."))
    else:
        against.append("Inte nära tydligt stöd/utbrottsläge – entry vore mitt i intet.")

    # 3. Momentum: RSI-återhämtning / positiv divergens (20)
    r = d["rsi"]
    rsi_recover = r.iloc[i - 10 : i].min() < 40 and r.iloc[i] > 40 and r.iloc[i] > r.iloc[i - 3]
    bull_div = False
    if len(lows) >= 2:
        (j1, p1), (j2, p2) = lows[-2], lows[-1]
        if i - j2 <= 30 and j2 - j1 <= 80 and p2 <= p1 * 1.002 and r.iloc[j2] > r.iloc[j1] + 2:
            bull_div = True
    m = 0.0
    why = []
    if rsi_recover:
        m += 12
        why.append("RSI återhämtar sig från <40")
    if bull_div:
        m += 8
        why.append("positiv divergens (lägre botten i pris, högre i RSI)")
    if not m and 45 <= r.iloc[i] <= 65 and r.iloc[i] > r.iloc[i - 3]:
        m, why = 8, ["RSI i hälsosam zon och stigande"]
    if m:
        pts.append(("Momentum", min(m, 20), "; ".join(why)[0].upper() + "; ".join(why)[1:] + "."))
    else:
        against.append("Ingen momentumbekräftelse i RSI.")

    # 4. MACD (15)
    h = d["macd_hist"]
    cross = h.iloc[i] > 0 >= h.iloc[i - 3 : i].min()
    if cross:
        pts.append(("MACD", 15, "MACD-histogram har vänt upp över noll senaste 3 barerna."))
    elif h.iloc[i] < 0 and h.iloc[i] > h.iloc[i - 1] > h.iloc[i - 2]:
        pts.append(("MACD", 8, "MACD-histogram stiger (avtagande negativt momentum)."))
    else:
        against.append("MACD ger ingen köpbekräftelse.")

    # 5. Volym (10)
    if row["has_volume"]:
        w = d.iloc[i - 9 : i + 1]
        up_v = w.loc[w["close"] > w["open"], "volume"].sum()
        dn_v = w.loc[w["close"] <= w["open"], "volume"].sum()
        if close > d["close"].iloc[i - 1] and vol_conf:
            pts.append(("Volym", 10, "Uppdag på förhöjd volym."))
        elif up_v > 1.2 * dn_v:
            pts.append(("Volym", 5, "Köpvolym dominerar senaste 10 dagarna."))
        else:
            against.append("Volymen stöder inte uppgång.")
    else:
        against.append("Ingen volymdata för denna tillgång – volymanalys utelämnad.")

    # 6. Föregående dagar & gap (5)
    cx = ctxmod.build(d, i)
    if cx["close_type"] == "stark":
        pts.append(("Föregående dag", 5 if uptrend else 3, f"Stängde nära dagens högsta (CLV {cx['today_clv']:+.2f}) – köpare höll i sig in i stängningen."))
    elif cx["close_type"] == "svag":
        against.append(f"Svag stängning nära dagens lägsta (CLV {cx['today_clv']:+.2f}) – risk för nedgap vid nästa öppning.")
    ng = cx["next_gap"]
    if ng["bucket_mean_pct"] is not None:
        pts_txt = f"Efter {cx['close_type']} stängning har nästa öppning historiskt gappat {ng['bucket_mean_pct']:+.2f}% i snitt (n={ng['bucket_n']})."
        (against if ng["bucket_mean_pct"] < 0 else []).append(pts_txt) if ng["bucket_mean_pct"] < 0 else None
    raw = sum(p for _, p, _ in pts)
    penalty = 0.0
    if r.iloc[i] > 75:
        penalty += 15
        against.append(f"RSI {r.iloc[i]:.0f} – överköpt, hög risk att köpa nu.")
    if close > row["sma50"] + 3 * atr_v:
        penalty += 10
        against.append("Priset är långt över SMA50 – utsträckt.")
    score = max(0.0, min(100.0, (raw - penalty) / MAX_SCORE * 100))

    # ---- Handelsplan ----
    confirmed = bool(breakout or cross or (rsi_recover and close > float(d["high"].iloc[i - 1])))
    plan = _plan(close, atr_v, sup, res, confirmed, cost_pct, capital, risk_pct)
    sd = (plan["entries"][0]["price"] - plan["stop"]) / plan["entries"][0]["price"]
    sgp = ctxmod.stop_gap_prob(cx, sd)
    plan["gap"] = {"stop_dist_pct": sd * 100, "p_gap_through_stop_all": sgp["all"], "p_gap_through_stop_weekend": sgp["weekend"],
                   "weekend_p5_pct": ng["weekend_p5_pct"], "all_p5_pct": ng["all_p5_pct"]}
    if cx["next_is_weekend"]:
        wp5 = ng["weekend_p5_pct"]
        against.append("Fredag – helgen ligger framför: stop kan inte skydda över stängd marknad."
                       + (f" Historiskt gappar 5 % av måndagsöppningar mer än {wp5:.2f}% nedåt (n={ng['weekend_n']}); stop-avståndet är {sd * 100:.2f}%"
                          + (f" och {sgp['weekend'] * 100:.1f}% av helgöppningar har gappat förbi det." if sgp["weekend"] is not None else ".") if wp5 is not None else ""))
    status = classify(score, confirmed, plan["rr_net"], bool(downtrend), float(r.iloc[i]), P)
    against.append("Makro, nyheter och fundamenta är INTE verifierade av detta verktyg – kontrollera manuellt.")

    return {
        "close": close, "atr": atr_v, "status": status, "score": round(score, 1),
        "uptrend": bool(uptrend), "downtrend": bool(downtrend),
        "rsi": float(r.iloc[i]), "sma50": float(row["sma50"]), "sma200": float(row["sma200"]),
        "supports": sup[:3], "resistances": res[:3],
        "reasons": [(n, p, t) for n, p, t in pts], "against": against, "plan": plan, "confirmed": confirmed, "raw_rsi": float(r.iloc[i]), "ctx": ctxmod.public(cx),
    }


def _plan(close, atr_v, sup, res, confirmed, cost_pct, capital, risk_pct):
    if not (atr_v and atr_v == atr_v and atr_v > 0):                  # stillastående kurs (platt serie): undvik division med noll
        atr_v = max(abs(close) * 0.001, 1e-9)
    s0 = sup[0][0] if sup else None
    pullback = (s0 + 0.3 * atr_v) if (s0 is not None and s0 < close - 0.3 * atr_v) else close - 1.0 * atr_v
    entry = close if confirmed else pullback  # bekräftad: entry nu; annars limit vid återtestnivån
    ref = s0 if (s0 is not None and s0 < entry) else entry - 2 * atr_v
    stop = ref - 0.5 * atr_v
    stop = min(max(stop, entry - 3 * atr_v), entry - 1.0 * atr_v)  # stop 1–3 ATR under entry
    risk = entry - stop
    if confirmed:  # delad entry: andra nivån vid återtest men aldrig nära stop
        second = min(max(pullback, stop + 0.4 * risk), entry - 0.25 * risk)
        entries = [{"price": entry, "share": 0.6}, {"price": second, "share": 0.4}]
    else:
        entries = [{"price": entry, "share": 1.0}]
    t_res = [p for p, _ in res if p >= entry + 1.5 * risk]
    if t_res:
        t1, t1_src = t_res[0], "motståndsnivå"
    else:  # ingen tydlig nivå: realistiskt ATR-tak så målet inte blir fantasi
        t1, t1_src = entry + min(2 * risk, 3.5 * atr_v), "ATR-baserat (ingen tydlig motståndsnivå)"
    t2c = [p for p in t_res if p > t1 * 1.005]
    t2 = t2c[0] if t2c else max(entry + min(3.5 * risk, 6 * atr_v), t1 + 1.0 * atr_v)
    cost = entry * cost_pct / 100
    rr1 = (t1 - entry) / risk
    rr_net = (t1 - entry - cost) / (risk + cost)
    days = (t1 - entry) / (0.5 * atr_v)
    horizon = "några dagar" if days <= 7 else "veckor" if days <= 25 else "längre (månader)"
    plan = {
        "entries": entries, "stop": stop, "t1": t1, "t1_src": t1_src, "t2": t2,
        "risk_per_unit": risk, "rr1": rr1, "rr_net": rr_net, "rr2": (t2 - entry) / risk,
        "cost_pct": cost_pct, "horizon": horizon, "horizon_bars": int(min(max(days * 1.5, 5), 60)),
    }
    if capital > 0:
        units = min(capital * risk_pct / 100 / risk, capital / entry)
        plan.update(units=units, position_value=units * entry, max_loss=units * risk)
    return plan


def prepare(df: pd.DataFrame) -> pd.DataFrame:
    return add_indicators(df)


def analyze(df: pd.DataFrame, cfg_risk: dict | None = None, with_backtest: bool = True) -> dict:
    cfg_risk = cfg_risk or {}
    d = prepare(df)
    if len(d) < MIN_BARS:
        raise ValueError(f"För kort historik ({len(d)} barer, behöver {MIN_BARS}).")
    a = evaluate(d, len(d) - 1, cfg_risk.get("cost_pct", 0.10), cfg_risk.get("capital", 0.0), cfg_risk.get("risk_pct", 1.0))
    a["last_bar"] = d.index[-1]
    a["partial_bar"] = d.index[-1].date() >= pd.Timestamp.now(tz="UTC").date()
    if with_backtest:
        bt = a["backtest"] = backtest(d, cfg_risk.get("cost_pct", 0.10))
        if a["status"] in (ENTRY, WATCH) and bt["n"] >= 8 and bt["avg_R"] < 0:
            a["against"].insert(0, f"Samma regler har historiskt förlorat på denna tillgång (n={bt['n']}, snitt {bt['avg_R']:+.2f}R) – nedgraderad.")
            a["status"] = WAIT
    return a


# ---------------- Historisk validering ----------------

def _simulate(d: pd.DataFrame, i: int, plan: dict, horizon: int = 30):
    entry, stop, t1 = plan["entries"][0]["price"], plan["stop"], plan["t1"]
    risk = entry - stop
    cost_r = entry * plan["cost_pct"] / 100 / risk
    last = min(len(d) - 1, i + horizon)
    if i + 1 > len(d) - 1:
        return None
    for j in range(i + 1, last + 1):
        lo, hi, op = d["low"].iloc[j], d["high"].iloc[j], d["open"].iloc[j]
        if op <= stop:  # gap förbi stop: fyllning på öppningskursen, sämre än planerat
            return {"out": "STOP", "R": (op - entry) / risk - cost_r, "j": j, "exit": float(op), "gap": True}
        if op >= t1:    # gap över målet: fyllning på öppningen
            return {"out": "T1", "R": (op - entry) / risk - cost_r, "j": j, "exit": float(op), "gap": True}
        if lo <= stop:  # stop först om båda nås samma dag (konservativt)
            return {"out": "STOP", "R": -1.0 - cost_r, "j": j, "exit": float(stop)}
        if hi >= t1:
            return {"out": "T1", "R": (t1 - entry) / risk - cost_r, "j": j, "exit": float(t1)}
    if last - i < horizon:
        return None  # ofullständig, räkna inte
    return {"out": "TIMEOUT", "R": (d["close"].iloc[last] - entry) / risk - cost_r, "j": last, "exit": float(d["close"].iloc[last])}


def entry_possible(d: pd.DataFrame) -> np.ndarray:
    """Nödvändiga villkor för status ENTRY, räknade för alla barer på en gång (billigt). ENTRY kräver `confirmed`, inte nedtrend och RSI ≤ 75 (se `classify` och
    `evaluate`). Barer som inte klarar det kan aldrig bli ENTRY – backtesten hoppar över dem utan att fråga hela analysen. Samma villkor som i `evaluate`, så
    resultatet är identiskt (verifieras i tester), men ~5x snabbare – det var det som åt CPU vid kallstart på gratis-servern."""
    c, hi = d["close"], d["high"]
    s50, s200, r, hist = d["sma50"], d["sma200"], d["rsi"], d["macd_hist"]
    hv = d["has_volume"].astype(bool)
    vol_conf = hv & (d["vol_ratio"] > 1.2)
    breakout = (c > d["hh20"]) & (vol_conf | ~hv)
    cross = (hist > 0) & (0 >= hist.shift(1).rolling(3, min_periods=1).min())
    rec = (r.shift(1).rolling(10, min_periods=1).min() < 40) & (r > 40) & (r > r.shift(3))
    confirmed = breakout | cross | (rec & (c > hi.shift(1)))
    downtrend = (c < s200) & (s50 < s200)
    return (confirmed & ~downtrend & ~(r > 75)).fillna(False).to_numpy(dtype=bool)


def backtest(d: pd.DataFrame, cost_pct: float = 0.10, horizon: int = 30, cooldown: int = 10, params: dict | None = None) -> dict:
    res, i = [], MIN_BARS
    poss = entry_possible(d)
    while i < len(d) - 1:
        if not poss[i]:
            i += 1
            continue
        a = evaluate(d, i, cost_pct, params=params)
        if a["status"] == ENTRY:
            o = _simulate(d, i, a["plan"], horizon)
            if o:
                res.append(o)
                i += cooldown
                continue
        i += 1
    n = len(res)
    if not n:
        return {"n": 0}
    R = np.array([o["R"] for o in res])
    return {
        "n": n, "hit_t1": sum(o["out"] == "T1" for o in res) / n,
        "stopped": sum(o["out"] == "STOP" for o in res) / n,
        "timeout": sum(o["out"] == "TIMEOUT" for o in res) / n,
        "avg_R": float(R.mean()), "horizon": horizon,
    }
