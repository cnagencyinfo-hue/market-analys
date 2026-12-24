"""Time Machine: spela upp EN planerad affär 10 000 gånger innan du riskerar en krona.

Idén kommer från day-trader-skill (MIT, Jake Schincariol) men är anpassad till hur du handlar: BULL-certifikat i upp till 7 dagar i stället för daytrading.
Så här räknas det:
  1. Tillgångens egna dagsstaplar (senaste ~250) görs om till förhållanden mot gårdagens stängning: (öppning, högsta, lägsta, stängning).
  2. Varje uppspelning drar slumpade dagar ur den högen och går från ingång tills stop, mål eller sista dagen. Stop räknas före mål samma dag,
     och öppnar kursen förbi nivån fylls den på öppningen – samma regler som i framåttestet (forward._simulate).
  3. Certifikatets värde räknas dag för dag med daglig hävstång, spread, finansiering och avgift.
Tre rader jämförs: ren slump (ingen trend), slump + tillgångens normala uppgång, och vad strategins riktiga signaler faktiskt gav.
Först om verkligheten är bättre än slump + uppgång tillför signalen något. Simulering, ingen prognos: rapporter och nyheter kan göra sådant de 250 dagarna aldrig gjorde."""
from __future__ import annotations

import zlib

import numpy as np

N = 10_000
POOL = 250
MIN_POOL = 120
MIN_HIST = 30


def pool(rows: list[dict]) -> np.ndarray | None:
    """(dagar, 4) med log(o,h,l,c / föregående stängning). None om historiken är för kort eller trasig."""
    if len(rows) < MIN_POOL + 1:
        return None
    a = np.array([[r["o"], r["h"], r["l"], r["c"]] for r in rows[-(POOL + 1):]], float)
    pc, x = a[:-1, 3], a[1:]
    ok = np.isfinite(x).all(1) & (x > 0).all(1) & np.isfinite(pc) & (pc > 0)
    if ok.sum() < MIN_POOL:
        return None
    r = np.log(x[ok] / pc[ok, None])
    r[:, 1] = np.maximum(r[:, 1], r.max(1))                 # högsta/lägsta måste omsluta öppning och stängning
    r[:, 2] = np.minimum(r[:, 2], r.min(1))
    return r


def vol_scale(r: np.ndarray, lam: float = 0.94) -> float:
    """Skala mot de senaste veckornas svängighet (samma metod och gränser som prognoskonen)."""
    c = r[:, 3] - r[:, 3].mean()
    w = lam ** np.arange(len(c))[::-1]
    sd = c.std()
    return float(np.clip(np.sqrt((w * c ** 2).sum() / w.sum()) / sd, 0.6, 1.6)) if sd > 0 else 1.0


def simulate(r: np.ndarray, entry: float, stop: float, target: float, hold: int, lev: float, cfg: dict, drift: float = 0.0, n: int = N, seed: int = 19) -> dict:
    """drift = genomsnittlig log-avkastning per dag som läggs på (0 = ren slump). Returnerar utfall per uppspelning."""
    rng = np.random.default_rng(seed)
    s = vol_scale(r)
    q = (r - r[:, 3].mean()) * s
    q = q - np.log(np.exp(q[:, 3]).mean()) + drift           # ren slump = noll i snitt i KURSEN (inte bara i log), annars smygs en uppgång in
    d = q[rng.integers(0, len(q), size=(n, hold))]           # (n, dagar, 4)
    prev = entry * np.exp(np.concatenate([np.zeros((n, 1)), np.cumsum(d[:, :, 3], axis=1)[:, :-1]], axis=1))
    o, h, lo, c = (prev * np.exp(d[:, :, k]) for k in range(4))
    hit = (o <= stop) | (o >= target) | (lo <= stop) | (h >= target)
    any_ = hit.any(1)
    kx = np.where(any_, hit.argmax(1), hold - 1)
    i = np.arange(n)
    ox, lx, hx = o[i, kx], lo[i, kx], h[i, kx]
    is_stop = any_ & ((ox <= stop) | ((ox < target) & (lx <= stop)))
    is_tgt = any_ & ~is_stop
    px = np.where(is_stop, np.minimum(ox, stop), np.where(is_tgt, np.maximum(ox, target), c[i, kx]))
    # certifikatet: daglig hävstång fram till dagen före utgång, sedan utgångskursen
    day = np.maximum(0.0, 1 + lev * (c / prev - 1))
    cum = np.concatenate([np.ones((n, 1)), np.cumprod(day, axis=1)], axis=1)
    val = cum[i, kx] * np.maximum(0.0, 1 + lev * (px / prev[i, kx] - 1))
    rt = ((cfg["lev_spread_pct"] if lev > 1 else cfg["spread_pct"]) + 2 * cfg["slippage_pct"]) / 100
    fin = ((lev - 1) * cfg["financing_rate_pct"] + (cfg["product_fee_pct"] if lev > 1 else 0)) / 100 / 365 * (kx + 1) * 1.4
    return {"ret": val * (1 - rt) * (1 - fin) - 1, "stop": is_stop, "target": is_tgt, "days": kx + 1, "close": c, "kx": kx, "px": px}


def _row(sim: dict, stake: float) -> dict:
    r = sim["ret"]
    return {"target": float(sim["target"].mean()), "stop": float(sim["stop"].mean()), "time": float(1 - sim["target"].mean() - sim["stop"].mean()),
            "plus": float((r > 0).mean()), "mean_kr": float(r.mean() * stake), "median_kr": float(np.median(r) * stake),
            "p5_kr": float(np.quantile(r, 0.05) * stake), "p95_kr": float(np.quantile(r, 0.95) * stake)}


