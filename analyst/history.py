"""Vad historien visar för en tillgång: avkastning över åren, största fall och återhämtning, trend, säsong och hur daglig hävstång hade gått.
Allt räknas från lagrade dagsdata (inga antaganden om framtiden). Säsongsmönster testas och märks som svaga när de kan vara slump."""
from __future__ import annotations

import time

import numpy as np
import pandas as pd

from . import db
from .config import load_config
from .marketdata import consistent_suffix

MONTHS = ["januari", "februari", "mars", "april", "maj", "juni", "juli", "augusti", "september", "oktober", "november", "december"]
_CACHE: dict[str, tuple[float, dict]] = {}


def _sv(x: float, d: int = 0) -> str:
    return f"{x:,.{d}f}".replace(",", " ").replace(".", ",")


def _pct(x: float, d: int = 0) -> str:
    return f"{x * 100:+,.{d}f} %".replace(",", " ").replace(".", ",")


def leveraged_path(ret: pd.Series, lev: float, cfg: dict) -> pd.Series:
    """Dagligen ombalanserad produkt: kedjad avkastning minus finansiering/avgift. Värdet kan inte bli negativt (totalförlust)."""
    cost = ((lev - 1) * cfg["financing_rate_pct"] + (cfg["product_fee_pct"] if lev > 1 else 0)) / 100 / 252
    eq, out = 1.0, []
    for r in ret.values:
        eq *= max(0.0, 1 + lev * r - cost)
        out.append(eq)
    return pd.Series(out, index=ret.index)


