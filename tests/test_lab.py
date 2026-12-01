"""Tester för strategilabbet. SYNTETISK data."""
import numpy as np
import pytest

from analyst import db, lab
from analyst.indicators import add_indicators
from test_analyst import synth
from test_command_center import tdb  # noqa: F401
from test_improvements import ResearchMD, gap_df

ZERO = {"lev_spread_pct": 0, "spread_pct": 0, "slippage_pct": 0, "financing_rate_pct": 0, "product_fee_pct": 0}


def arr(*v):
    return np.array(v, dtype=float)


def test_simulate_stop_target_time_and_stop_first():
    # entry 100, ATR 2, stop 2 ATR = 96, mål 3 ATR = 106
    o, h, l, c = arr(100, 101, 102), arr(101, 107, 103), arr(95, 100, 101), arr(100, 105, 102)
    R, why, j, xp = lab.simulate(o, h, l, c, 0, 100.0, 2.0, 2.0, 3.0, 3, 0.0)
    assert why == "STOP" and R == -1.0 and xp == 96.0                      # första barens low 95 ≤ 96 => stop (även om mål nås senare)
    o, h, l, c = arr(100, 101, 102), arr(101, 107, 103), arr(99, 100, 101), arr(100, 105, 102)
    R, why, j, xp = lab.simulate(o, h, l, c, 0, 100.0, 2.0, 2.0, 3.0, 3, 0.0)
    assert why == "TARGET" and R == pytest.approx(1.5) and j == 1
    o, h, l, c = arr(100, 100, 100), arr(101, 101, 101), arr(99, 99, 99), arr(100, 100, 102)
    R, why, j, xp = lab.simulate(o, h, l, c, 0, 100.0, 2.0, 2.0, 3.0, 3, 0.0)
    assert why == "TIME" and R == pytest.approx(0.5) and j == 2


def test_simulate_gap_through_stop_and_target_fill_at_open():
    o, h, l, c = arr(100, 90, 90), arr(101, 91, 91), arr(99, 89, 89), arr(100, 90, 90)
    R, why, _, xp = lab.simulate(o, h, l, c, 0, 100.0, 2.0, 2.0, 3.0, 3, 0.0)
    assert why == "STOP_GAP" and xp == 90.0 and R == pytest.approx(-2.5)     # sämre än -1R
    o, h, l, c = arr(100, 110, 110), arr(101, 111, 111), arr(99, 109, 109), arr(100, 110, 110)
    R, why, _, xp = lab.simulate(o, h, l, c, 0, 100.0, 2.0, 2.0, 3.0, 3, 0.0)
    assert why == "T_GAP" and xp == 110.0 and R == pytest.approx(2.5)


def test_simulate_costs_and_incomplete():
    o, h, l, c = arr(100, 101, 102), arr(101, 107, 103), arr(99, 100, 101), arr(100, 105, 102)
    R0 = lab.simulate(o, h, l, c, 0, 100.0, 2.0, 2.0, 3.0, 3, 0.0)[0]
    R1 = lab.simulate(o, h, l, c, 0, 100.0, 2.0, 2.0, 3.0, 3, 0.10)[0]
    assert R1 == pytest.approx(R0 - 100 * 0.001 / 4)
    assert lab.simulate(o, h, l, c, 2, 100.0, 2.0, 2.0, 3.0, 5, 0.0) is None   # hålltiden går bortom datat


def test_signals_are_causal():
    d = add_indicators(synth(n=700, seed=4))
    full = lab.signals(d)
    cut = lab.signals(d.iloc[:500])
    for name in lab.STRATS:
        assert (full[name][:499] == cut[name][:499]).all(), name              # signal i beror inte på framtida barer


def test_trades_do_not_overlap_and_entry_is_next_open():
    d = add_indicators(synth(n=900, seed=6, drift=0.001))
    tr = lab.trades_for(d, "TREND_ONLY", lab.signals(d)["TREND_ONLY"], 0.0, cfg_paper=ZERO)
    assert tr
    for a, b in zip(tr, tr[1:]):
        assert b["i"] > a["jend"]
    # entry på nästa öppning: första affärens startbar är en bar EFTER första signalen
    sig = lab.signals(d)["TREND_ONLY"]
    first_sig = next(i for i in range(220, len(d)) if sig[i])
    assert tr[0]["i"] == first_sig + 1


def test_product_return_is_compounded_daily():
    o = arr(100, 0, 0); c = arr(110, 99, 0)
    # +10 % sedan -10 %: x5 dagligt => 1.5 * 0.5 = 0.75 => -25 %
    assert lab._prod_ret(o, c, np.array([0, 86400, 172800]), 0, 1, 99.0, 5, ZERO) == pytest.approx(-0.25)
    assert lab._prod_ret(o, c, np.array([0, 86400, 172800]), 0, 1, 99.0, 1, ZERO) == pytest.approx(-0.01)
    cost = {**ZERO, "lev_spread_pct": 0.3}
    assert lab._prod_ret(o, c, np.array([0, 86400, 172800]), 0, 1, 99.0, 5, cost) < -0.25


def test_run_bonferroni_and_verdict_logic(tdb):
    for a in ("a", "b"):
        db.x("INSERT INTO assets(id,name,grp,sort) VALUES(?,?,?,1)", (a, a, "T"))
    md = ResearchMD({"a": synth(n=1500, seed=21, drift=0.0003), "b": gap_df(n=1500, seed=22)})
    out = lab.run(md, ["a", "b"])
    assert out["ok"] and out["n_tests"] == len(lab.STRATS) and len(out["strategies"]) == len(lab.STRATS)
    for r in out["strategies"]:
        if r.get("p_raw") is not None:
            assert r["p_bonf"] == pytest.approx(min(1.0, r["p_raw"] * out["n_tests"]))
            if r["verdict"].startswith("FÖRDEL"):
                assert r["avg_R_oos"] > 0 and r["p_bonf"] <= 0.10 and r["n_oos"] >= 30      # aldrig godkänd utan förhandskriteriet
        assert "n_in" in r and r["exit"]["max_bars"] >= 1
    again = lab.run(md, ["a", "b"])
    assert [(r["name"], r.get("avg_R_oos")) for r in again["strategies"]] == [(r["name"], r.get("avg_R_oos")) for r in out["strategies"]]   # deterministiskt
    assert lab.latest()["ts"] == again["ts"]


def test_lab_run_does_not_break_research_latest_or_overview(tmp_path, monkeypatch):
    """Regression: lab-rader i research_runs fick research.latest() att returnera fel typ => /api/overview 500."""
    from analyst import config, research
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "r.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setenv("ANALYST_NO_WORKERS", "1")
    db.init()
    db.x("INSERT INTO assets(id,name,grp,sort) VALUES('a','a','T',1)")
    lab.run(ResearchMD({"a": synth(n=1500, seed=3)}), ["a"])
    assert research.latest() is None and lab.latest() is not None
    from fastapi.testclient import TestClient
    from analyst import server
    with TestClient(server.app, base_url="http://127.0.0.1:8765") as c:
        c.cookies.set("cc_token", server.token())
        r = c.get("/api/overview", headers={"X-Requested-With": "cc"})
        assert r.status_code == 200 and r.json()["evidence"] is None
        assert c.get("/api/lab", headers={"X-Requested-With": "cc"}).json()["latest"]["ok"]
