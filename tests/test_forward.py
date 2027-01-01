"""Tester: framåttestets uppspelning (exakta utgångar, öppna affärer, fönster, rapport, slutnotis)."""
import numpy as np
import pytest

from analyst import config, db, forward, monitor, strategies
from test_command_center import tdb  # noqa: F401
from test_improvements import _client
from test_strategies import series, PK


def mk(c, o=None, h=None, l=None):
    c = np.array(c, float)
    o = np.array(o if o is not None else c, float)
    h = np.array(h if h is not None else np.maximum(o, c), float)
    l = np.array(l if l is not None else np.minimum(o, c), float)
    n = len(c)
    r = np.r_[0.0, c[1:] / c[:-1] - 1]
    return {"o": o, "h": h, "l": l, "c": c, "ts": (1_600_000_000 + np.arange(n) * 86400).astype(np.int64), "atr": np.full(n, 2.0), "r": r}


CFG = {"spread_pct": 0, "slippage_pct": 0, "lev_spread_pct": 0, "financing_rate_pct": 0, "product_fee_pct": 0}


def test_simulate_exits_are_exact_and_gap_aware():
    # entry 100, ATR 2: stop 1,5 ATR = 97, mål 2 ATR = 104
    base = [100, 100, 100, 100, 100, 100, 100]
    a = mk(base, l=[100, 99, 100, 100, 100, 100, 100], h=[100, 101, 100, 100, 100, 100, 100])
    s = forward._simulate(a, 0, 1.5, 2.0, 5, CFG)
    assert s["state"] == "stängd" and s["reason"] == "tid" and s["bars"] == 5 and s["ret"][1] == pytest.approx(0, abs=1e-9)
    a = mk([100, 100, 100], l=[100, 96, 100], h=[100, 101, 100]); s = forward._simulate(a, 0, 1.5, 2.0, 5, CFG)
    assert s["reason"] == "stop" and s["exit_px"] == 97 and s["ret"][1] == pytest.approx(-0.03) and s["ret"][5] < s["ret"][1]       # hävstång förstärker förlusten
    a = mk([100, 100, 100], o=[100, 95, 100], l=[100, 94, 100]); s = forward._simulate(a, 0, 1.5, 2.0, 5, CFG)
    assert s["reason"] == "stop (gap)" and s["exit_px"] == 95                                                                    # fylls på öppningen, sämre än stop
    a = mk([100, 100, 100], h=[100, 105, 100]); s = forward._simulate(a, 0, 1.5, 2.0, 5, CFG)
    assert s["reason"] == "mål" and s["exit_px"] == 104 and s["ret"][1] == pytest.approx(0.04)
    a = mk([100, 100, 100], l=[100, 96, 100], h=[100, 105, 100]); s = forward._simulate(a, 0, 1.5, 2.0, 5, CFG)
    assert s["reason"] == "stop"                                                                                                 # stop före mål samma dag
    a = mk([100, 101, 102], l=[100, 100.5, 101], h=[100, 101, 102]); s = forward._simulate(a, 0, 1.5, 2.0, 5, CFG)
    assert s["state"] == "öppen" and s["bars"] == 2 and s["ret"][1] == pytest.approx(0.02)                                       # ännu inte klar: värderas på senaste stängning
    assert forward._simulate(mk([100]), 0, 1.5, 2.0, 5, CFG)["state"] == "ny"


def _seed(aid, a, name="Testindex", grp="Index"):
    db.x("INSERT INTO assets(id,name,grp,sort) VALUES(?,?,?,1)", (aid, name, grp))
    for i in range(len(a["c"])):
        db.x("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v) VALUES(?,'1d',?,?,?,?,?,1000)", (aid, int(a["ts"][i]), a["o"][i], a["h"][i], a["l"][i], a["c"][i]))


def test_trades_replay_only_signals_inside_window_and_dedupe(tdb, monkeypatch):
    a = series(500, 2, jump=True)
    _seed("ix", a)
    pk = {**PK, "alts": [{"strategy": "brytning20", "stop_atr": 1.5, "target_atr": 2.0, "hold": 10}], "cls": "index", "name": "Testindex"}
    strategies._CACHE["v"] = {"per_asset": {"ix": pk}, "economics": {}}
    last = int(a["ts"][-1])
    ts = forward.trades(last - 86400, selection="hindsight")                                     # fönster som bara innehåller sista stapeln
    assert len(ts) == 1 and ts[0]["state"] == "ny" and ts[0]["signal_ts"] == last and ts[0]["cls"] == "index"
    assert forward.trades(last + 86400, selection="hindsight") == []                              # inget före start räknas
    allts = forward.trades(0, selection="hindsight")
    assert all(b["signal_ts"] - a["signal_ts"] >= 5 * 86400 for a, b in zip(allts, allts[1:])) and len(allts) >= 1


