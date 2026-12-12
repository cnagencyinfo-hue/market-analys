"""BULL-expert: hur ett dagligt hävstångscertifikat (BULL/BEAR "AVA", utfärdare Morgan Stanley) faktiskt beter sig – och när du MÅSTE vara ute.

KÄLLOR (lästa 2026-12-12):
  • Morgan Stanleys produktsidor (etp.morganstanley.com/se/…/product-details/<ISIN>) visar per produkt: Financing Level, Reset Level,
    Daily Leverage, Ratio, Multiplier, Financing Spread p.a. och händelserna "Product Rebalanced – New Values …" och "Product Called".
  • Slutliga villkor (final terms) för BULL GULD-serien: daglig ombalansering till målhävstången; en Reset Event inträffar när underliggande
    är "lower than or equal to" återställningsnivån; därefter sätts värdet till marknadsvärdet "by reference to the unwinding of the Issuer's
    hedging arrangements"; Reset Event Buffer 2 % i den serien; Financing Spread 0–5 %; Certificate Fee 0,5 %; utställaren kan säga upp
    (call) produkten med en bankdags varsel. Värde vid lösen = (pris − finansieringsnivå) / ratio − kostnader, golv 0.
  • Observerade Reset Level / Financing Level på produktsidor: GULD X10 och X4 ≈ 1,02; aktier X2–X5 ≈ 1,04–1,05; AAC X1.5 ≈ 1,15.
    Bufferten är alltså PRODUKTSPECIFIK – läs "Reset Level" på produktsidan (eller ange ISIN i appen). Utan den används en uppskattning.

MEKANIK (det som gör en BULL annorlunda än aktien):
  1. Daglig hävstång: dagens rörelse i underliggande × L. Över flera dagar kedjas dagarna ⇒ "nötning" i hackig marknad.
  2. Finansieringsnivå F = referenspris × (1 − 1/L) efter ombalanseringen. Produktens värde ∝ (U − F). Faller U under dagen stiger
     den EFFEKTIVA hävstången: U/(U − F). Vid −5 % i en X10 är den inte längre 10 utan 20.
  3. Återställning (Reset Event): når U återställningsnivån R = F × (1 + buffert) under dagen ombalanseras produkten DIREKT till nytt
     F. Det som då finns kvar är ca (L − 1) × buffert av dagens startvärde (X10, 2 % ⇒ ca 18 % kvar, alltså −82 %) – och förlusten är
     LÅST: återhämtar sig underliggande samma dag följer produkten med från den nya, mycket lägre nivån.
  4. Handelsfönster: certifikatet handlas bara 08:15–22:00 eller 09:00–17:25 (se hours.py). Utanför fönstret går terminerna/aktien
     fortfarande – men DU kan inte sälja. Ett gap vid nästa öppning går rakt in i produkten × L (och kan passera återställningsnivån).
     Inför helg/helgdag är du låst i 60+ timmar.
  5. Kostnader: spread (bredare nära stängning och när underliggande är stängd), finansiering ≈ (L − 1) × ränta per år, produktavgift.

Allt här är en MODELL för planering och larm. Produktens egen sida hos Avanza/Morgan Stanley är facit.
"""
from __future__ import annotations

import datetime as dt
import math

import numpy as np

from . import hours

LEVS = (1, 1.5, 2, 3, 4, 5, 7, 10, 15, 20)
DEFAULT_BUFFER = {"råvaror": 0.02, "index": 0.03, "aktier": 0.04}       # observerat på produktsidor; uppskattning när ISIN saknas
SELL_MARGIN_MIN = 15                                                     # sälj minst 15 min före stängning: spreaden vidgas och utställaren kan dra priserna
SOURCE = "Morgan Stanley produktsidor + slutliga villkor (BULL GULD-serien), lästa 2026-12-12; produktens egen sida är facit"


