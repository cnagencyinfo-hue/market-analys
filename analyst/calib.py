"""Sannolikhetsmaskinens bevisbyrå: simulerade framtidsbanor jämfört med utfall, strikt framåt i tiden.

Tre volatilitetsmodeller (konstant, EWMA, GARCH-lik med återgång till långsiktig nivå) matar en bootstrap av standardiserade residualer.
Banorna ger sannolikhet för händelser (uppåt efter H dagar; mål före stop). Allt jämförs med en enkel grundfrekvens (Brier skill score)
på data som modellen inte sett (de sista 60 % av varje tillgångs historia; residualpoolen tränas på de första 40 %).
"""
from __future__ import annotations
import gzip, json
from pathlib import Path
import numpy as np
from . import db, playbook

H = 20
EVENTS = {"upp10": ("dir", 10), "mal_2_3_10": ("bar", 10, 2.0, 3.0), "mal_3_6_20": ("bar", 20, 3.0, 6.0), "upp20": ("dir", 20)}
MODELS = ("konstant", "ewma", "garch")
STEP = 5
NPATH = 300
STATIC = Path(__file__).resolve().parent / "static_data" / "calib.json.gz"
_C: dict = {}
RAW: dict = {}


def ewma_var(r: np.ndarray, lam: float = 0.94) -> np.ndarray:
    v = np.empty(len(r)); v[0] = max(r[:20].var(), 1e-8) if len(r) >= 20 else 1e-4
    for i in range(1, len(r)):
        v[i] = lam * v[i - 1] + (1 - lam) * r[i - 1] ** 2      # prognos för dag i från info t.o.m. i-1
    return v


def vol_forecasts(r: np.ndarray, t: np.ndarray, h: int = H) -> dict:
    """Dagsvolatilitet (snitt över nästa h dagar) vid tidpunkter t, endast med information t.o.m. t."""
    ev = ewma_var(r)                                               # ev[i] = prognos för i; vi vill prognos för t+1 => ewma uppdaterad med r[t]
    ev1 = np.r_[ev[1:], ev[-1]]
    ev_t = 0.94 * ev + 0.06 * r ** 2                               # varians inkl. r[t] = prognos för t+1
    cum = np.cumsum(r ** 2); cnt = np.arange(1, len(r) + 1)
    const = cum / cnt
    long = np.empty(len(r))
    for i in range(len(r)):
        lo = max(0, i - 499); long[i] = (cum[i] - (cum[lo - 1] if lo > 0 else 0)) / (i - lo + 1)
    pers = 0.97
    k = np.arange(1, h + 1); decay = (pers ** k).mean()
    garch = long + (ev_t - long) * decay
    return {"konstant": np.sqrt(const[t]), "ewma": np.sqrt(ev_t[t]), "garch": np.sqrt(np.maximum(garch[t], 1e-10))}


def _events(paths: np.ndarray, a_up: np.ndarray, a_dn: np.ndarray) -> dict:
    """paths: (P, H) kumulativ logavkastning. a_up/a_dn: logger nivåer per punkt (för barriärer)."""
    out = {}
    return out


def realized(c: np.ndarray, t: np.ndarray, atr: np.ndarray) -> dict:
    res = {k: np.full(len(t), np.nan) for k in EVENTS}
    for j, i in enumerate(t):
        for k, spec in EVENTS.items():
            hh = spec[1]
            if i + hh >= len(c):
                continue
            w = np.log(c[i + 1:i + hh + 1] / c[i])
            if spec[0] == "dir":
                res[k][j] = float(w[-1] > 0)
            else:
                up, dn = np.log(1 + spec[3] * atr[i] / c[i]), np.log(1 - spec[2] * atr[i] / c[i])
                hu, hd = np.where(w >= up)[0], np.where(w <= dn)[0]
                fu, fd = (hu[0] if len(hu) else 99), (hd[0] if len(hd) else 99)
                res[k][j] = float(fu < fd)                          # mål före stop (stop vinner vid samma dag)
    return res


def simulate(sig: np.ndarray, z: np.ndarray, atr_frac: np.ndarray, rng) -> dict:
    """sig: (T,) dagsvol per punkt. Returnerar sannolikheter per händelse."""
    T = len(sig)
    idx = rng.integers(0, len(z), size=(T, NPATH, H))
    paths = np.cumsum(sig[:, None, None] * z[idx], axis=2)         # (T,P,H); noll drift
    out = {}
    for k, spec in EVENTS.items():
        hh = spec[1]
        w = paths[:, :, :hh]
        if spec[0] == "dir":
            out[k] = (w[:, :, -1] > 0).mean(axis=1)
        else:
            up = np.log(1 + spec[3] * atr_frac)[:, None, None]; dn = np.log(1 - spec[2] * atr_frac)[:, None, None]
            hu, hd = w >= up, w <= dn
            fu = np.where(hu.any(2), hu.argmax(2), 99); fd = np.where(hd.any(2), hd.argmax(2), 99)
            out[k] = (fu < fd).mean(axis=1)
    return out


def brier(p, y):
    return float(np.mean((p - y) ** 2))


