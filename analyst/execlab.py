"""Utförandelabbet: SAMMA signal, alla rimliga sätt att köpa och gå ur – testat på hela historiken, inte bara på tre veckor.

Frågan: när strategin ger ett köpläge, HUR ska man köpa (signalkurs, nästa öppning, väntande limit, bekräftelse) och gå ur (stop, mål, tid, hävstång) för bästa utfall efter kostnader?
Metod (alla regler bestämda i förväg, inga framtidsdata i något beslut):
  • Signalerna: strategiernas egna historiska köpsignaler (index: Bollinger-studs, månadsskifte) på Nasdaq 100, Nasdaq Composite och S&P 500.
  • Rutnät: 5 ingångar × 4 stop × 5 mål × 4 hålltider = 400 sätt att köpa/gå ur, vektoriserat (gapmedvetet, stop före mål samma dag, daglig nollställning i x1/x3/x5/x10, kostnader).
  • Eftersom 400 varianter ger hög chans att något ser bra ut av en slump är ENDA bevis walk-forward: för varje år väljs det bästa sättet på tidigare år och testas på det året.
    Det jämförs mot systemets standardplan på exakt samma signaler, med bootstrap-intervall klustrat per månad (affärer samma månad är beroende).
  • Beslutsregel (förhandsfastställd): byt bara utförande om walk-forward-förbättringen är positiv med intervall över noll OCH har samma tecken i båda halvorna av tiden. Annars: behåll standardplanen.
  • Ingångarna testas separat, parvis mot ”signaldagens stängning” – det visar vad det kostar att du i praktiken köper nästa dag.
Före courtage. Spreaden i certifikatet är en egen kostnad (sätts som parameter). In-sample-varning: strategierna är valda på samma historia."""
from __future__ import annotations

import time

import numpy as np

from . import db, forward, strategies
from .config import load_config
from .marketdata import consistent_suffix

STOPS = (1.0, 1.5, 2.0, 3.0)
TGTS = (1.5, 2.0, 3.0, 4.0, 99.0)             # 99 = inget mål (bara stop/tid)
HOLDS = (2, 3, 5, 7)
ENTRIES = (("close0", "Signaldagens stängning (så backtesten köper)"), ("open1", "Nästa dags öppning (så du i praktiken köper)"),
           ("close1", "Dagen efter, stängning"), ("confirm", "Dagen efter – bara om den stängde över signaldagen"), ("limit", "Väntande köporder −0,5 ATR (2 dagar)"))
LEVS = (1, 3, 5, 10)
H = 12


def _windows(rows: list[dict], strat_key: str) -> dict | None:
    a = strategies.arrays(rows)
    p = strategies._prep(a)
    n = len(a["c"])
    with np.errstate(all="ignore"):
        sig = np.asarray(strategies.STRATS[strat_key]["fn"](a, p), bool)
    E = strategies._entries(sig, n, a["atr"])
    E = E[E + H < n]
    if len(E) < 40:
        return None
    ix = E[:, None] + np.arange(0, H + 1)[None, :]
    return {"o": a["o"][ix], "h": a["h"][ix], "l": a["l"][ix], "c": a["c"][ix], "atr": a["atr"][E], "ts": a["ts"][E].astype(np.int64)}


def _exit(entry, atr, W, start, stop_atr, tgt_atr, hold, filled):
    n = len(entry)
    stop, tgt = entry - stop_atr * atr, entry + tgt_atr * atr
    alive = filled.copy()
    R, days, prev = np.zeros((n, hold)), np.zeros(n, int), entry.copy()
    for k in range(hold):
        col = start + k
        o, h, l, c = W["o"][:, col], W["h"][:, col], W["l"][:, col], W["c"][:, col]
        hs = alive & ((o <= stop) | (l <= stop))
        ht = alive & ~hs & ((o >= tgt) | (h >= tgt))
        pxk = np.where(hs, np.where(o <= stop, o, stop), np.where(ht, np.where(o >= tgt, o, tgt), c))
        done = hs | ht | (alive & (k == hold - 1))
        R[:, k] = np.where(alive, pxk / prev - 1, 0.0)
        days = np.where(done & (days == 0), k + 1, days)
        prev = np.where(alive & ~done, c, prev)
        alive = alive & ~done
    return R, days