# ------------------------------------------------------------------ ren matematik (testbar utan databas)
def levels(u_ref: float, L: float, buffer: float, direction: int = 1) -> dict:
    """Finansierings- och återställningsnivå efter ombalansering vid u_ref. direction 1 = BULL, −1 = BEAR."""
    if not (u_ref > 0 and L >= 1 and 0 <= buffer < 1):
        raise ValueError("ogiltiga parametrar")
    if L == 1:
        return {"financing": 0.0 if direction == 1 else 2 * u_ref, "reset": None, "reset_move_pct": None, "left_at_reset_pct": None, "wipeout_move_pct": -100.0 * direction}
    if direction == 1:
        F = u_ref * (1 - 1 / L)
        R = F * (1 + buffer)
        left = (L - 1) * buffer
    else:
        F = u_ref * (1 + 1 / L)
        R = F * (1 - buffer)
        left = (L + 1) * buffer
    return {"financing": F, "reset": R, "reset_move_pct": (R / u_ref - 1) * 100, "left_at_reset_pct": min(1.0, left) * 100,
            "wipeout_move_pct": (F / u_ref - 1) * 100}


def effective_leverage(u: float, financing: float, direction: int = 1) -> float:
    """Hävstången JUST NU (växer när kursen går emot dig). inf när produkten är värdelös."""
    d = (u - financing) * direction
    return math.inf if d <= 0 else u / d


def value_ratio(u: float, u_ref: float, L: float, direction: int = 1) -> float:
    """Produktens värde nu / värdet vid senaste ombalansering (före kostnader), golv 0."""
    return max(0.0, 1 + direction * L * (u / u_ref - 1))


def decay(L: float, sigma_d: float, days: int, financing_rate_pct: float = 4.0, product_fee_pct: float = 0.5) -> dict:
    """Förväntad kostnad av att HÅLLA en daglig produkt i `days` handelsdagar när underliggande står still i snitt:
    volatilitetsnötning ≈ L(L−1)/2·σ² per dag + finansiering (L−1)·ränta/365·(7/5) + avgift. Andel av insatsen, positiv = kostnad."""
    drag = L * (L - 1) / 2 * sigma_d ** 2
    fin = ((L - 1) * financing_rate_pct + product_fee_pct) / 100 / 365 * 1.4
    per_day = drag + fin
    return {"per_day_pct": per_day * 100, "total_pct": (1 - (1 - per_day) ** days) * 100, "vol_drag_pct_day": drag * 100, "financing_pct_day": fin * 100}


def gap_outcomes(gaps: np.ndarray, L: float, reset_move_pct: float | None, direction: int = 1) -> dict:
    """Vad historiska natt-/helggap hade gjort med produkten (gapet går rakt in, golv −100 %). reset = gapet passerade återställningsnivån."""
    g = np.asarray(gaps, float)
    if len(g) == 0:
        return {"n": 0}
    prod = np.maximum(-1.0, direction * L * g)
    out = {"n": int(len(g)), "p1_pct": float(np.quantile(prod, 0.01) * 100), "p5_pct": float(np.quantile(prod, 0.05) * 100),
           "worst_pct": float(prod.min() * 100), "p_loss10": float((prod <= -0.10).mean()), "p_reset": 0.0}
    if reset_move_pct is not None:
        rm = reset_move_pct / 100
        out["p_reset"] = float(((g <= rm) if direction == 1 else (g >= rm)).mean())
    return out


def max_safe_leverage(gaps: np.ndarray, max_loss_pct: float, buffer: float, direction: int = 1, p_reset_max: float = 0.005) -> float:
    """Högsta hävstång där 1-av-100-gapet inte kostar mer än max_loss_pct av insatsen OCH återställning över natten är ovanlig (< 0,5 %)."""
    ok = 1.0
    for L in LEVS:
        if L == 1:
            continue
        lv = levels(100.0, L, buffer, direction)
        go = gap_outcomes(gaps, L, lv["reset_move_pct"], direction)
        if go.get("n", 0) < 50:
            return ok
        if -go["p1_pct"] <= max_loss_pct and go["p_reset"] < p_reset_max:
            ok = L
        else:
            break
    return ok


