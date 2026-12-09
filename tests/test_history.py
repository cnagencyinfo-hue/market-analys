"""Tester för historikmodulen. SYNTETISK data med kända facit."""
import re

import numpy as np
import pandas as pd
import pytest

from analyst import db, history
from test_command_center import tdb  # noqa: F401
from test_improvements import _client


@pytest.fixture(autouse=True)
def _clear():
    history._CACHE.clear()
    yield
    history._CACHE.clear()


def put(asset, rets, start="2013-01-02"):
    idx = pd.bdate_range(start, periods=len(rets))
    c = 100 * np.cumprod(1 + np.asarray(rets))
    with db.tx() as cx:
        cx.executemany("INSERT OR REPLACE INTO bars(asset_id,tf,ts,o,h,l,c,v) VALUES(?,'1d',?,?,?,?,?,0)",
                       [(asset, int(t.timestamp()), x, x, x, x) for t, x in zip(idx, c)])
    return idx


def test_drawdown_recovery_and_leverage_facit(tdb):
    n = 3200
    r = np.full(n, 0.0004)
    crash = 1500
    r[crash] = -0.20                                                        # en enda dag på -20 %
    idx = put("gold", r)
    h = history.build("gold")
    assert h["ok"] and h["years"] > 12
    dd = h["max_drawdown"]
    assert dd["pct"] == pytest.approx(-0.20, abs=0.002) and dd["trough"] == str(idx[crash].date())
    assert dd["recovery_days"] is not None and 400 < dd["recovery_days"] < 1300            # 0,04 %/dag => ~560 handelsdagar tillbaka
    lv = h["leveraged"]
    assert lv["2"]["max_dd"] == pytest.approx(-0.40, abs=0.03)                           # x2: ca -40 %
    assert lv["5"]["wiped"] is True and lv["5"]["max_dd"] < -0.97                         # x5: 1 - 5*0,20 = 0 => totalförlust
    assert lv["10"]["wiped"] and lv["2"]["wiped"] is False
    assert h["returns"]["10"]["total"] > 0 and set(h["returns"]) == {"1", "3", "5", "10"}


def test_seasonality_detects_a_built_in_november_effect_and_flags_noise_as_weak(tdb):
    rng = np.random.default_rng(4)
    idx = pd.bdate_range("2010-01-04", periods=3600)
    r = rng.normal(0, 0.002, len(idx))
    r[idx.month == 11] += 0.0025                                                          # ca +5 %/månad bara i november
    put("nov", r, "2010-01-04")
    h = history.build("nov")
    s = h["seasonality"]
    best = max(s.values(), key=lambda x: x["mean"])
    assert best["month"] == "november" and best["mean"] > 0.03 and best["hit"] > 0.9 and h["seasonality_strong"] is True
    assert any("november" in f["text"] and "Ovanligt tydligt" in f["text"] for f in h["facts"])
    # ren slump: inget mönster ska kallas starkt
    history._CACHE.clear()
    put("noise", np.random.default_rng(9).normal(0.0003, 0.01, 3600), "2010-01-04")
    hn = history.build("noise")
    assert hn["seasonality_strong"] is False
    assert any("slump" in f["text"] for f in hn["facts"] if f["icon"] == "🌤")


def test_facts_are_short_swedish_and_complete(tdb):
    put("x", np.random.default_rng(1).normal(0.0004, 0.01, 3000))
    h = history.build("x")
    icons = [f["icon"] for f in h["facts"]]
    assert 5 <= len(h["facts"]) <= 8 and {"📈", "📉", "📍", "🧭", "⚠"} <= set(icons)
    for f in h["facts"]:
        assert len(f["text"]) < 230 and not re.search(r"\d\.\d", f["text"])                # svensk decimalkomma, hållbart korta rader
    assert h["trend"]["above_sma200_now"] in (True, False) and 0 <= h["trend"]["share_time_above"] <= 1
    assert "hävstång" in [f["text"] for f in h["facts"] if f["icon"] == "⚠"][0]


def test_too_little_history_and_corrupt_mixed_granularity(tdb):
    put("short", np.full(300, 0.001))
    assert history.build("short")["ok"] is False
    base = 1_500_000_000
    with db.tx() as cx:                                                                       # månadsdata blandad före dagsdata: ska kapas
        cx.executemany("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v) VALUES('mix','1d',?,1,1,1,?,0)", [(base + k * 30 * 86400, 100 + k) for k in range(30)])
    put("mix", np.full(900, 0.0005), "2020-01-02")
    h = history.build("mix")
    assert h["ok"] and h["from"] >= "2020-01-01"


def test_history_endpoint(tmp_path, monkeypatch):
    server, c = _client(tmp_path, monkeypatch)
    with c:
        c.cookies.set("cc_token", server.token())
        H = {"X-Requested-With": "cc"}
        assert c.get("/api/asset/finns-inte/history", headers=H).status_code == 404
        db.x("INSERT INTO assets(id,name,grp,sort) VALUES('zz','ZZ','T',1)")
        put("zz", np.random.default_rng(2).normal(0.0004, 0.01, 2500))
        r = c.get("/api/asset/zz/history", headers=H).json()
        assert r["ok"] and r["asset_id"] == "zz" and len(r["facts"]) >= 5