def history(trades: list[dict] | None, cls: str, strategy: str, lev: int, stake: float) -> dict | None:
    """Strategins verkliga (uppspelade) signaler i samma tillgångsklass. Osäkerheten räknas per signaldag: aktier som signalerar samma dag är inte oberoende."""
    if not trades:
        return None
    x = [t for t in trades if t["state"] == "stängd" and t["cls"] == cls and t["strategy_name"] == strategy]
    if len(x) < MIN_HIST:
        return None
    L = min(x[0]["ret"], key=lambda k: abs(k - lev))
    r = np.array([t["ret"][L] for t in x])
    _, g = np.unique([t["signal_ts"] // 86400 for t in x], return_inverse=True)
    s, m = np.bincount(g, r), np.bincount(g).astype(float)
    pick = np.random.default_rng(7).integers(0, len(s), size=(2000, len(s)))
    b = s[pick].sum(1) / m[pick].sum(1)
    return {"n": len(x), "days": int(len(s)), "lev": L, "target": sum(str(t["reason"]).startswith("mål") for t in x) / len(x), "stop": sum(str(t["reason"]).startswith("stop") for t in x) / len(x),
            "time": sum(t["reason"] == "tid" for t in x) / len(x), "plus": float((r > 0).mean()), "mean_kr": float(r.mean() * stake), "median_kr": float(np.median(r) * stake),
            "p5_kr": float(np.quantile(r, 0.05) * stake), "p95_kr": float(np.quantile(r, 0.95) * stake), "mean_ci_kr": [float(np.quantile(b, 0.025) * stake), float(np.quantile(b, 0.975) * stake)]}


def verdict(trend: dict, hist: dict | None, edge_ok: bool = False) -> dict:
    """Ett rakt besked. 'better' kräver att hela osäkerhetsintervallet för verkligheten ligger över slump + normal uppgång OCH att appens strängare
    prövning mot slumpköp (forward.cached_edge) är bekräftad – simuleringen gäller en tillgång, historiken hela klassen, så ensam räcker den inte."""
    if not hist:
        return {"key": "unknown", "text": "För få tidigare signaler för att säga om det här är bättre än slump. Räkna med en slantsingling."}
    lo, hi = hist["mean_ci_kr"]
    if lo > trend["mean_kr"] and not edge_ok:
        return {"key": "coin", "text": "Tidigare signaler ser bättre ut än simuleringen, men appens strängare test har inte bekräftat någon fördel. Räkna med en slantsingling."}
    if lo > trend["mean_kr"]:
        return {"key": "better", "text": "Strategins tidigare signaler har gått bättre än slumpen. Det är historik, inget löfte."}
    if hi < trend["mean_kr"]:
        return {"key": "worse", "text": "Strategins tidigare signaler har gått sämre än slumpen. Överväg att stå över."}
    return {"key": "coin", "text": "Går inte att skilja från slump. Se det som en slantsingling och satsa bara det du har råd att förlora."}


def build(asset_id: str, rows: list[dict], plan: dict, stake: float, cfg: dict, trades: list[dict] | None = None, n: int = N, edge_ok: bool = False) -> dict:
    """plan: entry, stop, target, hold, lev, cls, strategy (strategy=None om planen inte kommer från en köpsignal)."""
    r = pool(rows)
    if r is None:
        return {"available": False, "reason": "för lite historik för en rättvis uppspelning"}
    e, st, tg, hold, lev = float(plan["entry"]), float(plan["stop"]), float(plan["target"]), int(min(max(plan["hold"], 1), 40)), plan["lev"]
    if not (0 < st < e < tg):
        return {"available": False, "reason": "planen saknar giltigt stop eller mål"}
    c = np.array([x["c"] for x in rows], float)
    lr = np.diff(np.log(c[c > 0]))
    lr = lr[np.isfinite(lr) & (np.abs(lr) < 0.7)]
    drift = float(np.log(np.exp(lr).mean()))                 # tillgångens normala uppgång per dag över hela den lagrade historiken
    seed = zlib.crc32(f"{asset_id}:{rows[-1]['ts']}".encode())
    a, b = simulate(r, e, st, tg, hold, lev, cfg, 0.0, n, seed), simulate(r, e, st, tg, hold, lev, cfg, drift, n, seed)
    luck, trend = _row(a, stake), _row(b, stake)
    hist = history(trades, plan["cls"], plan["strategy"], lev, stake) if plan.get("strategy") else None
    cmp_ = trend if not hist or hist["lev"] == lev else _row(simulate(r, e, st, tg, hold, hist["lev"], cfg, drift, n, seed), stake)
    paths = []
    for k in range(48):
        m = int(a["kx"][k]) + 1
        paths.append({"end": "target" if a["target"][k] else "stop" if a["stop"][k] else "time", "p": [round(e, 4), *(round(float(v), 4) for v in a["close"][k, :m - 1]), round(float(a["px"][k]), 4)]})
    return {"available": True, "n": n, "pool_days": int(len(r)), "entry": e, "stop": st, "target": tg, "hold": hold, "lev": lev, "stake": stake, "luck": luck, "trend": trend, "history": hist,
            "drift_year_pct": float((np.exp(drift * 252) - 1) * 100), "verdict": verdict(cmp_, hist, edge_ok) if plan.get("strategy") else {"key": "none", "text": "Ingen köpsignal just nu, så det finns inga riktiga signaler att jämföra med. Appen säger inte köp här."}, "paths": paths,
            "note": "Simulering byggd på tillgångens egna senaste dagar. Rapporter, nyheter och kraschar kan ge utfall som aldrig fanns i underlaget. Ingen prognos."}
