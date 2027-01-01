"""Rättvis bevisning: hur mycket bättre är en köpsignal än en slumpdag i SAMMA tillgång och SAMMA trendläge?

Den äldre mätningen (strategies.class_evidence) viktade varje månad lika, köpte på signaldagens stängning och jämförde en signal som kräver uppåttrend
med slumpdagar i alla lägen. Det gav för fina siffror. Här i stället:
  * varje affär räknas lika mycket, med handelsprofilens utgångar (max 7 dagar)
  * köp på nästa öppning (månadsskifte: stängningen, den notisen kommer före stängning)
  * slumpdagar = alla dagar i samma tillgång, samma årtionde och samma trendläge (årsvis jämförelse gynnar dippar: året innehåller själva fallet)
  * 95 %-intervall genom att dra hela kalendermånader (marknader rör sig ihop)
  * lögndetektor: samma mätning på kurser med omkastad ordning, där ingen fördel finns. Den ska ge ungefär noll.
Siffrorna räknas på hela historiken med tools/fair_evidence.py och ligger i static_data/fair.json."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from . import playbook, strategies

FILE = Path(__file__).resolve().parent / "static_data" / "fair.json"
CALENDAR = ("manadsskifte",)                     # notisen kommer före stängning: stängningskursen går att få
NEEDS_TREND = ("bb_studs", "djup_dipp")          # signalen kräver kurs över 200-dagarssnittet
_C: dict = {"v": None}


def day_returns(a: dict, alt: dict, cfg: dict, E: np.ndarray) -> np.ndarray:
    """Avkastning x1 efter kostnad för köp från signaldagarna E, med den kurs man faktiskt kan få."""
    kx, px = playbook.exits(a, E, alt["stop_atr"], alt["target_atr"], alt["hold"])
    r = np.asarray(playbook.product_returns(a, playbook.lev_tables(a)[1], 1, E, kx, px, cfg), float)
    return r if alt["strategy"] in CALENDAR else (1 + r) * a["c"][E] / a["o"][E + 1] - 1


def excess(a: dict, alt: dict, cfg: dict) -> np.ndarray:
    """Per affär: (månad, avkastning, avkastning minus slumpdag i samma årtionde och trendläge, tidsstämpel)."""
    n, h = len(a["c"]), alt["hold"]
    jump = np.r_[0, np.cumsum(np.abs(np.r_[0.0, a["c"][1:] / a["c"][:-1] - 1]) > 0.35)]                    # dataglapp/felkurs inne i affären: räkna inte
    E0 = np.arange(252, n - h - 1)
    E0 = E0[np.isfinite(a["atr"][E0]) & (jump[E0 + h + 1] == jump[E0 + 1]) & (a["o"][E0 + 1] > 0)]
    none = np.zeros((0, 4))
    if len(E0) < 250:
        return none
    f = np.full(n, np.nan)
    f[E0] = day_returns(a, alt, cfg, E0)
    base = f.copy()
    if alt["strategy"] in NEEDS_TREND:
        base[~(np.nan_to_num(a["c"] > a["sma200"], nan=0).astype(bool))] = np.nan
    with np.errstate(all="ignore"):
        sig = np.asarray(strategies.STRATS[alt["strategy"]]["fn"](a, strategies._prep(a)), bool)
    E, last = [], -10 ** 9
    for e in np.where(sig)[0]:
        if e >= 252 and np.isfinite(f[e]) and e - last >= strategies.GAP:
            E.append(e)
            last = e
    E = np.array(E, int)
    if len(E) < 10:
        return none
    dec = (1970 + a["ts"] / 31556952).astype(int) // 10
    ctrl = np.full(n, np.nan)
    for d in np.unique(dec):
        m = (dec == d) & np.isfinite(base)
        ctrl[dec == d] = base[m].mean() if m.sum() >= 60 else np.nan
    out = np.c_[playbook.month_index(a["ts"][E]), f[E], f[E] - ctrl[E], a["ts"][E]]
    return out[np.isfinite(out[:, 2])]


def measure(x: np.ndarray, g: np.ndarray, n_boot: int = 1500) -> dict | None:
    if len(x) < 30:
        return None
    u, i = np.unique(g, return_inverse=True)
    s, m = np.bincount(i, x), np.bincount(i).astype(float)
    p = np.random.default_rng(1).integers(0, len(u), (n_boot, len(u)))
    b = s[p].sum(1) / m[p].sum(1)
    se = float(np.sqrt((np.bincount(i, x - x.mean()) ** 2).sum()) / len(x))
    return {"n": len(x), "months": len(u), "excess": float(x.mean()), "ci": [float(np.quantile(b, .025)), float(np.quantile(b, .975))], "t": float(x.mean() / se) if se else None}


def shuffled(a: dict, seed: int) -> dict:
    """Samma dagsrörelser i slumpad ordning: inget mönster kan finnas kvar."""
    z = np.random.default_rng(seed).permutation(np.log1p(a["r"][1:]))
    c = a["c"][0] * np.exp(np.r_[0, np.cumsum(z)])
    o = np.r_[c[0], c[:-1]]
    w = float(np.median((a["h"] - a["l"]) / a["c"])) / 4
    rows = [{"ts": int(t), "o": q, "h": max(q, k) * (1 + w), "l": min(q, k) * (1 - w), "c": k} for t, q, k in zip(a["ts"], o, c)]
    return strategies.arrays(rows)


def table() -> dict:
    if _C["v"] is None:
        _C["v"] = json.loads(FILE.read_text()) if FILE.exists() else {}
    return _C["v"]


def lookup(cls: str, key: str, aid: str | None = None) -> dict | None:
    g = table().get("groups") or {}
    return (g.get(f"{aid}|{key}") if aid else None) or g.get(f"{cls}|{key}")


def confirmed(e: dict | None) -> bool:
    """Fördelen räknas som bekräftad bara om hela intervallet ligger över noll både på hela historiken och sedan 2013."""
    n = (e or {}).get("since2013")
    return bool(e and e["ci"][0] > 0 and n and n["ci"][0] > 0)


def text(cls: str, key: str, aid: str | None = None, name: str = "") -> str:
    e = lookup(cls, key, aid)
    if not e:
        return "Ingen mätning mot slumpdagar finns för den här strategin, så fördelen är okänd."
    p = lambda v: f"{v * 100:+.2f}".replace(".", ",") + " %"
    own = bool(aid and f"{aid}|{key}" in (table().get("groups") or {}))
    who = f"På {name or aid}" if own else f"För {cls} som helhet"
    new = e.get("since2013")
    dom = "Det går inte att skilja från slumpen." if e["ci"][0] <= 0 else "Ett tecken på fördel, men inget bevis." + ("" if confirmed(e) or not new else f" Sedan 2013 är den {p(new['excess'])} och går inte att skilja från slumpen.")
    return f"{who} har signalen gett {p(e['excess'])} per affär mer än en slumpdag i samma trendläge ({e['n']} affärer {e['from']}–{e['to']}, 95 %: {p(e['ci'][0])} till {p(e['ci'][1])}). {dom}"
