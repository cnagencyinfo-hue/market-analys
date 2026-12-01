"""Tester för portföljmodulen (trendföljning). SYNTETISK data – inklusive en maktkontroll: motorn MÅSTE hitta trender när de finns."""
import numpy as np
import pandas as pd
import pytest

from analyst import portfolio as pf


def make_closes(n_days=4500, n_mkts=8, seed=1, trend=0.0, regime_len=250, vol=0.01):
    """trend>0: persistenta regimer (drift ±trend/dag som byter tecken slumpmässigt) => trendföljning ska ha en fördel.
    trend=0: ren slumpvandring => ingen fördel finns."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2000-01-03", periods=n_days)
    cols = {}
    for m in range(n_mkts):
        reg = np.repeat(rng.choice([-1.0, 1.0], size=n_days // regime_len + 2), regime_len)[:n_days]
        r = reg * trend + rng.normal(0, vol, n_days)
        cols[f"m{m}"] = 100 * np.exp(np.cumsum(r))
    return pd.DataFrame(cols, index=idx)


def test_power_trend_following_wins_when_trends_exist():
    c = make_closes(trend=0.0012, seed=3)
    e = pf.evaluate(c)
    A, C = e["variants"]["A_lang_kort"]["raw"]["sharpe"], e["variants"]["C_kontroll_alltid_lang_riskskalad"]["raw"]["sharpe"]
    assert A > C + 0.5 and A > 0.8                                     # med riktiga trender ska A klart slå kontrollen
    assert e["tests"]["A_vs_kontroll"]["p_one_sided"] < 0.05           # och testet ska SE det (annars är motorn blind)


def test_no_edge_found_in_pure_noise():
    ps = []
    for seed in (5, 6, 7, 8):
        e = pf.evaluate(make_closes(trend=0.0, seed=seed, n_days=3500))
        ps.append(e["tests"]["A_vs_kontroll"]["p_one_sided"])
        assert abs(e["variants"]["A_lang_kort"]["raw"]["sharpe"]) < 0.8     # ingen "magisk" fördel av slump
    assert sum(p < 0.05 for p in ps) <= 1                                  # falska positiva hålls nere


def test_signals_and_weights_are_causal():
    c = make_closes(trend=0.0008, seed=2, n_days=1500)
    T = 1000
    full, cut = c, c.iloc[:T + 1]
    s_full, s_cut = pf.trend_signal(full), pf.trend_signal(cut)
    assert np.allclose(s_full.iloc[:T + 1].fillna(0).values, s_cut.fillna(0).values)
    r_f, _ = pf.clean_returns(full); r_c, _ = pf.clean_returns(cut)
    v_f, v_c = pf.ewma_vol(r_f), pf.ewma_vol(r_c)
    assert np.allclose(v_f.iloc[:T + 1].fillna(0).values, v_c.fillna(0).values)
    valid = c.notna() & c.shift(252).notna()
    w_f = pf.target_weights(s_full, v_f, valid)
    w_c = pf.target_weights(s_cut, v_c, valid.iloc[:T + 1])
    assert np.allclose(w_f.iloc[:T + 1].values, w_c.values)


def test_lag_is_exact_no_look_ahead_in_pnl():
    """Vikter bestäms vid månadsslut och gäller från NÄSTA dag. En kursrörelse på själva beslutsdagen får aldrig ge vinst."""
    idx = pd.bdate_range("2021-01-04", periods=120)
    ends = list(idx[pf._month_end_mask(idx)])
    w = pd.DataFrame({"a": 1.0}, index=idx)                              # vill alltid vara lång 1x
    first_end = ends[0]
    after = idx[list(idx).index(first_end) + 1]
    # 1) +10 % på första beslutsdagen: positionen finns inte än => ingen vinst (och ingen kostnad)
    r1 = pd.DataFrame({"a": 0.0}, index=idx)
    r1.loc[first_end, "a"] = 0.10
    net1, _ = pf.run_strategy(r1, w)
    assert net1.loc[first_end] == 0.0 and net1.loc[:first_end].abs().sum() == 0
    # 2) +10 % dagen efter beslutet: positionen är aktiv => vinst minus kostnad för att öppna den
    r2 = pd.DataFrame({"a": 0.0}, index=idx)
    r2.loc[after, "a"] = 0.10
    net2, _ = pf.run_strategy(r2, w)
    assert net2.loc[after] == pytest.approx(0.10 - pf.COST_ONE_WAY * 1.0, abs=1e-12)
    # 3) en rörelse FÖRE beslutet påverkar inte vikterna som hålls efter det (inga framåtblickande vikter)
    assert net2.loc[:first_end].abs().sum() == 0


def test_costs_reduce_returns_and_long_only_has_no_shorts():
    c = make_closes(trend=0.0008, seed=4, n_days=2500)
    r, _ = pf.clean_returns(c)
    valid = c.notna() & c.shift(252).notna()
    vol, sig = pf.ewma_vol(r), pf.trend_signal(c)
    w_lo = pf.target_weights(sig, vol, valid, long_only=True)
    assert (w_lo >= 0).all().all()
    assert (pf.target_weights(sig, vol, valid).abs() <= pf.MAX_LEV / 1 + 1e-9).all().all()
    gross = (w_lo.where(pf._month_end_mask(r.index)).ffill().fillna(0).shift(1).fillna(0) * r.fillna(0)).sum(axis=1)
    net, info = pf.run_strategy(r, w_lo)
    assert net.sum() < gross.sum() and info["turnover_per_year"] > 0


def test_outliers_zeroed_and_month_end_mask():
    idx = pd.bdate_range("2020-01-01", periods=60)
    c = pd.DataFrame({"a": np.linspace(100, 110, 60)}, index=idx)
    c.iloc[30:, 0] *= 3.0                                                # +200 % hopp = kontraktsrullning/dataglapp
    r, n = pf.clean_returns(c)
    assert n == 1 and r.iloc[30, 0] == 0.0 and r.abs().max().max() < 0.25
    m = pf._month_end_mask(idx)
    assert m.sum() == 3 and idx[m][0].month == 1 and idx[m][0] == max(d for d in idx if d.month == 1)


def test_bootstrap_identical_series_gives_zero_diff():
    x = np.random.default_rng(1).normal(0.0003, 0.01, 2000)
    t = pf.block_bootstrap_diff(x, x.copy(), n_boot=200)
    assert t["diff"] == 0 and t["ci95"] == [0.0, 0.0]