def test_report_structure_notes_and_independence_warning(tdb, monkeypatch):
    a = series(500, 2, jump=True)
    _seed("ix", a)
    strategies._CACHE["v"] = {"per_asset": {"ix": {**PK, "strategy": "manadsskifte", "alts": [{"strategy": "manadsskifte", "stop_atr": 2.0, "target_atr": 3.0, "hold": 3}], "cls": "index", "name": "Testindex"}},
                              "economics": {"index|manadsskifte|5": {"n": 100, "mean": 0.01, "median": 0.0, "win": 0.5, "p10": -0.1, "big_win": 0.01, "big_loss": 0.02}}}
    st = int(a["ts"][-1]) - 25 * 86400
    monkeypatch.setattr(forward, "window", lambda: {"start_ts": st, "start": "x", "days": 21, "end_ts": st + 21 * 86400, "day": 21, "started": True, "finished": True})
    r = forward.report()
    assert r["trades"] and set(r["total"]) == {"1", "2", "3", "4", "5", "10", "15", "20"} and r["known_issues"] and r["vs_backtest"][0]["backtest_mean"] == 0.01
    assert any("oberoende" in n for n in r["notes"]) and any("för få" in n for n in r["notes"])
    assert r["vs_backtest"][0]["enough"] is False


def test_window_reads_config_and_notice_once(tdb, monkeypatch):
    w = forward.window()
    assert w["start"] == "2027-01-04" and w["days"] == 93 and w["end_ts"] - w["start_ts"] == 93 * 86400
    strategies._CACHE["v"] = {"per_asset": {}, "economics": {}}
    monkeypatch.setattr(forward, "window", lambda: {"start_ts": 0, "start": "2026-01-01", "days": 21, "end_ts": 1, "day": 21, "started": True, "finished": True})
    assert monitor.check_forward_done() == 1 and monitor.check_forward_done() == 0
    ev = db.one("SELECT * FROM events WHERE kind='forward_report'")
    assert ev["severity"] == "high" and "Framåttestet är slut" in ev["message"]
    monkeypatch.setattr(forward, "window", lambda: {"start_ts": 0, "start": "2027-01-01", "days": 21, "end_ts": 1, "day": 3, "started": True, "finished": False})
    assert monitor.check_forward_done() == 0


def test_forward_endpoint(tmp_path, monkeypatch):
    server, c = _client(tmp_path, monkeypatch)
    strategies._CACHE["v"] = None                                  # riktiga tabellen: låset jämförs mot den
    forward._LOCK.update(v=None, now=None)
    with c:
        c.cookies.set("cc_token", server.token())
        r = c.get("/api/forward", headers={"X-Requested-With": "cc"}).json()
        assert r["window"]["days"] == 93 and r["lock"]["ok"] and r["verdict"]["code"] and "known_issues" in r and "total" in r and isinstance(r["trades"], list)


def _fake_trades(monkeypatch, items):
    monkeypatch.setattr(forward, "trades", lambda since, **kw: items)
    forward._HCACHE.clear()


def _t(sig, ex, ret, state="stängd", reason="tid", cls="index"):
    return {"name": "X", "cls": cls, "strategy_name": "s", "signal_ts": sig, "exit_ts": ex, "state": state,
            "reason": reason, "bars": 3, "entry": 100, "exit_px": 100, "ret": {1: ret, 3: ret, 5: ret, 10: ret}}


