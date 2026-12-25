"""Nasdaq-fokus och Nasdaq-dagen: rätt urval, rätt notiser, och en uppspelning som inte lovar något."""
import json
import time

import numpy as np
import pytest

from analyst import db, deals, monitor
from analyst import nasdaqday as N
from test_command_center import tdb  # noqa: F401


def _days(n=40, seed=2, sd=0.0008):
    g, out, p = np.random.default_rng(seed), [], 25000.0
    for k in range(n):
        c = p * np.exp(np.cumsum(g.normal(0, sd, 78)))
        o = np.r_[p, c[:-1]]
        out.append({"date": str(np.datetime64("2026-09-01") + k), "o": o, "c": c, "h": np.maximum(o, c) * (1 + abs(g.normal(0, sd / 2, 78))), "l": np.minimum(o, c) * (1 - abs(g.normal(0, sd / 2, 78)))})
        p = c[-1]
    return out


def test_replay_is_fair_and_calibrated():
    d = _days()
    r = N.pool(d)
    x = N.replay(r, 25000, 2, 24900, 25100, n=20000)
    assert abs((x["end"] > 0).mean() - 0.5) < 0.03 and abs(x["target"] - x["stop"]) < 0.04
    assert x["target"] + x["stop"] + x["neither"] == pytest.approx(1)
    assert (np.diff(x["band"], axis=1) >= 0).all() and len(x["band"]) == 78 - 2
    assert 0.75 <= N.coverage(d, r) <= 1


def test_time_of_day_is_kept():
    """Vild öppning och lugn eftermiddag ska synas i uppspelningen – annars är det fel dag som simuleras."""
    d = _days()
    for x in d:
        for k in ("o", "h", "l", "c"):
            x[k] = x[k].copy()
            x[k][40:] = x["c"][39]
    b = N.replay(N.pool(d), 100, 45)["band"]
    assert np.ptp(b[-1]) < 1e-3 < np.ptp(N.replay(N.pool(d), 100, 2)["band"][-1])


def test_rule_and_outcome_stop_first():
    d = {k: np.full(78, 100.0) for k in "ohlc"}
    d["h"][:3], d["l"][:3] = 102, 98
    d["c"][5] = d["h"][5] = 103
    p = N.rule(d)
    assert p == {"i": 5, "entry": 103.0, "stop": 100.0, "target": 106.0} and N.rule(d, 5) is None
    d["h"][7], d["l"][7], d["l"][6], d["o"][7] = 107, 99, 101, 102
    assert N.outcome(d, p)[0] == "stop"                                             # samma stapel når båda: räknas som stop
    d["l"][7] = 101
    assert N.outcome(d, p)[0] == "target"


def test_view_replays_last_day_when_closed(tdb, monkeypatch):  # noqa: F811
    days = _days()
    monkeypatch.setattr(N.intraday, "stored_days", lambda s: days)
    N._C.update(key=None, cov=(None, None))
    v = N.view(1798200000)                                                          # juldagen 2026: stängt
    assert v["available"] and not v["live"] and v["date"] == days[-1]["date"] and v["history"]["days"] == 40
    json.dumps(v, allow_nan=False)
    monkeypatch.setattr(N.intraday, "stored_days", lambda s: days[:10])
    assert not N.view(1798200000)["available"]


def test_early_close_days():
    from datetime import date
    assert N._early_close(date(2026, 11, 27)) and N._early_close(date(2026, 12, 24)) and not N._early_close(date(2026, 11, 26)) and not N._early_close(date(2026, 12, 23))


def _cand(aid):
    return {"asset_id": aid, "pk": {"name": aid}, "sf": {}, "prio": 1, "lev": 3, "z": {"stake": 5000}, "venue": {"ok": True}}


def test_only_nasdaq_by_default(tdb, monkeypatch):  # noqa: F811
    seen = []
    monkeypatch.setattr(deals.events_cal, "blackout", lambda p: False)
    monkeypatch.setattr(deals, "candidates", lambda md: ([_cand("nasdaq-100"), _cand("tesla")], [_cand("guld")]))
    monkeypatch.setattr(deals, "_card", lambda *a: {})
    monkeypatch.setattr(deals.risk, "pick_buys", lambda c: seen.append([x["asset_id"] for x in c]) or [])
    r = deals.build(None)
    assert seen == [["nasdaq-100"]] and r["outside"] == ["tesla", "guld"] and r["focus_mode"] == "nasdaq"
    db.set_setting("focus_mode", "alla")
    assert deals.build(None)["outside"] == [] and seen[-1] == ["nasdaq-100", "tesla"]


def test_noise_about_others_is_not_pushed_but_positions_always_are(tdb):  # noqa: F811
    sev = lambda k: db.one("SELECT severity FROM events WHERE kind=? ORDER BY id DESC LIMIT 1", (k,))["severity"]          # noqa: E731
    monitor._alarm("fast_move", "x", "high", "tesla", dedupe="a")
    assert sev("fast_move") == "medium"
    monitor._alarm("fast_move", "x", "high", "nasdaq-100", dedupe="b")
    assert sev("fast_move") == "high"
    monitor._alarm("stop_hit", "x", "critical", "tesla", dedupe="c")
    assert sev("stop_hit") == "critical"
    db.set_setting("focus_mode", "alla")
    monitor._alarm("fast_move", "x", "high", "tesla", dedupe=f"d{time.time()}")
    assert sev("fast_move") == "high"


def test_other_assets_are_logged_but_never_pushed(tdb, monkeypatch):  # noqa: F811
    from analyst import memory, strategies
    logged = []
    monkeypatch.setattr(strategies, "table", lambda: {"per_asset": {}})
    monkeypatch.setattr(deals, "candidates", lambda md: ([_cand("tesla")], []))
    monkeypatch.setattr(memory, "log_signal", lambda *a: logged.append((a[0], a[-1])))
    assert monitor.check_strategy_signals(None) == 0 and logged == [("tesla", "utanför Nasdaq-fokus")]
    assert not db.q("SELECT 1 FROM events WHERE kind='buy_signal'")


def test_live_day_uses_only_finished_bars(tdb, monkeypatch):  # noqa: F811
    """Mitt i börsdagen: spelar upp från senaste AVSLUTADE stapel. Lucka i datan eller källa nere => repris av senaste hela dagen."""
    from datetime import datetime
    import pandas as pd
    from analyst import marketdata
    days = _days()
    t0 = int(datetime(2026, 12, 21, 9, 30, tzinfo=N.NY).timestamp())
    x = days[-1]
    df = pd.DataFrame({"ts": [t0 + i * 300 for i in range(20)], **{k: x[k][:20] for k in "ohlc"}, "v": 1.0})
    monkeypatch.setattr(N.intraday, "stored_days", lambda s: days)
    for frame, live in ((df, True), (df.drop(index=7), False)):
        monkeypatch.setattr(marketdata, "fetch_yahoo", lambda *a, _f=frame: (_f, {}))
        N._C.update(key=None, live_at=0.0, live=None, cov=(None, None))
        v = N.view(t0 + 19 * 300 + 60)                                               # stapel 19 (den 20:e) pågår fortfarande
        assert v["live"] == live and v["k"] == (18 if live else v["k"])
        if live:
            assert v["start_time"] == "17:05" and len(v["band"]) == 78 - 18 and v["age_s"] == 60
    monkeypatch.setattr(marketdata, "fetch_yahoo", lambda *a: (_ for _ in ()).throw(OSError("nere")))
    N._C.update(key=None, live_at=0.0, live=None)
    assert not N.view(t0 + 6000)["live"]
