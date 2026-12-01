"""Ritningsmotor: översätter analysmotorns resultat till ritobjekt för en specifik tillgångs chart.

Varje objekt bär asset_id. Fronten vägrar rita objekt vars asset_id inte matchar aktiv chart.
Allt är deterministiskt beräknat från verifierade barer – inget genereras av språkmodellen.
"""
from __future__ import annotations

import numpy as np

from .indicators import pivots

# Konsekvent färgsemantik (nycklar används av fronten)
COLORS = {"entry": "#4f9dff", "stop": "#ff5c6c", "target": "#2ecc8f", "support": "#27b5a6", "resistance": "#f0a24a",
          "trend": "#b58cff", "prevday": "#6f819e", "breakout": "#ffd166", "confirm": "#ffd166", "invalid": "#ff5c6c"}


def _line(asset_id, id_, kind, label, price, color, style="solid", width=1, extra=None):
    o = {"asset_id": asset_id, "id": id_, "type": "hline", "kind": kind, "label": label, "price": float(price),
         "color": color, "style": style, "width": width}
    if extra:
        o.update(extra)
    return o


def _trendlines(d, i, asset_id, atr):
    out = []
    highs, lows = pivots(d, i, w=4, lookback=160)
    t = (d.index.view("int64") // 10**9) if hasattr(d.index, "view") else d.index.astype("int64") // 10**9
    t = np.asarray(d.index.astype("int64") // 10**9) if t is None else np.asarray(t)
    close = d["close"].values
    # stödtrendlinje: två senaste stigande bottnar
    if len(lows) >= 2:
        (j1, p1), (j2, p2) = lows[-2], lows[-1]
        if p2 > p1 and j2 - j1 >= 8:
            slope = (p2 - p1) / (j2 - j1)
            seg = close[j1:i + 1]
            line = p1 + slope * (np.arange(j1, i + 1) - j1)
            if (seg >= line - 0.5 * atr).all():  # ingen bar har stängt tydligt under linjen
                pe = p1 + slope * (i - j1)
                out.append({"asset_id": asset_id, "id": "trend_up", "type": "trend", "kind": "trend",
                            "label": "Stödtrendlinje (stigande bottnar)", "color": COLORS["trend"], "style": "solid", "width": 1,
                            "points": [{"t": int(t[j1]), "p": float(p1)}, {"t": int(t[i]), "p": float(pe)}], "price_now": float(pe)})
    if len(highs) >= 2:
        (j1, p1), (j2, p2) = highs[-2], highs[-1]
        if p2 < p1 and j2 - j1 >= 8:
            slope = (p2 - p1) / (j2 - j1)
            seg = close[j1:i + 1]
            line = p1 + slope * (np.arange(j1, i + 1) - j1)
            if (seg <= line + 0.5 * atr).all():
                pe = p1 + slope * (i - j1)
                out.append({"asset_id": asset_id, "id": "trend_down", "type": "trend", "kind": "trend",
                            "label": "Motståndstrendlinje (fallande toppar)", "color": COLORS["trend"], "style": "dashed", "width": 1,
                            "points": [{"t": int(t[j1]), "p": float(p1)}, {"t": int(t[i]), "p": float(pe)}], "price_now": float(pe)})
    return out


def build(d, a: dict, asset_id: str) -> list[dict]:
    i = len(d) - 1
    atr = a["atr"]
    out: list[dict] = []
    for n, (p, touches) in enumerate(a["supports"], 1):
        out.append(_line(asset_id, f"support_{n}", "support", f"Stöd {n} ({touches} ber.)", p, COLORS["support"], "dotted",
                         extra={"strength": touches}))
    for n, (p, touches) in enumerate(a["resistances"], 1):
        out.append(_line(asset_id, f"resistance_{n}", "resistance", f"Motstånd {n} ({touches} ber.)", p, COLORS["resistance"], "dotted",
                         extra={"strength": touches}))
    out += _trendlines(d, i, asset_id, atr)
    pd_ = a.get("ctx", {}).get("last_days") or []
    if pd_:
        y = pd_[-1]
        for k, lab in (("h", "Föreg. dag högsta"), ("l", "Föreg. dag lägsta"), ("c", "Föreg. dag stängning")):
            out.append(_line(asset_id, f"prev_{k}", "prevday", lab, y[k], COLORS["prevday"], "dotted", 1, {"date": y["date"]}))
    if a["status"] in ("MÖJLIG ENTRY", "BEVAKA"):
        p = a["plan"]
        es = [e["price"] for e in p["entries"]]
        lo, hi = (min(es) - (0.25 * atr if len(es) == 1 else 0.1 * atr), max(es) + (0.25 * atr if len(es) == 1 else 0.1 * atr))
        out.append({"asset_id": asset_id, "id": "entry_zone", "type": "zone", "kind": "entry", "label": "Entry-zon",
                    "p1": float(lo), "p2": float(hi), "color": COLORS["entry"], "entries": [float(x) for x in es]})
        out.append(_line(asset_id, "stop", "stop", "Stop-loss", p["stop"], COLORS["stop"], "solid", 2))
        out.append(_line(asset_id, "t1", "target", "Target 1", p["t1"], COLORS["target"], "solid", 2, {"src": p["t1_src"]}))
        out.append(_line(asset_id, "t2", "target", "Target 2", p["t2"], COLORS["target"], "dashed", 1))
        # bekräftelsenivå = över senaste stängda barens high (samma villkor som motorn använder)
        conf = float(d["high"].iloc[i])
        if a["status"] == "BEVAKA":
            out.append(_line(asset_id, "confirm", "confirm", "Bekräftelse: stängning över", conf, COLORS["confirm"], "dashed"))
        if a["resistances"]:
            out.append(_line(asset_id, "breakout", "breakout", "Utbrottsnivå", a["resistances"][0][0], COLORS["breakout"], "dashed"))
    return out