def test_history_pnl_cap_and_drawdown(monkeypatch):
    import time
    now = int(time.time()); d = 86400
    items = [_t(now - 30 * d, now - 25 * d, 0.05), _t(now - 20 * d, now - 15 * d, -0.10),
             _t(now - 19 * d, now - 10 * d, 0.02),   # överlappar föregående med max_open=1 -> hoppas över
             _t(now - 9 * d, now - 5 * d, 0.01)]
    _fake_trades(monkeypatch, items)
    h = forward.history(365, 5, 1000, 1)
    k = h["kpi"]
    assert k["trades"] == 3 and k["skipped"] == 1
    assert k["pnl"] == pytest.approx(1000 * (0.05 - 0.10 + 0.01) - 3 * h["fee_per_trade"]) and h["fee_per_trade"] > 0       # courtage ingår
    assert k["max_drawdown"] <= -99 and h["in_sample"] is True
    assert abs(h["curve"][-1]["cum"] - k["pnl"]) < 1e-6
    assert sum(m["n"] for m in h["months"]) == 3
    forward._HCACHE.clear()
    assert forward.history(365, 5, 1000, 5)["kpi"]["trades"] == 4


def test_time_to_target_uses_only_target_hits(monkeypatch):
    from analyst import forward
    mk = lambda reason, bars: {"state": "stängd", "cls": "aktier", "strategy_name": "S", "reason": reason, "bars": bars}
    fake = [mk("mål", b) for b in (4, 6, 8, 10, 12)] + [mk("stop", 2)] * 5 + [mk("tid", 20)] * 10
    monkeypatch.setattr(forward, "_trades_cached", lambda days, profile=None, selection="expanding", **k: fake)
    t = forward.time_to_target("aktier", "S")
    assert t["median"] == 8 and t["n"] == 5 and t["of"] == 20 and abs(t["hit_share"] - 0.25) < 1e-9
    assert forward.time_to_target("index", "S") is None


def test_jamn_profile_only_changes_bb_studs_levels(monkeypatch):
    pk = {"strategy": "bb_studs", "stop_atr": 2.0, "target_atr": 3.0, "hold": 10,
          "alts": [{"strategy": "bb_studs", "stop_atr": 2.0, "target_atr": 3.0, "hold": 10}, {"strategy": "manadsskifte", "stop_atr": 2.0, "target_atr": 3.0, "hold": 3}]}
    std = strategies._alts(pk, "standard")
    jamn = strategies._alts(pk, "jamn")
    assert std[0]["target_atr"] == 3.0
    assert (jamn[0]["stop_atr"], jamn[0]["target_atr"], jamn[0]["hold"]) == (3.0, 1.5, 20)
    assert jamn[1] == std[1]                                   # andra strategier påverkas inte


def test_replay_sizes_by_risk_and_limits_slots(tdb, monkeypatch):
    base = 1_700_000_000
    def mk(i, ret3):
        return {"name": f"A{i}", "asset_id": f"a{i}", "cls": "aktier", "strategy": "bb_studs", "strategy_name": "Studs från nedre bandet", "signal_ts": base + i * 3600, "state": "stängd", "reason": "mål" if ret3 > 0 else "stop",
                "bars": 3, "entry": 100.0, "exit_ts": base + 10 * 86400, "exit_px": 101.0, "hold": 20, "stop_atr": 3.0, "atr_pct": 2.0, "ret": {L: ret3 for L in forward.LEVS}}
    fake = [mk(0, 0.10), mk(1, -0.20), mk(2, 0.10), mk(3, 0.10), mk(4, 0.10)]
    monkeypatch.setattr(forward, "_trades_cached", lambda days, profile=None, selection="expanding", **k: fake)
    r = forward.replay(base - 1)
    assert r["kpi"]["taken"] == 3 and r["skipped"]["platser"] == 2          # max 3 samtidiga positioner
    import math
    from analyst import risk
    stake = risk.stake_for(r["risk_kr"], 3 * 3.0 * 2.0 + 0.3 + 2 * 0.03, 3)         # som köpkortet: förlust vid stop inkl. spread/slip och courtage, avrundat nedåt
    assert abs(r["trades"][-1]["stake"] - stake) < 1e-6 and abs(r["kpi"]["pnl"] + r["fees_total"] - (stake * 0.10 * 2 - stake * 0.20)) < 1e-6 and r["fees_total"] > 0


def test_stabil_profile_levels():
    pk = {"strategy": "bb_studs", "stop_atr": 2.0, "target_atr": 3.0, "hold": 10}
    a = strategies._alts(pk, "stabil")[0]
    assert (a["stop_atr"], a["target_atr"], a["hold"]) == (3.0, 3.0, 5)