def sell_by(window: tuple[dt.time, dt.time], now: dt.datetime | None = None, margin_min: int = SELL_MARGIN_MIN) -> dict:
    """När måste du vara ute om du INTE vill hålla över natten? Och hur länge är du låst om du stannar?"""
    n = (now or dt.datetime.now(hours.TZ)).astimezone(hours.TZ)
    o, c = window
    close_dt = dt.datetime.combine(n.date(), c, hours.TZ)
    open_now = hours.venue_reason(window, n) is None
    d = n.date() + dt.timedelta(days=1)
    while hours._is_trading_day(d):
        d += dt.timedelta(days=1)
    next_open = dt.datetime.combine(d, o, hours.TZ)
    locked_h = (next_open - close_dt).total_seconds() / 3600
    cutoff = close_dt - dt.timedelta(minutes=margin_min)
    weekend = (d - n.date()).days > 1
    why = None
    if weekend:
        skipped = [n.date() + dt.timedelta(days=k) for k in range(1, (d - n.date()).days)]
        hol = [hours.holidays(x.year).get(x) for x in skipped if hours.holidays(x.year).get(x)]
        why = ("helgdag: " + ", ".join(hol)) if hol else "helg"
    return {"open_now": open_now, "close": close_dt.strftime("%H:%M"), "sell_by": cutoff.strftime("%H:%M"),
            "minutes_left": max(0, int((cutoff - n).total_seconds() // 60)) if open_now else None,
            "minutes_to_close": max(0, int((close_dt - n).total_seconds() // 60)) if open_now else None,
            "next_open": next_open.isoformat(), "locked_hours": round(locked_h, 1), "weekend": weekend, "weekend_reason": why}


def best_leverage(table: dict | None, cls: str, skey: str | None, hold: int) -> dict | None:
    """Hävstången med högst tillväxt UTANFÖR testperioden (Lärlabbet, sista 40 %) för den här strategin/klassen och närmaste hålltid.
    Tillväxt = snitt ln(1+resultat) per affär – det som avgör om kapitalet växer när du upprepar samma insats."""
    if not table or not skey:
        return None
    cells = table.get("cells") or {}
    holds = sorted({int(k.split("|")[3]) for k in cells if k.startswith(f"{cls}|{skey}|")})
    if not holds:
        return None
    H = min(holds, key=lambda h: (abs(h - hold), h))
    curve = []
    for L in table.get("levs", []):
        c = cells.get(f"{cls}|{skey}|{L}|{H}|2.0") or cells.get(f"{cls}|{skey}|{L}|{H}|")
        if c and c.get("growth_te") is not None:
            curve.append({"lev": L, "growth_te": c["growth_te"], "mean_te": c.get("mean_te"), "wiped": c.get("wiped"), "n": c.get("n")})
    if not curve:
        return None
    top = max(curve, key=lambda r: r["growth_te"])
    rnd = cells.get(f"{cls}|slump|{top['lev']}|{H}|2.0") or cells.get(f"{cls}|slump|{top['lev']}|{H}|")
    best = top["lev"] if top["growth_te"] > 0 else 1
    half = max(1, int(best // 2)) if best > 1 else 1                                 # halv Kelly: nästan samma tillväxt, mycket mindre svängningar
    return {"hold": H, "curve": curve, "best": best, "half": half, "best_growth_te": top["growth_te"], "random_growth_te": rnd.get("growth_te") if rnd else None,
            "positive": top["growth_te"] > 0}


# ------------------------------------------------------------------ data från databasen
def gaps(asset_id: str, n: int = 1000) -> dict | None:
    """Natt- och helggap i underliggande (öppning / föregående stängning − 1) från dagsstaplarna. None om data saknas eller öppningskurserna är
    opålitliga (källor som sätter öppning = föregående stängning ger konstgjort små gap)."""
    from . import db
    rows = db.q("SELECT ts,o,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts DESC LIMIT ?", (asset_id, n + 1))
    if len(rows) < 120:
        return None
    rows = rows[::-1]
    ts = np.array([r["ts"] for r in rows], dtype=np.int64)
    o = np.array([r["o"] if r["o"] is not None else np.nan for r in rows], float)
    c = np.array([r["c"] if r["c"] is not None else np.nan for r in rows], float)
    g = o[1:] / c[:-1] - 1
    dd = np.diff(ts) / 86400
    ok = np.isfinite(g) & (np.abs(g) < 0.35)
    if ok.sum() < 100 or (np.abs(g[ok]) < 1e-9).mean() > 0.6:
        return None
    week = ok & (dd > 1.5)
    night = ok & (dd <= 1.5)
    return {"night": g[night], "weekend": g[week], "all": g[ok], "n": int(ok.sum())}


def daily_sigma(asset_id: str, n: int = 250) -> float | None:
    from . import db
    rows = db.q("SELECT c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts DESC LIMIT ?", (asset_id, n + 1))
    if len(rows) < 60:
        return None
    c = np.array([r["c"] for r in rows][::-1], float)
    r = c[1:] / c[:-1] - 1
    r = r[np.isfinite(r) & (np.abs(r) < 0.35)]
    return float(r.std()) if len(r) > 30 else None


def _sv(x: float, d: int = 1) -> str:
    return f"{x:,.{d}f}".replace(",", " ").replace(".", ",").replace("-", "−")


def brief(asset_id: str, name: str, cls: str, grp: str | None, yahoo: str | None, L: float, hold_days: int, u_now: float | None = None,
          u_ref: float | None = None, max_loss_pct: float = 25.0, reset_level: float | None = None, financing_level: float | None = None,
          strategy_key: str | None = None, now: dt.datetime | None = None, cfg: dict | None = None) -> dict:
    """Allt en BULL-handlare behöver veta om just den här affären, i klartext + siffror."""
    from . import leverlab
    from .config import load_config
    cfg = cfg or load_config()["paper"]
    window = hours.window_for(grp, yahoo)
    sb = sell_by(window, now)
    est = reset_level is None
    buf = DEFAULT_BUFFER.get(cls, 0.04)
    if reset_level and financing_level and financing_level > 0:
        buf = max(0.0, reset_level / financing_level - 1)
    ref = u_ref or u_now
    lv = levels(ref, L, buf) if (ref and L > 1) else None
    if lv and reset_level and financing_level:
        lv = {**lv, "financing": financing_level, "reset": reset_level, "reset_move_pct": (reset_level / ref - 1) * 100}
    gp = gaps(asset_id)
    sig = daily_sigma(asset_id)
    night = gap_outcomes(gp["night"], L, lv and lv["reset_move_pct"]) if gp else None
    wknd = gap_outcomes(gp["weekend"], L, lv and lv["reset_move_pct"]) if gp and len(gp["weekend"]) >= 30 else None
    safe = max_safe_leverage(gp["all"], max_loss_pct, buf) if gp else None
    dec = decay(L, sig, max(1, hold_days), cfg["financing_rate_pct"], cfg["product_fee_pct"]) if sig else None
    bl = best_leverage(leverlab.table(), cls, strategy_key, hold_days)
    eff = effective_leverage(u_now, lv["financing"]) if (lv and u_now) else None
    to_reset = ((u_now / lv["reset"] - 1) * 100) if (lv and lv["reset"] and u_now) else None

    # beslut: får planen hållas över natten med den här hävstången?
    risky_night = bool(night and night.get("n") and (-night["p1_pct"] > max_loss_pct or night["p_reset"] >= 0.005))
    risky_wknd = bool(wknd and wknd.get("n") and (-wknd["p1_pct"] > max_loss_pct or wknd["p_reset"] >= 0.005))
    intraday_only = L > 1 and (risky_night or (sb["weekend"] and risky_wknd))
    if L <= 1:
        verdict = "Ingen hävstång: ingen återställning, natt och helg påverkar som i aktien."
    elif hold_days <= 0 or intraday_only:
        verdict = (f"Sälj senast {sb['sell_by']} idag. Med x{_sv(L, 0) if L == int(L) else _sv(L)} är risken över natten för stor för din gräns "
                   f"(−{_sv(max_loss_pct, 0)} % av insatsen)" + (f" – välj högst x{_sv(safe, 0) if safe == int(safe) else _sv(safe)} om planen ska hållas i flera dagar." if safe and safe < L else "."))
    else:
        verdict = f"Går att hålla över natten med x{_sv(L, 0) if L == int(L) else _sv(L)} enligt dina regler – men stop skyddar inte mot gap vid öppning."

    pts = []
    if lv:
        pts.append(f"Hela insatsen är borta om {name} faller {_sv(100 / L)} % från referenskursen. Morgan Stanley återställer produkten redan vid "
                   f"{_sv(lv['reset_move_pct'])} % ({'uppskattat – läs Reset Level på produktsidan' if est else 'produktens Reset Level'}): då finns ca "
                   f"{_sv(lv['left_at_reset_pct'], 0)} % av värdet kvar och förlusten är låst, även om kursen vänder samma dag.")
    if eff and math.isfinite(eff) and L > 1 and abs(eff - L) / L > 0.1:
        pts.append(f"Effektiv hävstång just nu: x{_sv(eff)} (inte x{_sv(L, 0)}) – {'kursen har gått emot dig sedan ombalanseringen' if eff > L else 'kursen har gått din väg, hävstången har sjunkit'}.")
    if sb["open_now"]:
        pts.append(f"Certifikatet stänger {sb['close']} – efter det kan du inte sälja förrän nästa öppning ({sb['locked_hours']:.0f} h senare"
                   + (f", {sb['weekend_reason']}" if sb["weekend"] else "") + "). Spreaden vidgas nära stängning: sälj senast " + sb["sell_by"] + " om du inte ska hålla över natten.")
    else:
        pts.append(f"Certifikatet är stängt nu (fönster {window[0].strftime('%H:%M')}–{window[1].strftime('%H:%M')}). Underliggande kan röra sig ändå – du kan inte agera förrän det öppnar.")
    if night and night.get("n"):
        pts.append(f"Över natten: 1 natt av 100 gav −{_sv(-night['p1_pct'], 0)} % eller värre i produkten (x{_sv(L, 0)}), 1 av 20 −{_sv(-night['p5_pct'], 0)} %"
                   + (f"; återställning direkt vid öppning i {_sv(night['p_reset'] * 100)} % av nätterna" if night["p_reset"] > 0 else "") + f" ({night['n']} nätter).")
    if wknd and wknd.get("n"):
        pts.append(f"Över helg: 1 av 100 helger −{_sv(-wknd['p1_pct'], 0)} %, sämsta −{_sv(-wknd['worst_pct'], 0)} % ({wknd['n']} helger).")
    if dec and L > 1:
        pts.append(f"Att hålla kostar: ca {_sv(dec['per_day_pct'], 2)} % per dag vid normal volatilitet (nötning {_sv(dec['vol_drag_pct_day'], 2)} % + finansiering {_sv(dec['financing_pct_day'], 3)} %), "
                   f"ca {_sv(dec['total_pct'])} % på {hold_days} dagar även om {name} står still.")
    if bl:
        if bl["positive"]:
            pts.append(f"Historiskt (Lärlabbet, perioden efter urvalet, {bl['hold']} dagars hållning): högst tillväxt vid x{_sv(bl['best'], 0)}; halva (x{_sv(bl['half'], 0)}) ger nästan samma tillväxt med mycket mindre svängningar.")
        else:
            pts.append(f"Historiskt (Lärlabbet, perioden efter urvalet): ingen hävstång gav växande kapital för den här strategin – hävstång förstorar bara förlusterna.")
    return {"asset_id": asset_id, "lev": L, "hold_days": hold_days, "window": [window[0].strftime("%H:%M"), window[1].strftime("%H:%M")], "sell_by": sb,
            "levels": lv, "reset_estimated": est, "buffer_pct": buf * 100, "effective_leverage": eff if (eff and math.isfinite(eff)) else None,
            "to_reset_pct": to_reset, "night": night, "weekend": wknd, "max_safe_leverage": safe, "decay": dec, "best_leverage": bl,
            "intraday_only": intraday_only, "verdict": verdict, "points": pts, "source": SOURCE}
