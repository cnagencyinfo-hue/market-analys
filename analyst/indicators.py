"""Tekniska indikatorer. Alla är kausala (använder bara data fram till aktuell bar)."""
from __future__ import annotations

import numpy as np
import pandas as pd


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return 100 - 100 / (1 + up / dn)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    c = d["close"]
    for n in (20, 50, 200):
        d[f"sma{n}"] = c.rolling(n).mean()
    d["macd"] = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    d["macd_sig"] = d["macd"].ewm(span=9, adjust=False).mean()
    d["macd_hist"] = d["macd"] - d["macd_sig"]
    d["rsi"] = rsi(c)
    d["atr"] = atr(d)
    d["has_volume"] = bool(d["volume"].tail(60).median() > 0)
    d["vol_ratio"] = d["volume"] / d["volume"].rolling(20).mean()
    d["hh20"] = d["high"].rolling(20).max().shift(1)  # högsta av de 20 föregående barerna
    return d


def pivots(df: pd.DataFrame, i: int, w: int = 5, lookback: int = 250):
    """Bekräftade swing-toppar/-bottnar (kräver w barer efter pivoten => ingen framåtblick)."""
    h, l = df["high"].values, df["low"].values
    lo = max(0, i - lookback)
    highs, lows = [], []
    for j in range(lo + w, i - w + 1):
        if h[j] == h[j - w : j + w + 1].max():
            highs.append((j, float(h[j])))
        if l[j] == l[j - w : j + w + 1].min():
            lows.append((j, float(l[j])))
    return highs, lows


def cluster_levels(prices: list[float], tol: float) -> list[tuple[float, int]]:
    """Slår ihop prisnivåer inom `tol`. Returnerar (nivå, antal beröringar)."""
    groups: list[list[float]] = []
    for p in sorted(prices):
        if groups and p - groups[-1][-1] <= tol:
            groups[-1].append(p)
        else:
            groups.append([p])
    return [(float(np.mean(g)), len(g)) for g in groups]