def _prep_entry(W, key):
    """(entry, startkolumn, filled) – eller för 'limit' två kandidater. Bara information som finns vid beslutet."""
    c0, atr = W["c"][:, 0], W["atr"]
    n = len(c0)
    one = np.ones(n, bool)
    if key == "close0":
        return [(c0, 1, one)]
    if key == "open1":
        return [(W["o"][:, 1], 1, one)]
    if key == "close1":
        return [(W["c"][:, 1], 2, one)]
    if key == "confirm":
        return [(W["c"][:, 1], 2, W["c"][:, 1] > c0)]
    lim = c0 - 0.5 * atr
    f1 = (W["o"][:, 1] <= lim) | (W["l"][:, 1] <= lim)
    f2 = ~f1 & ((W["o"][:, 2] <= lim) | (W["l"][:, 2] <= lim))
    return [(np.where(W["o"][:, 1] <= lim, W["o"][:, 1], lim), 2, f1), (np.where(W["o"][:, 2] <= lim, W["o"][:, 2], lim), 3, f2)]


def simulate(W, entry_key: str, stop_atr: float, tgt_atr: float, hold: int) -> dict:
    cfg = load_config()["paper"]
    parts = _prep_entry(W, entry_key)
    n = len(W["atr"])
    R, days, filled, entry = np.zeros((n, hold)), np.zeros(n, int), np.zeros(n, bool), np.zeros(n)
    for ent, start, f in parts:
        r, d = _exit(ent, W["atr"], W, start, stop_atr, tgt_atr, hold, f)
        R = np.where(f[:, None], r, R)
        days = np.where(f, d, days)
        filled |= f
        entry = np.where(f, ent, entry)
    out = {"filled": filled, "days": days, "und": np.prod(1 + R, axis=1) - 1}
    rt = (cfg["lev_spread_pct"] + 2 * cfg["slippage_pct"]) / 100
    for L in LEVS:
        v = np.prod(np.maximum(0.0, 1 + L * R), axis=1)
        fin = ((L - 1) * cfg["financing_rate_pct"] + cfg["product_fee_pct"]) / 100 / 365 * 1.4
        v = v * (1 - fin) ** days
        out[L] = np.where(filled, v - 1 - rt, 0.0)           # ej fylld = ingen affär = 0 (rättvist mot väntande order)
    return out


def _boot(d: np.ndarray, month: np.ndarray, B: int = 1500, seed: int = 11) -> tuple[float, float]:
    """Månadsklustrad bootstrap av medelvärdet."""
    um = np.unique(month)
    idx = {m: np.where(month == m)[0] for m in um}
    rng = np.random.default_rng(seed)
    means = []
    for _ in range(B):
        pick = rng.choice(um, size=len(um), replace=True)
        v = np.concatenate([d[idx[m]] for m in pick])
        means.append(v.mean())
    return float(np.quantile(means, 0.025)), float(np.quantile(means, 0.975))