def build(asset_id: str) -> dict:
    hit = _CACHE.get(asset_id)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    rows = db.q("SELECT ts,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts", (asset_id,))
    rows, _ = consistent_suffix([{"ts": r["ts"], "c": r["c"]} for r in rows], "1d")
    if len(rows) < 500:
        return {"ok": False, "asset_id": asset_id, "error": "För lite historik ännu"}
    s = pd.Series([r["c"] for r in rows], index=pd.to_datetime([r["ts"] for r in rows], unit="s").normalize())
    s = s[~s.index.duplicated(keep="last")]
    ret = s.pct_change().dropna()
    ret = ret.mask(ret.abs() > 0.35, 0.0)                                   # dataglapp/kontraktsrullning
    n_years = len(s) / 252
    out: dict = {"ok": True, "asset_id": asset_id, "from": str(s.index[0].date()), "to": str(s.index[-1].date()), "years": round(n_years, 1)}
    facts: list[dict] = []

    # --- avkastning över åren
    tot = {}
    for y in (1, 3, 5, 10):
        if len(s) > 252 * y:
            t = float(s.iloc[-1] / s.iloc[-1 - 252 * y] - 1)
            tot[str(y)] = {"total": t, "per_year": float((1 + t) ** (1 / y) - 1)}
    out["returns"] = tot
    if tot:
        parts = [f"{y} år: {_pct(v['total'])}" for y, v in tot.items() if y in ("1", "5", "10") or (y == "3" and "5" not in tot)]
        facts.append({"icon": "📈", "text": "Avkastning – " + ", ".join(parts)})

    # --- största fall och återhämtning
    eq = s / s.cummax() - 1
    trough = eq.idxmin()
    peak = s[:trough].idxmax()
    after = s[trough:]
    rec = after[after >= s[peak]]
    rec_days = int((rec.index[0] - trough).days) if len(rec) else None
    out["max_drawdown"] = {"pct": float(eq.min()), "peak": str(peak.date()), "trough": str(trough.date()), "recovery_days": rec_days}
    rec_txt = f"tog {_sv(rec_days / 30.4, 0)} månader att komma tillbaka" if rec_days is not None else "har ännu inte kommit tillbaka"
    facts.append({"icon": "📉", "text": f"Största fallet: {_pct(float(eq.min()))} ({peak:%Y-%m} → {trough:%Y-%m}), {rec_txt}"})
    cur = float(eq.iloc[-1])
    out["current_drawdown"] = cur
    if cur < -0.03:
        facts.append({"icon": "📍", "text": f"Just nu {_sv(abs(cur) * 100, 0)} % under tidigare toppen (för {(s.index[-1] - s.idxmax()).days} dagar sedan)"})
    else:
        facts.append({"icon": "📍", "text": "Just nu nära sin högsta nivå någonsin"})

    # --- kalenderår
    ye = s.groupby(s.index.year).last()
    yr = ye.pct_change().dropna()
    if len(yr) >= 3:
        full = yr.iloc[:-1] if s.index[-1].month < 12 or s.index[-1].day < 25 else yr
        out["years_table"] = {str(k): float(v) for k, v in yr.items()}
        worst = full.idxmin()
        facts.append({"icon": "🗓", "text": f"Plus {int((full > 0).sum())} av {len(full)} hela år. Sämsta året {worst}: {_pct(float(full.min()))}, bästa {full.idxmax()}: {_pct(float(full.max()))}"})

    # --- trend
    sma = s.rolling(200).mean()
    ok = sma.notna()
    above = (s > sma)[ok]
    share = float(above.mean())
    last_cross = above[above != above.iloc[-1]].index[-1] if (above != above.iloc[-1]).any() else None
    since = (s.index[-1] - last_cross).days if last_cross is not None else None
    out["trend"] = {"above_sma200_now": bool(above.iloc[-1]), "share_time_above": share, "days_in_regime": since}
    facts.append({"icon": "🧭", "text": f"{'Över' if above.iloc[-1] else 'Under'} sitt 200-dagarssnitt sedan {since} dagar. Historiskt har den legat över {_sv(share * 100, 0)} % av tiden"})

    # --- säsong (kalendermånad). Testas: med 12 månader är några \"tendenser\" ofta bara slump.
    m = s.resample("ME").last().pct_change().dropna()
    seas = {}
    for k in range(1, 13):
        v = m[m.index.month == k]
        if len(v) >= 5 and v.std() > 0:
            seas[k] = {"month": MONTHS[k - 1], "n": int(len(v)), "mean": float(v.mean()), "hit": float((v > 0).mean()), "t": float(v.mean() / (v.std() / np.sqrt(len(v))))}
    out["seasonality"] = seas
    if seas:
        best = max(seas.values(), key=lambda x: x["mean"])
        worst_m = min(seas.values(), key=lambda x: x["mean"])
        strong = abs(best["t"]) >= 2.8 or abs(worst_m["t"]) >= 2.8                 # grov korrigering för 12 tester
        facts.append({"icon": "🌤", "text": f"Starkast i {best['month']} (snitt {_pct(best['mean'], 1)}, plus {round(best['hit'] * best['n'])} av {best['n']} år), svagast i {worst_m['month']} ({_pct(worst_m['mean'], 1)}). "
                                           + ("Ovanligt tydligt mönster, men historik är ingen garanti." if strong else "Svagt mönster – kan lika gärna vara slump.")})
        out["seasonality_strong"] = bool(strong)

    # --- hur daglig hävstång hade gått under samma period
    cfg = load_config()["paper"]
    lev = {}
    for L in (2, 5, 10):
        p = leveraged_path(ret, L, cfg)
        lev[str(L)] = {"max_dd": float((p / p.cummax() - 1).min()), "total": float(p.iloc[-1] - 1), "wiped": bool(p.min() < 0.02)}
    out["leveraged"] = lev
    facts.append({"icon": "⚠", "text": "Med daglig hävstång hade största fallet blivit: " + ", ".join(f"x{L} {_pct(v['max_dd'])}" for L, v in lev.items()) + (" – nästan allt borta" if lev["10"]["wiped"] else "")})
    out["daily_vol"] = float(ret.tail(252).std() * np.sqrt(252))
    out["facts"] = facts
    _CACHE[asset_id] = (time.time(), out)
    return out
