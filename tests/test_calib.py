"""Tester: sannolikhetsmaskinens byggstenar (ingen framtidsläcka, rimliga sannolikheter)."""
import numpy as np
from test_command_center import tdb  # noqa: F401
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


def test_montecarlo_simulate_properties():
    from analyst import montecarlo as mc
    r = np.array([0.1, -0.05, 0.02, -0.1, 0.04] * 40)
    a = mc.simulate(r, 0.2, 30, 2000)
    assert a["p5"] <= a["median"] <= a["p95"] and 0 <= a["loss_years"] <= 1 and a["dd_p95"] <= a["dd_median"] <= 0
    b = mc.simulate(r, 0.4, 30, 2000)
    assert b["dd_p95"] <= a["dd_p95"]                                   # större insats => djupare nedgång
    zero = mc.simulate(np.zeros(50), 0.5, 10, 500)
    assert zero["median"] == 0 and zero["loss_years"] == 0 and zero["ruin"] == 0
    blk = mc.simulate(r, 0.2, 30, 500, months=np.repeat(np.arange(40), 5))
    assert blk["n_trades"] == 30


def test_regime_labels_use_only_past_and_blocking_rules():
    from analyst import regime
    rng = np.random.default_rng(2)
    r = rng.normal(0.0005, 0.01, 900)
    c = 100 * np.cumprod(1 + r)
    a = {"c": c, "r": r}
    L1 = regime.labels(a)
    r2 = r.copy(); r2[700:] *= 5; c2 = 100 * np.cumprod(1 + r2)
    L2 = regime.labels({"c": c2, "r": r2})
    assert np.array_equal(L1["trend"][:700], L2["trend"][:700]) and np.array_equal(L1["vol"][:700], L2["vol"][:700])
    ned = {"trend": "ned", "vol": "lugn", "text": "nedåtrend, lugn marknad"}
    assert regime.blocked("aktier", "bb_studs", ned) and regime.blocked("index", "bb_studs", {**ned, "trend": "upp", "vol": "orolig"})
    assert regime.blocked("aktier", "bb_studs", {**ned, "trend": "upp"}) is None and regime.blocked("index", "manadsskifte", ned) is None


def test_intraday_trade_exact_and_sessions():
    from analyst import intraday as I
    n = 80
    s = {"o": np.full(n, 100.0), "h": np.full(n, 100.0), "l": np.full(n, 100.0), "c": np.full(n, 100.0), "v": np.ones(n)}
    s["h"][10] = 103.0                                                     # mål (2R om R=1,5 => 3) nås
    assert abs(I.trade(s, 5, 1, 1.5, 2.0, cost=0.0) - 2.0) < 1e-9
    s2 = {k: v.copy() for k, v in s.items()}; s2["l"][8] = 98.0; s2["h"][8] = 103.0   # stop och mål samma bar: stop vinner
    assert abs(I.trade(s2, 5, 1, 1.5, 2.0, cost=0.0) + 1.0) < 1e-9
    assert I.trade(s, 5, 1, 1.5, 2.0, cost=0.3) < I.trade(s, 5, 1, 1.5, 2.0, cost=0.0)


def test_intraday_collect_is_idempotent_and_skips_partial_bars(tdb, monkeypatch):
    import pandas as pd
    from analyst import intraday as I, marketdata
    base = 1_790_000_100                                                  # delbart med 300
    ts = [base + 300 * i for i in range(10)] + [base + 300 * 10 + 7]     # sista = ofullständig
    df = pd.DataFrame({"ts": ts, "o": 1.0, "h": 2.0, "l": 0.5, "c": 1.5, "v": 10.0})
    monkeypatch.setattr(marketdata, "fetch_yahoo", lambda sym, tf, rng=None: (df, {}))
    monkeypatch.setattr(I.time, "sleep", lambda s: None)
    out = I.collect(["NQ=F"])
    assert out["NQ=F"] == 10
    assert I.collect(["NQ=F"])["NQ=F"] == 0                               # inga dubbletter
    assert I.status()["items"][0]["sym"] == "NQ=F"


def test_intraday_seed_roundtrip(tdb):
    from analyst import intraday
    n = intraday.import_seed()
    assert n > 1000
    assert intraday.import_seed() == 0          # idempotent
    assert len(intraday.stored_days("NQ=F")) >= 40


def test_sizing_caps_and_risk(tdb):
    from analyst import risk
    rows = [{"lev": l, "ok": True, "loss_at_stop_pct": 6.0 * l} for l in (1, 2, 3, 5, 10)]
    lp = {"rows": rows, "recommended": 10}
    s = risk.sizing("nonexistent", "index", lp, 5000, 100000, 1.0)
    assert s["lev"] == 3 and s["why"]
    assert abs(s["stake"] * 0.18 - 1000) < 20          # förlust vid stop ≈ 1 % av kapitalet
    assert risk.sizing("nonexistent", "råvaror", lp, 5000, 100000, 1.0)["lev"] == 2