def run(progress=None, seed: int = 7) -> dict:
    rng = np.random.default_rng(seed)
    rows = db.q("SELECT id,grp FROM assets")
    data = []
    for r in rows:
        a = playbook.load_asset(r["id"])
        if a is None:
            continue
        data.append((r["id"], playbook.asset_class(r["grp"]), a))
    # residualpool (första 40 %): standardiserade av EWMA-prognosen
    pools = {}
    for aid, cls, a in data:
        rr = a["r"]; n = len(rr); cut = int(n * 0.4)
        ev = ewma_var(rr); zz = rr[:cut] / np.sqrt(ev[:cut]); pools.setdefault(cls, []).append(zz[50:])
    pools = {c: np.clip(np.concatenate(v), -8, 8) for c, v in pools.items()}
    P = {m: {k: [] for k in EVENTS} for m in MODELS + ("grund",)}
    Y = {k: [] for k in EVENTS}; CLS = []; PR = {m: {k: [] for k in EVENTS} for m in MODELS}
    volrows = {m: [] for m in MODELS}
    # grundfrekvens per klass och händelse, från träningsdelen
    base = {}
    for cls in {c for _, c, _ in data}:
        acc = {k: [] for k in EVENTS}
        for aid, c, a in data:
            if c != cls: continue
            n = len(a["c"]); t = np.arange(260, int(n * 0.4) - H, STEP)
            if len(t) == 0: continue
            rz = realized(a["c"], t, a["atr"])
            for k in EVENTS: acc[k].append(rz[k][~np.isnan(rz[k])])
        base[cls] = {k: float(np.concatenate(v).mean()) for k, v in acc.items() if v}
    for j, (aid, cls, a) in enumerate(data):
        n = len(a["c"]); cut = int(n * 0.4)
        t = np.arange(max(cut, 260), n - H - 1, STEP)
        if len(t) < 20: continue
        vf = vol_forecasts(a["r"], t)
        af = a["atr"][t] / a["c"][t]
        ok = np.isfinite(af) & (af > 0) & (af < 0.30)
        t, af = t[ok], af[ok]; vf = {m: v[ok] for m, v in vf.items()}
        rz = realized(a["c"], t, a["atr"])
        good = ~np.isnan(rz["upp20"]) & ~np.isnan(rz["upp10"])
        if good.sum() < 20: continue
        for m in MODELS:
            pr = simulate(vf[m][good], pools[cls], af[good], rng)
            for k in EVENTS: PR[m][k].append(pr[k])
            real = np.sqrt(np.array([np.mean(a["r"][i + 1:i + H + 1] ** 2) for i in t[good]]))
            volrows[m].append((vf[m][good], real))
        for k in EVENTS: Y[k].append(rz[k][good])
        CLS += [cls] * int(good.sum())
        if progress and j % 25 == 0: progress(f"{j}/{len(data)}")
    CLS = np.array(CLS)
    RAW.update({"cls": CLS, "aid": np.concatenate([np.full(len(y), i) for i, y in enumerate(Y['upp10'])]), "Y": {k: np.concatenate(v) for k, v in Y.items()}, "P": {m: {k: np.concatenate(v) for k, v in PR[m].items()} for m in MODELS}, "base": base})
    out = {"n_assets": len(data), "events": {}, "vol": {}, "reliability": {}, "note": "Tränad på första 40 % av historiken, utvärderad på resten. Noll drift. Brier skill > 0 = bättre än att bara använda grundfrekvensen."}
    for m in MODELS:
        v = np.concatenate([x[0] for x in volrows[m]]); rl = np.concatenate([x[1] for x in volrows[m]])
        out["vol"][m] = {"korr": float(np.corrcoef(np.log(v), np.log(rl + 1e-9))[0, 1]), "qlike": float(np.mean(np.log(v ** 2) + rl ** 2 / v ** 2)), "bias": float(np.mean(v) / np.mean(rl))}
    for k in EVENTS:
        y = np.concatenate(Y[k]); pb = np.array([base[c][k] for c in CLS])
        ent = {"n": int(len(y)), "frekvens": float(y.mean()), "brier_grund": brier(pb, y)}
        for m in MODELS:
            p = np.concatenate(PR[m][k]); ent[m] = {"brier": brier(p, y), "skill": 1 - brier(p, y) / brier(pb, y), "medel_p": float(p.mean())}
        out["events"][k] = ent
        p = np.concatenate(PR["garch"][k]); bins = np.linspace(0, 1, 11); b = np.clip(np.digitize(p, bins) - 1, 0, 9)
        out["reliability"][k] = [{"lo": float(bins[i]), "hi": float(bins[i + 1]), "n": int((b == i).sum()), "pred": float(p[b == i].mean()), "real": float(y[b == i].mean())} for i in range(10) if (b == i).sum() >= 30]
        out["events"][k]["per_klass"] = {c: {"n": int((CLS == c).sum()), "frekvens": float(y[CLS == c].mean()), "skill_garch": float(1 - brier(p[CLS == c], y[CLS == c]) / brier(pb[CLS == c], y[CLS == c]))} for c in sorted(set(CLS))}
    return out


def save_static(out: dict) -> None:
    STATIC.parent.mkdir(exist_ok=True)
    with gzip.open(STATIC, "wt", encoding="utf-8") as f:
        json.dump(out, f)


def table() -> dict | None:
    if "v" not in _C:
        try:
            with gzip.open(STATIC, "rt", encoding="utf-8") as f:
                _C["v"] = json.load(f)
        except Exception:
            _C["v"] = None
    return _C["v"]
