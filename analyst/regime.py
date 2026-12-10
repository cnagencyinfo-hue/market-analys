"""Marknadsregim per dag, endast med information t.o.m. dagen (ingen framtidsläcka).

Trend: 100-dagarsavkastning relativt normal rörelse (z). Volatilitet: dagens EWMA-vol jämfört med de senaste 504 dagarna (percentil).
Etiketter: "upp|ned|sidled" + "lugn|orolig".
"""
from __future__ import annotations
import numpy as np
import pandas as pd

TRENDS = ("ned", "sidled", "upp")
VOLS = ("lugn", "orolig")
Z_TREND = 0.6
VOL_HI = 0.70


def labels(a: dict) -> dict:
    c, r = a["c"], a["r"]
    n = len(c)
    ev = pd.Series(r ** 2).ewm(alpha=0.06, adjust=False).mean().values        # EWMA-varians (lam 0,94) inkl. dagens
    sd = np.sqrt(np.maximum(ev, 1e-12))
    ret100 = np.full(n, np.nan); ret100[100:] = np.log(c[100:] / c[:-100])
    z = ret100 / (sd * np.sqrt(100))
    rank = pd.Series(sd).rolling(504, min_periods=120).rank(pct=True).values
    trend = np.where(z > Z_TREND, 2, np.where(z < -Z_TREND, 0, 1)).astype(int)
    vol = (rank >= VOL_HI).astype(int)
    ok = np.isfinite(z) & np.isfinite(rank)
    return {"trend": trend, "vol": vol, "ok": ok, "z": z, "vol_rank": rank}


def name(t: int, v: int) -> str:
    return f"{TRENDS[t]}|{VOLS[v]}"


def current(a: dict) -> dict | None:
    L = labels(a)
    i = len(a["c"]) - 1
    if not L["ok"][i]:
        return None
    t, v = int(L["trend"][i]), int(L["vol"][i])
    txt = {"upp": "uppåtrend", "ned": "nedåtrend", "sidled": "sidledes"}[TRENDS[t]] + (", orolig marknad" if v else ", lugn marknad")
    return {"regime": name(t, v), "trend": TRENDS[t], "vol": VOLS[v], "text": txt, "z": float(L["z"][i]), "vol_rank": float(L["vol_rank"][i])}


# Regler som blockerar en strategi i regimer där den haft NEGATIVT överskott mot slump i både första och andra halvan av historiken.
# Valda efter att ha sett data (indikation, inte bevis) och bara som blockering – aldrig som extra köpsignal.
BLOCK = {
    ("aktier", "bb_studs"): {"trend": {"ned"}, "vol": set()},          # att köpa dippar i nedtrend: -1,1 % / -2,5 % mot slump (få affärer)
    ("index", "bb_studs"): {"trend": {"ned"}, "vol": {"orolig"}},      # nedtrend och orolig marknad: negativt/noll överskott i båda halvorna
}


def blocked(cls: str, key: str, reg: dict | None) -> str | None:
    rule = BLOCK.get((cls, key))
    if not rule or not reg:
        return None
    if reg["trend"] in rule["trend"]:
        return f"Marknadsläget är {reg['text']} – strategin har historiskt förlorat mot slump i just det läget."
    if reg["vol"] in rule["vol"]:
        return f"Marknadsläget är {reg['text']} – strategin har historiskt inte haft någon fördel i orolig marknad."
    return None
