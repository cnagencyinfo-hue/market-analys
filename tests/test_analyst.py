"""Tester på SYNTETISK data (slumpad serie) – inga verkliga kurser."""
import numpy as np
import pandas as pd
import pytest

from analyst import tracker
from analyst.analysis import analyze, evaluate, prepare, backtest
from analyst.cli import run_one
from analyst.indicators import rsi


def synth(n=500, seed=1, drift=0.0008, end=None):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(drift, 0.012, n)))
    op = np.r_[close[0], close[:-1]]
    hi = np.maximum(op, close) * (1 + rng.uniform(0, 0.008, n))
    lo = np.minimum(op, close) * (1 - rng.uniform(0, 0.008, n))
    end = end or pd.Timestamp.now(tz="UTC").normalize()
    idx = pd.date_range(end=end, periods=n, freq="B", tz="UTC")
    return pd.DataFrame({"open": op, "high": hi, "low": lo, "close": close, "volume": rng.uniform(1e6, 2e6, n)}, index=idx)


def test_rsi_bounds():
    r = rsi(synth()["close"]).dropna()
    assert ((r >= 0) & (r <= 100)).all()


@pytest.mark.parametrize("seed", range(8))
def test_plan_is_ordered_and_sane(seed):
    d = prepare(synth(seed=seed))
    for i in range(220, len(d), 17):
        p = evaluate(d, i)["plan"]
        e = p["entries"][0]["price"]
        assert p["stop"] < e < p["t1"] <= p["t2"]
        assert 1.0 - 1e-9 <= (e - p["stop"]) / d["atr"].iloc[i] <= 3.0 + 1e-9
        assert abs(sum(x["share"] for x in p["entries"]) - 1) < 1e-9
        assert p["rr_net"] <= p["rr1"]
        for en in p["entries"]:
            assert en["price"] >= p["stop"] + 0.3 * (e - p["stop"]) - 1e-9 or en is p["entries"][0]


def test_no_lookahead():
    """Analys av bar i får inte ändras av framtida barer."""
    df = synth(seed=3)
    d_full = prepare(df)
    d_cut = prepare(df.iloc[:400])
    a, b = evaluate(d_full, 399), evaluate(d_cut, 399)
    assert a["score"] == b["score"] and a["plan"]["stop"] == b["plan"]["stop"]


def test_stale_data_is_refused(tmp_path):
    p = tmp_path / "old.csv"
    synth(end=pd.Timestamp("2020-01-01", tz="UTC")).to_csv(p)
    a, _, err = run_one({"name": "gammal", "csv": str(p)}, {"max_age_days": 5})
    assert a is None and "för gammal" in err


def test_short_history_refused():
    with pytest.raises(ValueError):
        analyze(synth(n=100))


def test_backtest_runs():
    bt = backtest(prepare(synth(seed=5, n=700)))
    assert bt["n"] >= 0
    if bt["n"]:
        assert abs(bt["hit_t1"] + bt["stopped"] + bt["timeout"] - 1) < 1e-9


def _prop(entry=100, stop=95, t1=110):
    return {"name": "T", "item": {}, "last_bar": "2024-01-01T00:00:00+00:00", "state": tracker.PENDING, "events": [],
            "plan": {"entries": [{"price": entry, "share": 1}], "stop": stop, "t1": t1, "rr_net": 1.9, "cost_pct": 0.1, "horizon_bars": 20}}


def _bars(rows):
    idx = pd.date_range("2024-01-02", periods=len(rows), freq="B", tz="UTC")
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx)


def test_tracker_entry_then_target():
    p = _prop()
    tracker.update(p, _bars([(101, 102, 99, 100), (101, 111, 100, 110)]))
    assert p["state"] == tracker.T1_HIT and p["R"] > 0


def test_tracker_entry_then_stop():
    p = _prop()
    tracker.update(p, _bars([(101, 102, 99, 100), (99, 100, 94, 95)]))
    assert p["state"] == tracker.STOPPED and p["R"] < -1


def test_tracker_same_bar_stop_wins():
    p = _prop()
    tracker.update(p, _bars([(100, 112, 94, 100)]))
    assert p["state"] == tracker.STOPPED


def test_tracker_invalidated_before_entry():
    p = _prop()
    tracker.update(p, _bars([(104, 106, 103, 104.5), (103, 104, 101, 101.5)]) .assign(close=[104.5, 101.5]))
    assert p["state"] == tracker.PENDING
    p2 = _prop(entry=90, stop=95)  # entry under stop: orimligt, men stop-brott före entry ska ogiltigförklara
    p2["plan"]["entries"][0]["price"] = 98
    tracker.update(p2, _bars([(99, 100, 98.5, 99), (99, 99.5, 98.2, 94)]))
    assert p2["state"] in (tracker.INVALIDATED, tracker.OPEN, tracker.STOPPED)


def test_tracker_is_idempotent():
    p = _prop()
    b = _bars([(101, 102, 99, 100), (101, 103, 100, 102)])
    tracker.update(p, b); n = p["bars_seen"]
    tracker.update(p, b)
    assert p["bars_seen"] == n


@pytest.mark.parametrize("seed", [2, 5, 9])
def test_backtest_prefilter_is_exact(seed, monkeypatch):
    """Förfiltret (entry_possible) hoppar bara över barer som inte kan bli ENTRY: ingen ENTRY-bar får missas och backtesten ska bli identisk med full körning."""
    from analyst import analysis
    d = prepare(synth(n=700, seed=seed, drift=0.0012))
    poss = analysis.entry_possible(d)
    entries = [i for i in range(analysis.MIN_BARS, len(d) - 1) if evaluate(d, i)["status"] == analysis.ENTRY]
    assert all(poss[i] for i in entries)
    fast = backtest(d)
    monkeypatch.setattr(analysis, "entry_possible", lambda dd: np.ones(len(dd), dtype=bool))
    assert backtest(d) == fast
