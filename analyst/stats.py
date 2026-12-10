"""Matematiska analysmetoder (ren numpy, ingen scipy) för att avgöra om ett resultat är bevisat eller bara tur.

Allt här är *beskrivande/inferens på historiska utfall* – det lovar inget om framtiden. Syftet är att slippa lita på magkänsla:
- Konfidensintervall (bootstrap) och Wilson-intervall för vinstandel.
- Permutationstest (teckenvändning) för "är snittet över noll?".
- Korrigering för många tester (Holm, Benjamini–Hochberg) – vi har valt strategier bland många, då räcker inte p<0,05.
- Deflated Sharpe (Bailey & López de Prado) – Sharpe justerad för antalet provade varianter.
- Monte Carlo av nedgång/ruin med blockbootstrap (bevarar kluster av förluster).
- Kelly/tillväxtoptimal andel och varför man ska ligga långt under den.
- Variance ratio (Lo–MacKinlay) och autokorrelation: går priset i trend eller tillbaka mot snittet?
"""
from __future__ import annotations

import math

import numpy as np


# ----------------------------------------------------------------- grundfunktioner
def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_ppf(p: float) -> float:
    """Invers normalfördelning (Acklam, fel < 1e-9)."""
    p = min(max(p, 1e-12), 1 - 1e-12)
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02, 1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02, 6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00, -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00, 3.754408661907416e+00]
    pl = 0.02425
    if p < pl:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    if p > 1 - pl:
        q = math.sqrt(-2 * math.log(1 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)


def _betacf(a: float, b: float, x: float) -> float:
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d; d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c; c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d; d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c; c = c if abs(c) > tiny else tiny
        de = d * c
        h *= de
        if abs(de - 1.0) < 3e-14:
            break
    return h


def _betainc(a: float, b: float, x: float) -> float:
    """Regulariserad ofullständig betafunktion I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def t_sf(t: float, df: float) -> float:
    """P(T > t) för Students t-fördelning med df frihetsgrader (få kluster ⇒ tjockare svansar än normalfördelningen)."""
    if df <= 0:
        return float("nan")
    tail = 0.5 * _betainc(df / 2.0, 0.5, df / (df + t * t))
    return tail if t >= 0 else 1.0 - tail


def t_ppf(p: float, df: float) -> float:
    """Inversen av t-fördelningens fördelningsfunktion (bisektion), p i (0,1)."""
    lo, hi = -1e3, 1e3
    for _ in range(200):
        mid = (lo + hi) / 2
        if 1.0 - t_sf(mid, df) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def _clean(x) -> np.ndarray:
    x = np.asarray(x, float)
    return x[np.isfinite(x)]


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """Konfidensintervall för en andel (t.ex. vinstandel). Fungerar även för få observationer."""
    if n <= 0:
        return None
    p = k / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, mid - half), min(1.0, mid + half)


def t_stat(x) -> float | None:
    x = _clean(x)
    if len(x) < 3 or x.std(ddof=1) == 0:
        return None
    return float(x.mean() / (x.std(ddof=1) / math.sqrt(len(x))))


def cluster_p(x, groups) -> dict | None:
    """Ensidigt p-värde och 95 %-intervall för 'snittet är över noll' med klusterrobust standardfel (observationer i samma grupp, t.ex. månad,
    är beroende av varandra). Student-t med (kluster − 1) frihetsgrader: har inget golv som permutationstest (golv 1/(n_perm+1) hindrar Holm-korrigering över många tester)."""
    x = np.asarray(x, float)
    g = np.asarray(groups)
    ok = np.isfinite(x)
    x, g = x[ok], g[ok]
    n = len(x)
    if n < 5:
        return None
    m = float(x.mean())
    u = x - m
    cl = {}
    for gi, ui in zip(g.tolist(), u.tolist()):
        cl[gi] = cl.get(gi, 0.0) + ui
    k = len(cl)
    if k < 3:
        return None
    se = math.sqrt(sum(v * v for v in cl.values()) * k / (k - 1)) / n
    if se <= 0:
        return None
    z = m / se
    df = k - 1                                                          # klusterrobust inferens: t med (antal kluster − 1) frihetsgrader, annars för generöst vid få kluster
    tc = t_ppf(0.975, df)
    return {"mean": m, "se": se, "z": z, "p": float(t_sf(z, df)), "ci": (m - tc * se, m + tc * se), "clusters": k, "df": df}


def perm_pvalue(x, n_perm: int = 20000, seed: int = 7) -> float | None:
    """Ensidigt p-värde för 'snittet är över noll' med teckenvändning: lite antaganden, tål skeva fördelningar.
    Litet p = osannolikt att ett så högt snitt uppstår om verklig förväntan är noll."""
    x = _clean(x)
    if len(x) < 5:
        return None
    rng = np.random.default_rng(seed)
    obs = x.mean()
    chunk = 2000
    ge = 0
    done = 0
    while done < n_perm:
        m = min(chunk, n_perm - done)
        sg = rng.choice((-1.0, 1.0), size=(m, len(x)))
        ge += int(((sg * x).mean(axis=1) >= obs).sum())
        done += m
    return (ge + 1) / (n_perm + 1)


def bootstrap_ci(x, stat=np.mean, n_boot: int = 4000, alpha: float = 0.05, block: int = 1, seed: int = 11) -> tuple[float, float] | None:
    """Percentil-bootstrap. block>1 = rörligt block (bevarar beroende mellan efterföljande affärer)."""
    x = _clean(x)
    N = len(x)
    if N < 8:
        return None
    rng = np.random.default_rng(seed)
    block = max(1, min(block, N))
    nb = int(math.ceil(N / block))
    out = np.empty(n_boot)
    for i in range(n_boot):
        st = rng.integers(0, N - block + 1, nb)
        idx = (st[:, None] + np.arange(block)[None, :]).ravel()[:N]
        out[i] = stat(x[idx])
    return float(np.quantile(out, alpha / 2)), float(np.quantile(out, 1 - alpha / 2))


# ----------------------------------------------------------------- många tester
def holm(pvals: list[float], alpha: float = 0.05) -> list[bool]:
    """Holm–Bonferroni: kontrollerar sannolikheten för minst ett falskt fynd. Sant = överlever."""
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    ok = [False] * m
    for rank, i in enumerate(order):
        if pvals[i] <= alpha / (m - rank):
            ok[i] = True
        else:
            break
    return ok


def benjamini_hochberg(pvals: list[float], q: float = 0.10) -> list[bool]:
    """BH: kontrollerar andelen falska fynd bland de som godkänns (mindre sträng än Holm)."""
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    kmax = -1
    for rank, i in enumerate(order, 1):
        if pvals[i] <= q * rank / m:
            kmax = rank
    ok = [False] * m
    for rank, i in enumerate(order, 1):
        if rank <= kmax:
            ok[i] = True
    return ok


def _moments(x: np.ndarray) -> tuple[float, float]:
    s = x.std(ddof=1)
    if s == 0 or len(x) < 4:
        return 0.0, 3.0
    z = (x - x.mean()) / s
    return float((z ** 3).mean()), float((z ** 4).mean())


def deflated_sharpe(x, n_trials: int, sr_std_trials: float | None = None) -> dict | None:
    """Deflated Sharpe Ratio: sannolikheten att den sanna Sharpe-kvoten är > 0 *efter* att vi provat n_trials varianter och tagit den bästa.
    x = utfall per affär/period. Returnerar sannolikhet 0..1 (>0,95 = hållbart, <0,5 = lika bra som slump bland alla försök)."""
    x = _clean(x)
    N = len(x)
    if N < 10 or x.std(ddof=1) == 0:
        return None
    sr = float(x.mean() / x.std(ddof=1))
    sk, ku = _moments(x)
    if n_trials <= 1:
        sr0 = 0.0
    else:
        sd = sr_std_trials if sr_std_trials else 1 / math.sqrt(N)
        g = 0.5772156649
        sr0 = sd * ((1 - g) * norm_ppf(1 - 1 / n_trials) + g * norm_ppf(1 - 1 / (n_trials * math.e)))
    den = math.sqrt(max(1e-12, 1 - sk * sr + (ku - 1) / 4 * sr * sr))
    z = (sr - sr0) * math.sqrt(N - 1) / den
    return {"sr": sr, "sr_threshold": float(sr0), "prob": float(norm_cdf(z)), "skew": sk, "kurt": ku, "n": N}


# ----------------------------------------------------------------- risk: Monte Carlo
def block_resample(x: np.ndarray, length: int, rng, block: int = 5) -> np.ndarray:
    N = len(x)
    block = max(1, min(block, N))
    nb = int(math.ceil(length / block))
    st = rng.integers(0, N - block + 1, nb)
    return x[(st[:, None] + np.arange(block)[None, :]).ravel()[:length]]


def drawdown_mc(r, trades_per_period: int, frac: float, n_paths: int = 4000, ruin: float = 0.5, block: int = 5, seed: int = 3) -> dict | None:
    """Slumpar `trades_per_period` affärer (blockbootstrap) där varje affär påverkar kapitalet med frac × utfall.
    Ger fördelning av slutresultat, största nedgång och sannolikhet att tappa `ruin` av kapitalet. frac = andel av kapitalet som står på spel per affär × hävstång."""
    r = _clean(r)
    if len(r) < 20 or trades_per_period < 1:
        return None
    rng = np.random.default_rng(seed)
    fin, mdd = np.empty(n_paths), np.empty(n_paths)
    for i in range(n_paths):
        s = np.clip(block_resample(r, trades_per_period, rng, block) * frac, -0.999, None)
        eq = np.cumprod(1 + s)
        fin[i] = eq[-1] - 1
        peak = np.maximum.accumulate(np.concatenate(([1.0], eq)))[1:]
        mdd[i] = float(((eq - peak) / peak).min())
    q = lambda a, p: float(np.quantile(a, p))
    return {"paths": n_paths, "trades": trades_per_period, "frac": frac,
            "final": {"p05": q(fin, .05), "p25": q(fin, .25), "median": q(fin, .5), "p75": q(fin, .75), "p95": q(fin, .95)},
            "mdd": {"median": q(mdd, .5), "p05": q(mdd, .05)}, "p_loss": float((fin < 0).mean()), "p_ruin": float((mdd <= -ruin).mean()), "ruin_level": ruin}


def kelly(r, grid: int = 60, max_f: float = 3.0) -> dict | None:
    """Tillväxtoptimal andel av kapitalet per affär (empirisk Kelly): maximerar snitt av log(1+f·r).
    Skattningsfel gör att verklig optimal andel är lägre – använd högst en fjärdedel av detta."""
    r = _clean(r)
    if len(r) < 30:
        return None
    fs = np.linspace(0.0, max_f, grid + 1)
    g = []
    for f in fs:
        v = 1 + f * r
        g.append(float(np.log(np.where(v > 1e-9, v, 1e-9)).mean()))
    g = np.array(g)
    i = int(np.argmax(g))
    return {"f_star": float(fs[i]), "growth_at_star": float(g[i]), "quarter_kelly": float(fs[i] / 4), "growth_at_quarter": float(g[int(np.argmin(np.abs(fs - fs[i] / 4)))])}


# ----------------------------------------------------------------- tidsserier
def autocorr(x, lag: int = 1) -> float | None:
    x = _clean(x)
    if len(x) < lag + 10:
        return None
    a, b = x[:-lag] - x.mean(), x[lag:] - x.mean()
    den = float((a * a).sum() + 1e-18)
    return float((a * b).sum() / den)


def variance_ratio(r, q: int = 5) -> dict | None:
    """Lo–MacKinlay: VR(q)=Var(q-dagars avkastning)/(q·Var(1 dag)). VR>1 = trend (momentum), VR<1 = återgång mot snittet.
    z-värde under slumpvandring (homoskedastiskt)."""
    r = _clean(r)
    n = len(r)
    if n < q * 20:
        return None
    mu = r.mean()
    v1 = ((r - mu) ** 2).sum() / (n - 1)
    rq = np.convolve(r, np.ones(q), mode="valid")
    m = q * (n - q + 1) * (1 - q / n)
    vq = ((rq - q * mu) ** 2).sum() / m
    vr = vq / v1
    se = math.sqrt(2 * (2 * q - 1) * (q - 1) / (3 * q * n))
    return {"q": q, "vr": float(vr), "z": float((vr - 1) / se), "n": n}


def classify_serie(r) -> dict | None:
    """Samlad bild: trend eller återgång, med säkerhet. Används för att säga vilken sorts strategi som har teoretiskt stöd."""
    r = _clean(r)
    out = {}
    for q in (2, 5, 10, 20):
        v = variance_ratio(r, q)
        if v:
            out[f"vr{q}"] = v
    ac = autocorr(r, 1)
    out["ac1"] = ac
    z5 = (out.get("vr5") or {}).get("z")
    if z5 is None:
        out["verdict"] = "för lite data"
    elif z5 <= -2:
        out["verdict"] = "återgår mot snittet (stöd för köp-dipp)"
    elif z5 >= 2:
        out["verdict"] = "trendar (stöd för köp-styrka)"
    else:
        out["verdict"] = "ingen säker skillnad från slumpvandring"
    return out


# ----------------------------------------------------------------- bevisdom
def evidence(r, n_trials: int = 1, block: int = 1, groups=None, label: str = "snittet") -> dict:
    """Samlad dom för en lista affärsutfall. Svenska etiketter som UI kan visa rakt av."""
    r = _clean(r)
    N = len(r)
    out: dict = {"n": N}
    if N < 10:
        out["verdict"] = "för_få"
        out["text"] = f"Bara {N} affärer – för få för att säga något."
        return out
    k = int((r > 0).sum())
    out.update({"mean": float(r.mean()), "median": float(np.median(r)), "win": k / N, "win_ci": wilson(k, N), "t": t_stat(r),
                "mean_ci": bootstrap_ci(r, block=block), "p": perm_pvalue(r), "dsr": deflated_sharpe(r, n_trials)})
    if groups is not None and len(groups) == N:
        cp = cluster_p(r, groups)
        if cp:
            out["p"], out["mean_ci"] = cp["p"], cp["ci"]
    p, lo = out["p"], (out["mean_ci"] or (None, None))[0]
    dsr = (out["dsr"] or {}).get("prob")
    if p is not None and p < 0.01 and lo is not None and lo > 0 and (dsr is None or dsr > 0.9):
        out["verdict"] = "stark"
        out["text"] = f"Starkt stöd: {label} är över noll även med osäkerhetsmarginal och efter justering för antal provade varianter."
    elif p is not None and p < 0.05 and lo is not None and lo > 0:
        out["verdict"] = "indikation"
        out["text"] = f"Indikation: {label} är över noll, men håller inte säkert efter justering för att vi provat många varianter."
    elif p is not None and p < 0.2:
        out["verdict"] = "svag"
        out["text"] = "Svag signal: kan lika gärna vara slump."
    else:
        out["verdict"] = "ingen"
        out["text"] = "Inget bevisat: resultatet går inte att skilja från slump."
    return out