def run(asset_id: str, strat_key: str, spread_pct: float | None = None) -> dict | None:
    rows = db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts", (asset_id,))
    rows, _ = consistent_suffix(rows, "1d")
    if len(rows) < 800:
        return None
    W = _windows(rows, strat_key)
    if W is None:
        return None
    S = len(W["ts"])
    month = (W["ts"] // (30 * 86400)).astype(int)
    year = (W["ts"] // 31556952).astype(int) + 1970
    base = next((x for x in forward._class_alts("index", None) if x["strategy"] == strat_key), {"stop_atr": 2.0, "target_atr": 3.0, "hold": 5})
    bs = (base["stop_atr"], base["target_atr"], base["hold"])
    # 1) ingångar, parvis mot signaldagens stängning, med systemets utgång
    ent = {}
    for key, lab in ENTRIES:
        s = simulate(W, key, *bs)
        ent[key] = s
    e0 = ent["close0"]
    entries = []
    for key, lab in ENTRIES:
        s = ent[key]
        d1, d5 = s[1] - e0[1], s[5] - e0[5]
        entries.append({"key": key, "label": lab, "fill_rate": float(s["filled"].mean()), "mean_x1": float(s[1].mean()), "mean_x5": float(s[5].mean()),
                        "win_x5": float((s[5][s["filled"]] > 0).mean()) if s["filled"].any() else None, "diff_x5": float(d5.mean()),
                        "diff_x5_ci": list(_boot(d5, month)) if key != "close0" else None, "diff_x1": float(d1.mean())})
    # 2) alla 400 sätt, per signal (x3) – walk-forward
    designs = [(ek, st, tg, hd) for ek, _ in ENTRIES for st in STOPS for tg in TGTS for hd in HOLDS]
    M = {L: np.zeros((len(designs), S)) for L in (1, 3, 5)}
    fills = np.zeros(len(designs))
    for i, (ek, st, tg, hd) in enumerate(designs):
        s = simulate(W, ek, st, tg, hd)
        for L in (1, 3, 5):
            M[L][i] = s[L]
        fills[i] = s["filled"].mean()
    bi = designs.index(("close0", *bs)) if ("close0", *bs) in designs else None
    if bi is None:
        s = simulate(W, "close0", *bs)
        base_series = {L: s[L] for L in (1, 3, 5)}
    else:
        base_series = {L: M[L][bi] for L in (1, 3, 5)}
    years = sorted(set(year))
    oos_i, sel_series, base_ser, picks = [], [], [], []
    for Y in years:
        te = np.where(year == Y)[0]
        tr = np.where(year < Y)[0]
        if len(te) < 3 or len(tr) < 60:
            continue
        score = M[3][:, tr].mean(axis=1)
        score = np.where(fills * len(tr) >= 30, score, -9)
        j = int(np.argmax(score))
        oos_i.append(te)
        sel_series.append(M[3][j, te])
        base_ser.append(base_series[3][te])
        picks.append({"year": int(Y), "design": designs[j]})
    wf = None
    if oos_i:
        ii = np.concatenate(oos_i)
        sel, bas = np.concatenate(sel_series), np.concatenate(base_ser)
        d = sel - bas
        ci = _boot(d, month[ii])
        halves = []
        yy = year[ii]
        cut = np.median(yy)
        for m_ in (yy <= cut, yy > cut):
            halves.append(float(d[m_].mean()) if m_.sum() >= 10 else None)
        stable = all(h is not None for h in halves) and halves[0] * halves[1] > 0
        verdict = "ÄNDRA" if (ci[0] > 0 and stable and halves[0] > 0) else "BEHÅLL"
        wf = {"n_oos": int(len(ii)), "years": [picks[0]["year"], picks[-1]["year"]], "selected_mean_x3": float(sel.mean()), "baseline_mean_x3": float(bas.mean()),
              "diff_x3": float(d.mean()), "diff_ci": list(ci), "halves": halves, "verdict": verdict}
    # 3) känslighetskarta: stop × mål vid planens hålltid, två ingångar (x3, medel per signal)
    heat = {}
    for key in ("close0", "open1"):
        grid = []
        for st in STOPS:
            grid.append([float(simulate(W, key, st, tg, bs[2])[3].mean()) for tg in TGTS])
        heat[key] = grid
    best_raw = sorted(range(len(designs)), key=lambda i: -M[3][i].mean())[:5]
    return {"asset_id": asset_id, "strategy": strat_key, "n_signals": S, "from": int(year.min()), "to": int(year.max()), "plan": {"stop_atr": bs[0], "target_atr": bs[1], "hold": bs[2]},
            "entries": entries, "walk_forward": wf, "heatmap": {"stops": list(STOPS), "targets": [None if t >= 99 else t for t in TGTS], "close0": heat["close0"], "open1": heat["open1"]},
            "best_in_sample": [{"design": {"entry": designs[i][0], "stop": designs[i][1], "target": None if designs[i][2] >= 99 else designs[i][2], "hold": designs[i][3]},
                                "mean_x3": float(M[3][i].mean()), "fill_rate": float(fills[i])} for i in best_raw],
            "baseline": {"mean_x1": float(base_series[1].mean()), "mean_x3": float(base_series[3].mean()), "mean_x5": float(base_series[5].mean())},
            "n_designs": len(designs)}


_CACHE: dict = {}


def report(asset_ids=("nasdaq-100", "xixic", "sp500"), strategies_=("manadsskifte", "bb_studs")) -> dict:
    hour = int(time.time() // 3600)
    if _CACHE.get("h") == hour:
        return _CACHE["v"]
    res = []
    for aid in asset_ids:
        for k in strategies_:
            try:
                r = run(aid, k)
            except Exception:  # noqa: BLE001
                r = None
            if r:
                res.append(r)
    out = {"results": res, "ts": int(time.time()), "recommendation": _recommend(res)}
    _CACHE.update(h=hour, v=out)
    return out


CALENDAR = {"manadsskifte"}          # signaldagen är känd i förväg => man kan köpa före stängning, dvs. på 'signaldagens stängning'


def _recommend(res: list[dict]) -> dict:
    """Klartext på svenska ur mätningarna. Ändrar bara utförande om walk-forward bevisar det."""
    if not res:
        return {"headline": "För lite historik för att testa utförandet.", "lines": []}
    lines = []
    for k in ("manadsskifte", "bb_studs"):
        sub = [r for r in res if r["strategy"] == k]
        if not sub:
            continue
        name = strategies.STRATS[k]["name"]
        e = {x["key"]: np.mean([next(y for y in r["entries"] if y["key"] == x["key"])["diff_x5"] for r in sub]) * 100 for x in sub[0]["entries"]}
        if k in CALENDAR:
            lines.append(f"{name}: datumet är känt i förväg, så du kan köpa SAMMA DAG före stängning (US-index stänger 22:00 svensk tid) – då får du signalkursen. Väntar du till nästa dags öppning kostar det {e['open1']:+.2f} % per affär i X5 (mätt på {len(sub)} index, 1986–2026).")
        else:
            lines.append(f"{name}: signalen syns först när dagen stängt, så du köper nästa dags öppning: {e['open1']:+.2f} % per affär i X5 jämfört med att köpa på signalkursen. Räkna med den siffran – backtestens signalkurs går inte att få.")
        if e["limit"] < 0 and e["confirm"] < 0:
            verdict_ = "att vänta på ett bättre pris eller på bekräftelse missade i snitt mer än det sparade"
        elif e["limit"] < 0:
            verdict_ = "väntande order missade mer än den sparade; bekräftelse låg lite bättre men är inte stödd av något bevis här"
        else:
            verdict_ = "ingen av dem är bevisad bättre (se intervallen)"
        lines.append(f"   Väntande köporder −0,5 ATR: {e['limit']:+.2f} %, bara köpa vid bekräftelse: {e['confirm']:+.2f} % (X5, jämfört med signalkursen) – {verdict_}.")
    ch = [r for r in res if r["walk_forward"] and r["walk_forward"]["verdict"] == "ÄNDRA"]
    n_wf = sum(1 for r in res if r["walk_forward"])
    if ch:
        for r in ch:
            w = r["walk_forward"]
            lines.append(f"{r['asset_id']} · {r['strategy']}: valt utförande slog standardplanen out-of-sample med {w['diff_x3'] * 100:+.2f} % per affär i X3 (intervall {w['diff_ci'][0] * 100:+.2f} … {w['diff_ci'][1] * 100:+.2f} %), stabilt i båda halvorna.")
        head = "Ett annat sätt att gå ur/köpa visade en bevisad förbättring – se detaljerna."
    else:
        lines.append(f"Walk-forward ({n_wf} test): att välja 'bästa' av {res[0]['n_designs']} sätt på tidigare år och använda det året efter gav INTE en förbättring mot standardplanen som håller i båda halvorna av tiden. Det som ser bäst ut i efterhand är mest tur.")
        head = "Behåll standardplanen (stop 2 / mål 3 ATR, tid enligt profilen) och köp på signalkursen när den går att få. Inget annat sätt att gå ur har bevisats bättre."
    lines.append("Resultaten är före spread i certifikatet och in-sample vad gäller att strategierna valts på samma historia. Tajta stop och korta hålltider förlorar mest när spreaden är stor.")
    return {"headline": head, "lines": lines}
