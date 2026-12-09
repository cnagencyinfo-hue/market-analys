"""Tester för spelboken (miljontals scenarier). SYNTETISK data med kända facit."""
import time

import numpy as np
import pandas as pd
import pytest

from analyst import db, playbook as pb
from test_command_center import tdb  # noqa: F401

ZERO = {"lev_spread_pct": 0, "spread_pct": 0, "slippage_pct": 0, "financing_rate_pct": 0, "product_fee_pct": 0}


def mk(o, h, l, c, atr=2.0):
    n = len(c)
    ts = (pd.bdate_range("2020-01-06", periods=n).astype("int64") // 10**9).values if False else np.array([1_578_268_800 + 86400 * k for k in range(n)], dtype=np.int64)
    c = np.array(c, float)
    r = np.r_[0.0, c[1:] / c[:-1] - 1]
    return {"o": np.array(o, float), "h": np.array(h, float), "l": np.array(l, float), "c": c, "ts": ts, "atr": np.full(n, atr), "sma200": np.full(n, 90.0), "r": r}


def test_exits_stop_target_gap_time_and_stop_first():
    E = np.array([0])
    # mål 102 nås dag 2
    a = mk([100, 100, 100.5, 100], [100, 101, 103, 101], [100, 99, 100, 99], [100, 100.5, 102.5, 100])
    kx, px = pb.exits(a, E, 1.0, 1.0, 3)
    assert (kx[0], px[0]) == (2, 102.0)
    # samma dag både stop (97,5 ≤ 98) och mål (103 ≥ 102): stop först
    a = mk([100, 100, 100.5, 100], [100, 101, 103, 101], [100, 99, 97.5, 99], [100, 100.5, 100, 100])
    kx, px = pb.exits(a, E, 1.0, 1.0, 3)
    assert (kx[0], px[0]) == (2, 98.0)
    # gap ned dag 1: fylls på öppning 97 (sämre än stop 98)
    a = mk([100, 97, 97, 97], [100, 98, 98, 98], [100, 96, 96, 96], [100, 97, 97, 97])
    kx, px = pb.exits(a, E, 1.0, 1.0, 3)
    assert (kx[0], px[0]) == (1, 97.0)
    # gap upp: fylls på öppning 103
    a = mk([100, 103, 103, 103], [100, 104, 104, 104], [100, 102, 102, 102], [100, 103, 103, 103])
    kx, px = pb.exits(a, E, 1.0, 1.0, 3)
    assert (kx[0], px[0]) == (1, 103.0)
    # ingen träff: tidsutgång dag 3 på stängning
    a = mk([100, 100, 100, 100], [100, 101, 101, 101], [100, 99.5, 99.5, 99.5], [100, 100.2, 100.4, 100.6])
    kx, px = pb.exits(a, E, 1.0, 1.0, 3)
    assert (kx[0], px[0]) == (3, 100.6)


def test_vectorised_product_return_matches_explicit_loop_and_dead_product():
    rng = np.random.default_rng(3)
    c = 100 * np.cumprod(1 + rng.normal(0, 0.01, 60))
    a = mk(c, c * 1.01, c * 0.99, c)
    cs = pb.lev_tables(a)
    E = np.array([5, 10, 20])
    kx = np.array([4, 1, 7])
    px = np.array([c[5 + 4] * 1.01, c[10 + 1] * 0.995, c[20 + 7]])
    for L in (1, 5, 15):
        got = pb.product_returns(a, cs[L], L, E, kx, px, ZERO)
        for k, e in enumerate(E):
            v = 1.0
            for j in range(1, kx[k]):
                v *= max(0.0, 1 + L * a["r"][e + j])
            v *= max(0.0, 1 + L * (px[k] / c[e + kx[k] - 1] - 1))
            assert got[k] == pytest.approx(v - 1, abs=1e-9)
    # en dag på -25 % med x5 => produkten är död (-100 %)
    c2 = np.array([100, 100, 75, 75, 75, 75], float)
    a2 = mk(c2, c2, c2, c2)
    cs2 = pb.lev_tables(a2)
    r = pb.product_returns(a2, cs2[5], 5, np.array([1]), np.array([3]), np.array([75.0]), ZERO)
    assert r[0] == pytest.approx(-1.0, abs=1e-6)


def _put(aid, grp, rets, start="1990-01-01"):
    db.x("INSERT INTO assets(id,name,grp,sort) VALUES(?,?,?,1)", (aid, aid, grp))
    idx = pd.bdate_range(start, periods=len(rets))
    c = 100 * np.cumprod(1 + rets)
    o = np.r_[100.0, c[:-1]]
    with db.tx() as cx:
        cx.executemany("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v) VALUES(?,'1d',?,?,?,?,?,0)",
                       [(aid, int(t.timestamp()), float(oo), float(max(oo, cc) * 1.004), float(min(oo, cc) * 0.996), float(cc)) for t, oo, cc in zip(idx, o, c)])


def test_run_counts_scenarios_selects_on_is_and_detects_trend_but_not_noise(tdb):
    rng = np.random.default_rng(7)
    n = 5200
    _put("trend", "Index", rng.normal(0.0012, 0.008, n))                      # stark, jämn upptrend
    _put("walk", "Råvaror", rng.normal(0.0, 0.011, n))                         # ren slumpvandring
    _put("stock", "USA storbolag", rng.normal(0.0004, 0.014, n))
    t0 = time.time()
    out = pb.run()
    assert time.time() - t0 < 300
    assert out["ok"] and out["scenarios"] > 1_500_000                         # miljontals scenarier
    assert set(out["classes"]) == {"index", "råvaror", "aktier"} and out["assets"] == {"råvaror": 1, "index": 1, "aktier": 1}
    # kraftkontroll: i en jämn upptrend ska något stop/mål-par ge PLUS på testdelen även med x1
    best = out["classes"]["index"]["regimes"]["alla"]["best"]
    assert best["1"]["oos"] is not None and best["1"]["oos"]["mean"] > 0 and best["1"]["oos"]["win"] > 0.5
    # slump: ingen inställning med hävstång x10+ ska vara lönsam i genomsnitt efter kostnader på testdelen
    for L in ("10", "15"):
        b = out["classes"]["råvaror"]["regimes"]["alla"]["best"].get(L)
        if b and b["oos"]:
            assert b["oos"]["mean"] < 0.02
    # val sker på urvalsdelen: vald inställning har det högsta t-värdet bland kandidaterna i urvalet
    for cls in out["classes"].values():
        reg = cls["regimes"]["alla"]
        for L, b in reg["best"].items():
            tv = b["is"]["t"]
            others = [r["is"]["t"] for k, r in reg["grid"].items() if k.startswith(f"{L}|") and r.get("is") and r["is"]["t"] is not None and r["is"]["n"] >= pb.MIN_N_IS and r["is"]["months"] >= pb.MIN_MONTHS_IS]
            assert tv >= max(others) - 1e-9
    assert out["classes"]["index"]["regimes"]["alla"]["split"] > out["classes"]["index"]["from"]
    # hävstångsnötning: högre hävstång ger sämre snitt i slump, och stora förluster blir vanligare
    g = out["classes"]["råvaror"]["regimes"]["alla"]["grid"]
    r1, r15 = g["1|1.0|1.0|10"]["oos"], g["15|1.0|1.0|10"]["oos"]
    assert r15["mean"] < r1["mean"] and r15["big_loss"] >= r1["big_loss"]
    assert pb.latest()["ts"] == out["ts"]


def test_lookup_uses_nearest_grid_point(tdb):
    pbk = {"classes": {"index": {"from": "1990-01", "to": "2020-01", "regimes": {"alla": {"split": "2010-01", "best": {}, "grid": {"5|1.0|1.0|10": {"is": {"n": 9}, "oos": {"n": 5, "mean": 0.01}}}}}}}}
    r = pb.lookup(pbk, "index", "alla", 4.6, 1.1, 0.9, 9)
    assert r and (r["lev"], r["stop_atr"], r["target_atr"], r["hold"]) == (5, 1.0, 1.0, 10) and r["oos"]["mean"] == 0.01
    assert pb.lookup(pbk, "aktier", "alla", 5, 1, 1, 10) is None and pb.lookup(None, "index", "alla", 5, 1, 1, 10) is None
