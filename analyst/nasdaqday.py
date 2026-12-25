"""Nasdaq-dagen: samma teknik som Time Machine i videon (day-trader-skill, MIT), men på Nasdaq 100-terminen och med appens egna sparade 5-minutersstaplar.

  1. Högen: alla kompletta börsdagar (78 staplar, 09:30–16:00 New York). Varje stapel görs om till fyra förhållanden mot föregående stapels stängning.
  2. En uppspelning: börja på ett pris och dra för varje kvarvarande stapel en gammal stapel från SAMMA tid på dagen (±2 staplar). Så behålls att öppningen är vild och lunchen lugn.
  3. 10 000 uppspelningar ger ett spann för resten av dagen och hur ofta mål respektive stop nås först (stop räknas före mål i samma stapel).
  4. Facit: exakt samma regel på varje riktig sparad dag, och hur ofta stängningen verkligen hamnade i spannet (dagen själv är då borttagen ur högen).
Medelrörelsen dras bort för varje tidpunkt, så att de senaste veckornas upp- eller nedgång inte smygs in som en prognos. Förståelse för hur Nasdaq rör sig – ingen köpsignal."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from . import intraday

SYM, BARS, OR_BARS, WINDOW, N = "NQ=F", 78, 3, 2, 10_000
MIN_DAYS = 20
NY, SE = ZoneInfo("America/New_York"), ZoneInfo("Europe/Stockholm")
_C: dict = {"key": None, "v": None, "live_at": 0.0, "live": None, "cov": (None, None)}
_L = threading.Lock()


def pool(days: list[dict]) -> np.ndarray:
    """(dagar, 78, 4): log(o,h,l,c / föregående stapels stängning). Stapel 0 används aldrig (nattgapet)."""
    a = np.stack([np.stack([d[k] for k in ("o", "h", "l", "c")], 1) for d in days])
    r = np.zeros_like(a)
    r[:, 1:] = np.log(a[:, 1:] / a[:, :-1, 3:4])
    r[:, 1:] -= r[:, 1:, 3].mean(0)[None, :, None]          # per tid på dagen: annars läcker en slumpmässig lutning kl 15:45 in i oddsen
    r[:, :, 1] = np.maximum(r[:, :, 1], r.max(2))
    r[:, :, 2] = np.minimum(r[:, :, 2], r.min(2))
    return r.astype(np.float32)


def replay(r: np.ndarray, start: float, k: int, stop: float | None = None, target: float | None = None, n: int = N, seed: int = 19) -> dict:
    """Spelar upp staplarna k+1…77 från priset start (stängningen av stapel k). I omgångar, så att minnet hålls nere på en liten server."""
    rng, steps = np.random.default_rng(seed), np.arange(k + 1, BARS)
    closes, st, tg = [], 0, 0
    for a in range(0, n, 2000):
        m = min(2000, n - a)
        slot = np.clip(steps + rng.integers(-WINDOW, WINDOW + 1, (m, len(steps))), 1, BARS - 1)
        x = r[rng.integers(0, len(r), slot.shape), slot]
        prev = np.concatenate([np.zeros((m, 1), np.float32), np.cumsum(x[:, :, 3], 1)[:, :-1]], 1)
        if stop is not None:
            s = prev + x[:, :, 2] <= np.log(stop / start)
            t = prev + x[:, :, 1] >= np.log(target / start)
            any_ = (s | t).any(1)
            j = (s | t).argmax(1)
            hit_s = any_ & s[np.arange(m), j]
            st, tg = st + int(hit_s.sum()), tg + int((any_ & ~hit_s).sum())
        closes.append(prev + x[:, :, 3])
    c = np.concatenate(closes)
    q = np.quantile(c, [.05, .25, .5, .75, .95], axis=0)
    out = {"band": np.vstack([np.full(5, start), start * np.exp(q.T)]), "end": c[:, -1]}
    if stop is not None:
        out.update(target=tg / n, stop=st / n, neither=1 - (tg + st) / n)
    return out


def rule(d: dict, upto: int | None = None) -> dict | None:
    """Videons regel: första stängningen över de första 15 minuternas högsta. Stop mitt i intervallet, mål lika långt upp (1R)."""
    hi, lo = d["h"][:OR_BARS].max(), d["l"][:OR_BARS].min()
    for i in range(OR_BARS, min(len(d["c"]), BARS - 1, upto or BARS)):
        if d["c"][i] > hi:
            e, s = float(d["c"][i]), float((hi + lo) / 2)
            return {"i": i, "entry": e, "stop": s, "target": e + (e - s)}
    return None


def outcome(d: dict, p: dict) -> tuple[str, float]:
    risk = p["entry"] - p["stop"]
    for j in range(p["i"] + 1, len(d["c"])):
        if d["l"][j] <= p["stop"]:
            return "stop", (min(d["o"][j], p["stop"]) - p["entry"] - intraday.COST_PTS) / risk
        if d["h"][j] >= p["target"]:
            return "target", (risk - intraday.COST_PTS) / risk
    return "neither", (float(d["c"][-1]) - p["entry"] - intraday.COST_PTS) / risk


def history(days: list[dict]) -> dict:
    res = [outcome(d, p) for d in days if (p := rule(d))]
    r = np.array([x[1] for x in res])
    n = len(res)
    ci = [float(r.mean() + s * 1.96 * r.std(ddof=1) / n ** 0.5) for s in (-1, 1)] if n > 2 else None
    return {"days": len(days), "n": n, **{k: sum(x[0] == k for x in res) for k in ("target", "stop", "neither")}, "mean_r": float(r.mean()) if n else None, "ci_r": ci}


def coverage(days: list[dict], r: np.ndarray, k: int = OR_BARS - 1) -> float:
    """Andel riktiga dagar vars stängning hamnade i det simulerade 90 %-spannet, med dagen själv borttagen ur högen."""
    ok = 0
    for i, d in enumerate(days):
        e = replay(np.delete(r, i, 0), 1.0, k, n=600, seed=i)["end"]
        lo, hi = np.quantile(e, [.05, .95])
        ok += lo <= np.log(d["c"][-1] / d["c"][k]) <= hi
    return float(ok / len(days))


def rhythm(days: list[dict]) -> list[dict]:
    """Genomsnittligt spann (högsta–lägsta i %) per halvtimme, i svensk tid."""
    out = []
    for b in range(13):
        s = slice(b * 6, b * 6 + 6)
        ny = datetime.fromisoformat(days[-1]["date"]).replace(hour=9, minute=30, tzinfo=NY).timestamp() + b * 1800
        out.append({"t": datetime.fromtimestamp(ny, SE).strftime("%H:%M"), "range": float(np.mean([(d["h"][s].max() - d["l"][s].min()) / d["o"][s][0] for d in days]) * 100)})
    return out


def _early_close(d) -> bool:
    """USA:s halvdagar (stänger 13:00): dagen efter Thanksgiving, julafton och 3 juli. Då stämmer inte 'resten av dagen till 22:00'."""
    thanks = 22 + (3 - d.replace(month=11, day=1).weekday()) % 7
    return (d.month, d.day) in ((12, 24), (7, 3)) or (d.month == 11 and d.day == thanks + 1)


def _live(now: float) -> dict | None:
    """Dagens påbörjade handelsdag (hela, avslutade 5-minutersstaplar utan luckor). None när börsen är stängd eller källan inte svarar."""
    t = datetime.fromtimestamp(now, NY)
    m = t.hour * 60 + t.minute - 570
    if t.weekday() > 4 or _early_close(t.date()) or not 5 * OR_BARS <= m < 5 * BARS + 30:
        return None
    if now - _C["live_at"] < 240:
        return _C["live"]
    _C["live_at"], _C["live"] = now, None
    try:
        from . import marketdata
        df, _ = marketdata.fetch_yahoo(SYM, "5m", "5d")
        df = df[(df.ts % 300 == 0) & (df.ts + 300 <= now)]
        et = pd.to_datetime(df.ts, unit="s", utc=True).dt.tz_convert(NY)
        g = df[(et.dt.date == t.date()) & (et.dt.hour * 60 + et.dt.minute >= 570) & (et.dt.hour < 16)].sort_values("ts")
        if len(g) > OR_BARS and (g.ts.diff().dropna() == 300).all() and datetime.fromtimestamp(int(g.ts.iloc[0]), NY).strftime("%H:%M") == "09:30":
            _C["live"] = {"date": str(t.date()), "last_ts": int(g.ts.iloc[-1]) + 300, **{k: g[k].to_numpy(float) for k in ("o", "h", "l", "c")}}
    except Exception:  # noqa: BLE001 – källan nere: visa senaste kompletta dagen i stället
        pass
    return _C["live"]


def view(now: float | None = None) -> dict:
    now = now or time.time()
    with _L:
        days = [d for d in intraday.stored_days(SYM) if len(d["c"]) == BARS]
        if len(days) < MIN_DAYS:
            return {"available": False, "reason": f"bara {len(days)} kompletta dagar sparade, minst {MIN_DAYS} behövs"}
        live = _live(now)
        if live and (len(live["c"]) >= BARS or now - live["last_ts"] > 3600):
            live = None
        d = live or days[-1]
        base = [x for x in days if x["date"] != d["date"]]                                    # dagen som spelas upp får aldrig ligga i sin egen hög
        key = (d["date"], len(d["c"]), len(days))
        if _C["key"] == key:
            return {**_C["v"], "age_s": int(now - live["last_ts"]) if live else None}
        r = pool(base)
        p = rule(d)
        k = len(d["c"]) - 1 if live else (p["i"] if p else OR_BARS - 1)
        start = float(d["c"][k])
        f = replay(r, start, k)
        if _C["cov"][0] != len(days):
            _C["cov"] = (len(days), coverage(days, pool(days)))
        t0 = datetime.fromisoformat(d["date"]).replace(hour=9, minute=30, tzinfo=NY).timestamp()
        clock = lambda i: datetime.fromtimestamp(t0 + (i + 1) * 300, SE).strftime("%H:%M")     # noqa: E731 – stapelns STÄNGNING, svensk tid
        plan = None
        if p:
            m = replay(r, p["entry"], p["i"], p["stop"], p["target"])
            res = outcome(d, p)[0]
            plan = {"time": clock(p["i"]), **{x: p[x] for x in ("entry", "stop", "target")}, "p_target": m["target"], "p_stop": m["stop"], "p_neither": m["neither"],
                    "result": None if live and res == "neither" else res}
        rng_ = {"hi": float(d["h"][:OR_BARS].max()), "lo": float(d["l"][:OR_BARS].min())}
        v = {"available": True, "live": bool(live), "date": d["date"], "k": k, "bars": BARS, "start": start, "start_time": clock(k), "end_time": clock(BARS - 1), "band": np.round(f["band"], 2).tolist(),
             "actual": [round(float(x), 2) for x in d["c"]], "p_up": float((f["end"] > 0).mean()), "end_pct": [float((np.exp(q) - 1) * 100) for q in np.quantile(f["end"], [.05, .5, .95])],
             "opening": rng_, "plan": plan, "history": history(days), "coverage": _C["cov"][1], "rhythm": rhythm(days), "days": len(days), "from": days[0]["date"], "to": days[-1]["date"], "n": N}
        _C["key"], _C["v"] = key, v
        return {**v, "age_s": int(now - live["last_ts"]) if live else None}
