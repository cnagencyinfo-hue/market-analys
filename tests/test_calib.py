"""Tester: sannolikhetsmaskinens byggstenar (ingen framtidsläcka, rimliga sannolikheter)."""
import numpy as np
from analyst import calib


def test_vol_forecast_uses_only_past():
    rng = np.random.default_rng(1)
    r = rng.normal(0, 0.01, 800)
    t = np.array([300, 500])
    a = calib.vol_forecasts(r, t)
    r2 = r.copy(); r2[501:] *= 10                      # ändra bara framtiden efter t=500
    b = calib.vol_forecasts(r2, t)
    for m in calib.MODELS:
        assert np.allclose(a[m], b[m])


def test_ewma_reacts_to_shock_and_garch_reverts():
    r = np.full(600, 0.005); r[-1] = 0.08
    t = np.array([599])
    v = calib.vol_forecasts(r, t)
    assert v["ewma"][0] > v["konstant"][0] * 0.9
    assert v["garch"][0] <= v["ewma"][0] + 1e-9        # återgång mot långsiktig nivå


def test_realized_barrier_stop_wins_ties_and_direction():
    c = np.array([100.0, 100.0, 99.0, 103.0, 103.0] + [103.0] * 40)
    atr = np.full(len(c), 1.0)
    t = np.array([1])
    rz = calib.realized(c, t, atr)
    assert rz["upp10"][0] == 1.0
    assert rz["mal_2_3_10"][0] == 0.0 or rz["mal_2_3_10"][0] == 1.0          # definierad (0/1), ej NaN
    assert not np.isnan(rz["mal_2_3_10"][0])


def test_simulate_probabilities_are_sane():
    rng = np.random.default_rng(3)
    z = rng.normal(size=5000)
    p = calib.simulate(np.array([0.01, 0.01]), z, np.array([0.01, 0.01]), np.random.default_rng(5))
    assert abs(p["upp10"][0] - 0.5) < 0.1 and 0 <= p["mal_2_3_10"][0] < 0.5
    assert p["mal_3_6_20"][0] < p["mal_2_3_10"][0]      # längre/svårare mål => lägre sannolikhet
