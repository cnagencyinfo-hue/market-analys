"""Tester för förbättringarna: gap/föregående dagar, hävstångsplanering, gränser, kalender, notiser, journal, bevis. SYNTETISK data."""
import re
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from analyst import config, context, db, events_cal, journal, notify, positions, proposals, research, risk
from analyst.analysis import _simulate, prepare
from test_analyst import synth
from test_command_center import FakeMD, fake_analysis, tdb  # noqa: F401  (fixture)


def gap_df(n=400, weekend_gap=-0.02, other_gap=0.0, seed=1):
    """Syntetiska dagsbarer med KÄNDA gap: måndagar gappar `weekend_gap`, övriga dagar `other_gap`."""
    idx = pd.bdate_range(end=pd.Timestamp("2026-11-27", tz="UTC"), periods=n)
    rng = np.random.default_rng(seed)
    close = [100.0]
    op, hi, lo, cl = [], [], [], []
    for k, t in enumerate(idx):
        prev = close[-1]
        g = weekend_gap if t.weekday() == 0 else other_gap
        o = prev * (1 + g)
        c = o * (1 + rng.normal(0, 0.004))
        op.append(o); cl.append(c); hi.append(max(o, c) * 1.002); lo.append(min(o, c) * 0.998); close.append(c)
    return pd.DataFrame({"open": op, "high": hi, "low": lo, "close": cl, "volume": 1e6}, index=idx)


# ------------------------------------------------------------- gap & föregående dag
def test_gap_stats_recover_known_weekend_gap():
    d = prepare(gap_df())
    cx = context.build(d, len(d) - 1)
    ng = cx["next_gap"]
    assert d.index[-1].weekday() == 4 and cx["next_is_weekend"]                   # sista dagen är fredag
    assert ng["weekend_mean_pct"] == pytest.approx(-2.0, abs=0.01)
    assert ng["weekend_p5_pct"] == pytest.approx(-2.0, abs=0.01)
    assert abs(ng["all_p95_pct"]) < 2.1
    sg = context.stop_gap_prob(cx, 0.015)                                        # stop 1,5 %: varje helggap (2 %) hoppar förbi
    assert sg["weekend"] == pytest.approx(1.0) and sg["all"] < 0.3


def test_gap_context_is_causal():
    df = gap_df()
    a = context.build(prepare(df), 300)
    b = context.build(prepare(df.iloc[:301]), 300)
    assert a["next_gap"] == b["next_gap"] and a["today_clv"] == b["today_clv"]


def test_close_location_value():
    d = prepare(gap_df())
    d.iloc[-1, d.columns.get_loc("high")] = 110.0
    d.iloc[-1, d.columns.get_loc("low")] = 100.0
    d.iloc[-1, d.columns.get_loc("close")] = 109.5
    assert context.build(d, len(d) - 1)["close_type"] == "stark"
    d.iloc[-1, d.columns.get_loc("close")] = 100.5
    assert context.build(d, len(d) - 1)["close_type"] == "svag"


def test_simulation_fills_gapped_stop_at_open_not_at_stop():
    idx = pd.bdate_range("2026-01-05", periods=5, tz="UTC")
    d = pd.DataFrame({"open": [100, 100, 92, 92, 92], "high": [101, 101, 93, 93, 93], "low": [99, 99, 91, 91, 91],
                      "close": [100, 100, 92, 92, 92], "volume": 1}, index=idx).astype(float)
    plan = {"entries": [{"price": 100.0}], "stop": 96.0, "t1": 110.0, "cost_pct": 0.0}
    o = _simulate(d, 1, plan, horizon=3)
    assert o["out"] == "STOP" and o.get("gap") and o["exit"] == 92.0
    assert o["R"] == pytest.approx(-2.0)                                          # -8 / risk 4: sämre än -1R
    plan2 = {"entries": [{"price": 100.0}], "stop": 96.0, "t1": 105.0, "cost_pct": 0.0}
    d2 = d.copy(); d2.iloc[2, d2.columns.get_loc("open")] = 108.0
    o2 = _simulate(d2, 1, plan2, horizon=3)
    assert o2["out"] == "T1" and o2["exit"] == 108.0 and o2["R"] == pytest.approx(2.0)


def test_forecast_first_step_is_weekday_conditional():
    from analyst import forecast
    from analyst.analysis import evaluate
    d = prepare(gap_df(n=700))
    a = evaluate(d, len(d) - 1)
    f = forecast.build(d, a, "x")
    assert f["first_step_weekday_conditional"] and f["first_step_weekday"] == 0        # måndag efter fredagsstängning
    # måndagar i datat gappar -2 %: medianen för första steget ska ligga under nuvarande kurs
    assert f["cone"]["p50"][0] < f["base_price"]


def test_friday_hint_on_open_leveraged_position(tdb, monkeypatch):
    md = FakeMD(price=100.0)
    v = positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 10, "price": 25, "instrument_name": "BULL X", "instrument_type": "daily_leveraged",
                                     "leverage": 10, "ts": int(time.time()) - 60})
    d = prepare(gap_df())
    from analyst.analysis import evaluate
    a = evaluate(d, len(d) - 1)
    from analyst.engine import plan_hash
    db.x("INSERT OR REPLACE INTO analysis_latest(asset_id,bar_ts,computed_at,json) VALUES('gold',1,?,?)",
         (db.now(), db.dumps({"ok": True, "status": a["status"], "atr": a["atr"], "close": a["close"], "rsi": a["rsi"], "sma50": a["sma50"], "uptrend": True,
                              "downtrend": False, "against": [], "ctx": a["ctx"]})))

    class Fri(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(positions, "datetime", Fri)
    out = positions.position_view(md, v["id"])
    assert any("Fredag" in h["text"] and "helg" in h["text"] for h in out["hints"])


# ---------------------------------------------------------- hävstång & storlek
PLAN = {"entries": [{"price": 100.0, "share": 1}], "stop": 97.0, "t1": 106.0, "t2": 109.0, "horizon_bars": 10, "rr_net": 2.0}


def test_product_table_math_and_recommendation(tdb):
    risk.save_profile({"max_leverage": 20, "max_loss_pct_of_stake": 25})
    t = risk.product_table("x", PLAN, atr=2.0, horizon_days=5, rets=None)
    r5 = next(r for r in t["rows"] if r["lev"] == 5)
    assert r5["loss_at_stop_pct"] == pytest.approx(5 * 3.0 + t["round_trip_cost_pct"] * 1, abs=0.5)    # x5 × 3 % stop ≈ 15 %
    assert next(r for r in t["rows"] if r["lev"] == 15)["wipeout_move_pct"] == pytest.approx(100 / 15)
    assert next(r for r in t["rows"] if r["lev"] == 15)["loss_at_stop_pct"] > 25 and not next(r for r in t["rows"] if r["lev"] == 15)["ok"]
    assert 1 < t["recommended"] <= 7                                         # stop 3 % ⇒ x7+ bryter 25 %-regeln


def test_recommendation_falls_back_to_unleveraged_when_stop_is_wide(tdb):
    wide = {**PLAN, "stop": 85.0}
    t = risk.product_table("x", wide, atr=4.0, horizon_days=5, rets=None)
    assert t["recommended"] == 1 and "underliggande" in t["note"]


def test_long_horizon_caps_leverage(tdb):
    risk.save_profile({"max_leverage": 20})
    t = risk.product_table("x", {**PLAN, "stop": 99.5}, atr=0.3, horizon_days=40, rets=None)
    assert t["recommended"] <= 3
    t2 = risk.product_table("x", {**PLAN, "stop": 99.5}, atr=0.3, horizon_days=15, rets=None)
    assert t2["recommended"] <= 5


def test_bootstrap_shows_volatility_drag(tdb):
    rng = np.random.default_rng(3)
    rets = rng.normal(0, 0.03, 800)
    t = risk.product_table("x", PLAN, atr=2.0, horizon_days=30, rets=rets)
    r1, r15 = (next(r for r in t["rows"] if r["lev"] == L) for L in (1, 15))
    assert r15["med_return_pct"] < 15 * r1["med_return_pct"] and r15["p_loss50"] > r1["p_loss50"]


def test_sizing_from_max_loss_and_caps(tdb):
    s = risk.size_from_max_loss(1000, 20.0, capital_free=100000, lev=5)
    assert s["stake"] == pytest.approx(5000) and s["max_loss_at_stop"] == pytest.approx(1000)
    s2 = risk.size_from_max_loss(1000, 20.0, capital_free=3000, lev=5)
    assert s2["stake"] == 3000 and s2["notes"]
    risk.save_profile({"max_leveraged_exposure": 10000})
    s3 = risk.size_from_max_loss(1000, 20.0, capital_free=100000, lev=5)
    assert s3["stake"] == pytest.approx(2000)
    with pytest.raises(ValueError):
        risk.size_from_max_loss(1000, 0, 1000)


# ------------------------------------------------------------- gränser / spärrar
def _closed_loss(md, loss=500, asset="gold", t_ago=100):
    v = positions.register_real(md, {"side": "buy", "asset_id": asset, "qty": 10, "price": 100, "instrument_name": f"L{loss}{t_ago}{asset}", "ts": int(time.time()) - t_ago - 50})
    positions.register_real(md, {"side": "sell", "asset_id": asset, "qty": 10, "price": 100 - loss / 10, "instrument_name": f"L{loss}{t_ago}{asset}", "ts": int(time.time()) - t_ago})


def test_daily_loss_limit_halts_and_blocks_new_trades(tdb, monkeypatch):
    md = FakeMD()
    risk.save_profile({"daily_loss_limit": 800, "cooldown_losses": 99})
    monkeypatch.setattr(events_cal, "blackout", lambda *a, **k: None)
    _closed_loss(md, 500)
    assert not risk.limits_status("real")["halted"]
    _closed_loss(md, 500, t_ago=60)
    st = risk.limits_status("real")
    assert st["halted"] and "Daglig förlustgräns" in st["halts"][0]
    g = risk.gate("real", "gold")
    assert not g["allowed"]


def test_paper_loss_limit_blocks_next_paper_trade(tdb, monkeypatch):
    md = FakeMD(price=100.0)
    monkeypatch.setattr(events_cal, "blackout", lambda *a, **k: None)
    risk.save_profile({"daily_loss_limit": 5, "cooldown_losses": 99, "weekly_loss_limit": 0})
    v = positions.open_paper(md, "gold", 20000, order_type="market")
    out = positions.close_paper(md, v["id"])
    assert out["realized"] < -5                                              # kostnaderna (spread/slippage/courtage) överstiger gränsen
    assert risk.limits_status("paper")["halted"]
    with pytest.raises(ValueError, match="Regelbrott.*Daglig förlustgräns"):
        positions.open_paper(md, "gold", 1000, order_type="market")


def test_cooldown_after_consecutive_losses_no_revenge(tdb, monkeypatch):
    md = FakeMD()
    risk.save_profile({"daily_loss_limit": 0, "weekly_loss_limit": 0, "cooldown_losses": 2, "cooldown_hours": 24})
    monkeypatch.setattr(events_cal, "blackout", lambda *a, **k: None)
    _closed_loss(md, 100, t_ago=200)
    _closed_loss(md, 100, t_ago=100)
    st = risk.limits_status("real")
    assert st["loss_streak"] == 2 and st["halted"] and "Paus" in st["halts"][0]
    assert "återvinning" in st["halts"][0]
    # efter pausen (25 h senare) är spärren borta
    assert not risk.limits_status("real", now=time.time() + 25 * 3600)["halted"]


def test_paper_gate_blocks_and_override_is_logged(tdb, monkeypatch):
    md = FakeMD(price=100.0)
    monkeypatch.setattr(events_cal, "blackout", lambda *a, **k: None)
    risk.save_profile({"max_positions": 1})
    positions.open_paper(md, "gold", 1000, order_type="market")
    with pytest.raises(ValueError, match="Regelbrott.*positioner"):
        positions.open_paper(md, "nq", 1000, order_type="market")
    v = positions.open_paper(md, "nq", 1000, order_type="market", override=True)
    assert v["state"] == "open" and db.one("SELECT 1 FROM events WHERE kind='rule_override'")


def test_leverage_and_loss_rules_block_before_trade(tdb, monkeypatch):
    md = FakeMD(price=100.0)
    monkeypatch.setattr(events_cal, "blackout", lambda *a, **k: None)
    p = proposals.sync("gold", fake_analysis())
    with pytest.raises(ValueError, match="Hävstång x15"):
        positions.open_paper(md, "gold", 1000, instrument={"type": "daily_leveraged", "leverage": 15}, proposal_id=p["id"], order_type="market")
    risk.save_profile({"max_leverage": 20, "max_loss_pct_of_stake": 25})
    with pytest.raises(ValueError, match="Förlust vid stop"):          # x15 × 5 % stop = 75 % > 25 %
        positions.open_paper(md, "gold", 1000, instrument={"type": "daily_leveraged", "leverage": 15}, proposal_id=p["id"], order_type="market")


def _bars(aid, closes):
    for k, c in enumerate(closes):
        db.x("INSERT OR REPLACE INTO bars(asset_id,tf,ts,o,h,l,c,v) VALUES(?,'1d',?,?,?,?,?,0)", (aid, 1_700_000_000 + k * 86400, c, c, c, c))


def test_correlated_second_position_is_blocked(tdb, monkeypatch):
    md = FakeMD()
    monkeypatch.setattr(events_cal, "blackout", lambda *a, **k: None)
    rng = np.random.default_rng(5)
    base = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 200)))
    _bars("gold", base)
    _bars("nq", base * (1 + rng.normal(0, 0.0005, 200)))                   # nästan identisk rörelse
    assert risk.correlation("gold", "nq") > 0.9
    positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 1, "price": 10, "instrument_name": "G", "ts": int(time.time()) - 10})
    g = risk.gate("real", "nq")
    assert not g["allowed"] and any("Korrelerad" in b for b in g["blocks"])
    _bars("nq", 100 * np.exp(np.cumsum(np.random.default_rng(9).normal(0, 0.01, 200))))   # okorrelerad
    assert risk.gate("real", "nq")["allowed"]


# ------------------------------------------------------------------- kalender
FED_SNIPPET = """<h4>2026 FOMC Meetings</h4> January 27-28 Statement: PDF Minutes: (Released February 18, 2026)
 March 17-18* Press Conference <h4>2027 FOMC Meetings</h4> January 26-27 March 16-17
 Note: A two-day meeting is scheduled for January 25-26, 2028. <h4>2025 FOMC Meetings</h4> December 9-10"""


def test_fomc_parser_ignores_release_dates_and_future_notes():
    out = events_cal.parse_fomc(FED_SNIPPET)
    assert (2026, 1, 28) in out and (2026, 3, 18) in out and (2027, 1, 27) in out and (2027, 3, 17) in out
    assert (2026, 2, 18) not in out and not any(y == 2027 and d == 25 for y, _, d in out) and (2025, 12, 10) in out
    assert not any(y == 2028 for y, _, _ in out)


def test_blackout_window_and_event_downgrade(tdb):
    now = time.time()
    events_cal._add(int(now + 5 * 3600), "FOMC räntebesked", "FOMC", "high", "federalreserve.gov", 1)
    prof = risk.profile()
    assert events_cal.blackout(prof, now)["name"] == "FOMC räntebesked"
    assert events_cal.blackout(prof, now - 3 * 86400) is None
    assert events_cal.blackout({**prof, "event_blackout_before_h": 2}, now) is None
    from analyst import engine
    a = {**fake_analysis(status="MÖJLIG ENTRY"), "asset_id": "gold", "against": ["x"], "ctx": None}
    e = engine.enrich(a)
    assert e["status"] == "BEVAKA" and e["new_blocked"] and "FOMC" in e["against"][0]
    assert proposals.sync("gold", e) is None                                  # inga nya förslag nära händelse
    assert db.one("SELECT 1 FROM events WHERE kind='proposal_blocked'")


def test_unverified_events_are_marked(tdb):
    events_cal.seed_estimates(2)
    rows = db.q("SELECT verified,source FROM calendar")
    assert rows and all(r["verified"] == 0 and "ej verifierad" in r["source"] for r in rows)


# --------------------------------------------------------------------- notiser
def test_notifications_dedupe_quiet_hours_and_no_channel(tdb, monkeypatch):
    sent = []
    tr = lambda url, data, headers: sent.append((url, data))
    monkeypatch.delenv("NTFY_TOPIC", raising=False)
    assert "ingen kanal" in notify.dispatch(tr)["skipped"]
    monkeypatch.setenv("NTFY_TOPIC", "hemlig-topic-123")
    db.event("position_hint", "Guld: stop nådd", "critical", dedupe="a")
    db.event("position_hint", "Silver: nära mål", "high", dedupe="b")
    db.event("info_only", "bara info", "info", dedupe="c")
    noon = datetime(2026, 12, 1, 12, 0).timestamp()
    ev_ts = int(noon)
    db.x("UPDATE events SET ts=?", (ev_ts,))
    r = notify.dispatch(tr, now=noon)
    assert r["sent"] == 2 and len(sent) == 2 and sent[0][0].endswith("/hemlig-topic-123")
    assert notify.dispatch(tr, now=noon)["sent"] == 0                         # redan skickade
    # tysta timmar: bara kritiska
    db.event("x", "ny hög", "high", dedupe="d"); db.event("y", "ny kritisk", "critical", dedupe="e")
    night = datetime(2026, 12, 1, 23, 30).timestamp()
    db.x("UPDATE events SET ts=? WHERE notified=0", (int(night),))
    n0 = len(sent)
    assert notify.dispatch(tr, now=night)["sent"] == 1 and len(sent) == n0 + 1
    assert b"ny kritisk" in sent[-1][1]


def test_night_buy_signal_is_delivered_in_the_morning(tdb, monkeypatch):
    sent = []
    monkeypatch.setenv("NTFY_TOPIC", "t")
    db.event("buy_signal", "KÖP Test", "high", dedupe="n1")
    night = datetime(2026, 12, 1, 22, 30).timestamp()
    db.x("UPDATE events SET ts=?", (int(night),))
    assert notify.dispatch(lambda u, d, h: sent.append(d), now=night)["sent"] == 0          # tyst natt
    morning = datetime(2026, 12, 2, 7, 5).timestamp()                                        # 8,5 h senare: ska inte ha gått förlorad
    assert notify.dispatch(lambda u, d, h: sent.append(d), now=morning)["sent"] == 1


def test_notification_rate_limit(tdb, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "t")
    now = datetime(2026, 12, 1, 12, 0).timestamp()
    for k in range(20):
        db.event("k", f"h{k}", "high", dedupe=f"r{k}")
    db.x("UPDATE events SET ts=?", (int(now),))
    assert notify.dispatch(lambda *a: None, now=now)["sent"] == notify.MAX_PER_HOUR


def test_data_watchdog(tdb):
    now = time.time()
    notify.watchdog({"yahoo": {"ok_at": now - 3000, "err_at": now - 60}}, now)
    assert db.one("SELECT 1 FROM events WHERE kind='data_error'")


# --------------------------------------------------------------------- journal
def test_journal_validation_flags_and_summary(tdb):
    with pytest.raises(ValueError):
        journal.add({"kind": "entry"})
    with pytest.raises(ValueError):
        journal.add({"kind": "fel", "reason": "x"})
    md = FakeMD()
    _closed_loss(md, 300)
    pid = db.one("SELECT id FROM positions")["id"]
    e = journal.add({"kind": "entry", "reason": "såg grön stapel", "emotion": "FOMO", "plan_followed": False, "position_id": pid, "asset_id": "gold"})
    assert e["plan_followed"] == 0 and db.one("SELECT 1 FROM events WHERE kind='journal_flag'")
    s = journal.summary()
    assert s["by_plan_followed"]["följde inte planen"]["avg_pnl"] < 0 and s["by_emotion"]["FOMO"]["n"] == 1


# ----------------------------------------------------------------------- bevis
class ResearchMD:
    def __init__(self, frames):
        self.f = frames

    def get_bars(self, aid, tf="1d", **k):
        d = self.f[aid]
        rows = [{"ts": int(t.timestamp()), "o": r.open, "h": r.high, "l": r.low, "c": r.close, "v": r.volume} for t, r in d.iterrows()]
        return {"bars": rows, "partial_last": False}


def test_research_runs_walk_forward_and_is_honest_on_noise(tdb):
    for a in ("a", "b"):
        db.x("INSERT INTO assets(id,name,grp,sort) VALUES(?,?,?,1)", (a, a, "T"))
    md = ResearchMD({"a": synth(n=1100, seed=11, drift=0.0), "b": synth(n=1100, seed=12, drift=0.0)})
    out = research.run(md, ["a", "b"])
    assert out["ok"] and out["folds"] and set(out["assets"]) == {"a", "b"}
    assert out["verdict"] in ("OTILLRÄCKLIGT", "EJ_BEVISAD", "PRELIMINÄRT_OK")
    if out["n_oos"] >= 30 and out["verdict"] == "PRELIMINÄRT_OK":
        assert out["avg_R"] > 0 and out["p_value"] <= 0.10                    # godkänns bara enligt förhandskriteriet
    assert research.latest()["ts"] == out["ts"]
    for f in out["folds"]:
        assert f["from"] < f["to"]
    # träning kommer alltid före test: ingen framåtblick
    assert all(f["from"] >= out["history_from"] for f in out["folds"])


def test_research_skips_short_history_and_readiness_is_strict(tdb):
    db.x("INSERT INTO assets(id,name,grp,sort) VALUES('s','s','T',1)")
    out = research.run(ResearchMD({"s": synth(n=300, seed=1)}), ["s"])
    assert out["ok"] is False and "s" in out["skipped"]
    rd = research.readiness(FakeMD())
    assert rd["ready"] is False and all(not c["ok"] for c in rd["checks"])


def test_server_endpoints_for_new_features(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "s.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setenv("ANALYST_NO_WORKERS", "1")
    from fastapi.testclient import TestClient
    from analyst import server
    with TestClient(server.app, base_url="http://127.0.0.1:8765") as c:
        c.cookies.set("cc_token", server.token())
        H = {"X-Requested-With": "cc"}
        r = c.get("/api/risk", headers=H).json()
        assert r["profile"]["max_leverage"] == 5 and "halts" in r["real"]
        assert c.post("/api/risk", json={"max_leverage": 10}, headers=H).json()["max_leverage"] == 10
        assert c.post("/api/risk", json={"bogus": 1}, headers=H).status_code == 400
        assert c.post("/api/risk", json={"max_leverage": -1}, headers=H).status_code == 400
        assert c.post("/api/calendar", json={"ts": int(time.time()) + 3600, "name": "Egen"}, headers=H).status_code == 200
        cal = c.get("/api/calendar", headers=H).json()
        assert cal and cal[0]["verified"] == 1
        assert c.post("/api/journal", json={"kind": "note", "text": "hej"}, headers=H).status_code == 200
        assert c.post("/api/journal", json={"kind": "note"}, headers=H).status_code == 400
        assert c.get("/api/research", headers=H).json()["readiness"]["ready"] is False
        assert c.post("/api/notify/test", headers=H).status_code == 400            # ingen kanal
        assert c.get("/api/overview", headers=H).json()["evidence"] is None


class FeedMD:
    """Levererar förberäknade barer som get_bars (som ett riktigt MarketData-svar)."""
    def __init__(self, df):
        self.df = df

    def get_bars(self, aid, tf="1d", **k):
        rows = [{"ts": int(t.timestamp()), "o": r.open, "h": r.high, "l": r.low, "c": r.close, "v": r.volume} for t, r in self.df.iterrows()]
        return {"bars": rows, "partial_last": False, "freshness": {"state": "FIL", "source": "csv:test", "label": "test"}}


def test_full_pipeline_stores_gap_context_and_feeds_chat_and_enrich(tdb, monkeypatch):
    from analyst import chat, engine
    monkeypatch.setattr(events_cal, "blackout", lambda *a, **k: None)
    a = engine.analyze_asset(FeedMD(gap_df(n=700)), "gold", force=True)
    assert a["ok"] and a["ctx"]["next_is_weekend"] and a["ctx"]["next_gap"]["weekend_mean_pct"] == pytest.approx(-2.0, abs=0.05)
    assert a["plan"]["gap"]["weekend_p5_pct"] == pytest.approx(-2.0, abs=0.05)
    assert any(d["id"] == "prev_h" for d in a["drawings"]) and all(d["asset_id"] == "gold" for d in a["drawings"])
    stored = engine.analyze_asset(FeedMD(gap_df(n=700)), "gold")                  # från cache: samma form
    assert stored["ctx"] == a["ctx"]
    ctx = chat.context(FakeMD(), "gold")
    text, _ = chat.rule_based("Hur ser gap och helgen ut?", ctx, "gold")
    assert "helg" in text.lower() and "-2.0" in text.replace("−", "-")
    # helggap flödar in i hävstångstabellen via enrich (när planen är aktiv)
    forced = {**a, "status": "BEVAKA"}
    e = engine.enrich(forced)
    row15 = next(r for r in e["leverage_plan"]["rows"] if r["lev"] == 15)
    assert row15["weekend_gap_loss_pct"] == pytest.approx(30.0, abs=1.0)           # 15 × 2 %


# ------------------------------------------------------------------ prestanda
def _client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "perf.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setenv("ANALYST_NO_WORKERS", "1")
    from fastapi.testclient import TestClient
    from analyst import server
    c = TestClient(server.app, base_url="http://127.0.0.1:8765")
    return server, c


def test_analysis_endpoint_never_computes_in_request_path(tmp_path, monkeypatch):
    from analyst import engine, server as _s
    server, c = _client(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(server, "spawn_analysis", lambda aid, force=False: calls.append((aid, force)))
    monkeypatch.setattr(engine, "analyze_asset", lambda *a, **k: (_ for _ in ()).throw(AssertionError("analys får inte räknas i request-vägen")))
    with c:
        c.cookies.set("cc_token", server.token())
        H = {"X-Requested-With": "cc"}
        db.x("INSERT INTO assets(id,name,grp,sort) VALUES('gold','Gold','R',1)")
        r = c.get("/api/asset/gold/analysis", headers=H).json()
        assert r["ok"] is False and r["pending"] is True and calls == [("gold", False)]      # svarar direkt, räknar i bakgrunden
        a = {**fake_analysis(status="AVVAKTA"), "asset_id": "gold", "v": engine.SCHEMA_V, "computed_at": 1, "drawings": [], "forecast": {"available": False}}
        db.x("INSERT OR REPLACE INTO analysis_latest(asset_id,bar_ts,computed_at,json) VALUES('gold',1,1,?)", (db.dumps(a),))
        t0 = time.time()
        r2 = c.get("/api/asset/gold/analysis", headers=H).json()
        assert r2["ok"] and r2["from_store"] and time.time() - t0 < 1.0 and len(calls) == 1      # sparad analys serveras direkt, ingen ny beräkning
        c.get("/api/asset/gold/analysis?refresh=true", headers=H)
        assert calls[-1] == ("gold", True)                                                       # refresh sker i bakgrunden
    # gammalt schemaformat räknas som "saknas" (och räknas om i bakgrunden), inte som kraschande data
    db.x("UPDATE analysis_latest SET json=?", (db.dumps({**a, "v": 1}),))
    assert engine.stored(server.md, "gold") is None


def test_bars_are_gzipped_and_limit_param_works(tmp_path, monkeypatch):
    server, c = _client(tmp_path, monkeypatch)
    with c:
        c.cookies.set("cc_token", server.token())
        H = {"X-Requested-With": "cc", "Accept-Encoding": "gzip"}
        db.x("INSERT INTO assets(id,name,grp,sort) VALUES('gold','Gold','R',1)")
        with db.tx() as cx:
            cx.executemany("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v) VALUES('gold','1d',?,1,2,0.5,1.5,100)", [(1_700_000_000 + k * 86400,) for k in range(2000)])
        full = c.get("/api/asset/gold/bars?tf=1d", headers=H)
        assert full.headers.get("content-encoding") == "gzip" and len(full.json()["bars"]) == 1500      # standardgräns för dagsvy
        assert len(c.get("/api/asset/gold/bars?tf=1d&limit=3", headers=H).json()["bars"]) == 3
        assert len(c.get("/api/asset/gold/bars?tf=1d&limit=99999", headers=H).json()["bars"]) == 2000   # tak 5000


# --------------------------------------------------------------- nybörjarhjälp
def _ctx(status="BEVAKA", evidence=None, selected=True):
    from analyst import drawings
    from analyst.analysis import evaluate
    d = prepare(synth(n=600, seed=32, drift=0.0006))
    a = evaluate(d, len(d) - 1)
    a["status"] = status
    dr = drawings.build(d, a, "gold")
    ctx = {"assets_overview": [{"id": "gold", "name": "Guld", "status": status, "score": 60.0, "close": 100.0, "rsi": 50.0, "uptrend": True, "downtrend": False,
                                "pct_from_sma200": 3.0, "rr_net": 2.0, "entry": 1, "stop": 1, "t1": 1, "t2": 1, "basis": "x"}],
           "evidence": evidence, "risk": {"real_halts": [], "paper_halts": []}, "calendar": []}
    if selected:
        ctx["selected"] = {"asset_id": "gold", "analysis": {**{k: a[k] for k in ("status", "score", "close", "atr", "rsi", "sma50", "sma200", "uptrend", "downtrend", "reasons", "against", "plan", "supports", "resistances")},
                           "backtest": {"n": 0}, "ctx": a["ctx"]}, "drawings": [{k: x.get(k) for k in ("id", "kind", "label", "price", "p1", "p2")} for x in dr],
                           "forecast": {"probabilities": None, "confirm": [], "invalidate": []}}
    return ctx, {x["id"] for x in dr}


def test_glossary_covers_terms_and_answers_in_plain_swedish():
    from analyst import chat
    assert set(chat.ALIASES) == set(chat.GLOSSARY)                       # varje term har alias och definition
    ctx, _ = _ctx()
    for q, must in [("Vad betyder stop-loss?", "nödbroms"), ("Vad är hävstång?", "Hävstång"), ("förklara gap", "öppnar"), ("Vad är RSI?", "0 och 100"),
                    ("vad innebär risk/reward", "1 kr"), ("Vad är paper trading?", "låtsas"), ("Förklara drawdown", "kapitalkurva")]:
        text, _ = chat.rule_based(q, ctx, "gold")
        assert must.lower() in text.lower(), (q, text)
    for t in chat.GLOSSARY.values():
        assert len(t[1]) > 20 and not any(w in t[1] for w in ("alpha", "heteroskedast"))   # korta, begripliga förklaringar


def test_explain_what_i_see_and_what_should_i_do():
    from analyst import chat
    ctx, valid = _ctx("BEVAKA", evidence={"verdict": "EJ_BEVISAD", "text": "x"})
    t, _ = chat.rule_based("Förklara det jag ser", ctx, "gold")
    assert "Så läser du charten" in t and "STOP-LOSS" in t and "Intressant" in t
    t, refs = chat.rule_based("Vad ska jag göra nu?", ctx, "gold")
    assert "Intressant" in t and "inte bevisade" in t.lower().replace("ännu ", "") or "EJ bevisade" in t
    assert "Inte finansiell rådgivning" in t and "[[entry_zone]]" not in t and "Om du handlar" not in t   # BEVAKA visar ingen köpplan
    ctxe, valide = _ctx("MÖJLIG ENTRY", evidence={"verdict": "EJ_BEVISAD", "text": "x"})
    te, _ = chat.rule_based("Vad ska jag göra nu?", ctxe, "gold")
    assert set(chat.REF.findall(te)) <= valide and "Om du handlar" in te
    assert not re.search(r"\d\.\d", te.split("Om du handlar")[1])           # svensk decimalkomma i hela svaret
    ctx2, _ = _ctx("AVVAKTA", evidence={"verdict": "PRELIMINÄRT_OK", "text": "x"})
    t2, refs2 = chat.rule_based("ska jag köpa?", ctx2, "gold")
    assert "Gör inget" in t2 and refs2 == [] and "EJ bevisade" not in t2
    t3, _ = chat.rule_based("vad ska jag göra", _ctx(selected=False)[0], None)
    assert "Välj först" in t3


def test_default_answer_suggests_what_to_ask_and_glossary_endpoint(tmp_path, monkeypatch):
    from analyst import chat
    ctx, _ = _ctx("AVVAKTA")
    t, _ = chat.rule_based("hej", ctx, "gold")
    assert "Du kan fråga mig" in t and "Gör inget" in t
    server, c = _client(tmp_path, monkeypatch)
    with c:
        c.cookies.set("cc_token", server.token())
        g = c.get("/api/glossary", headers={"X-Requested-With": "cc"}).json()
        assert g["terms"]["stop"]["title"] == "Stop-loss" and set(g["status"]) == {"MÖJLIG ENTRY", "BEVAKA", "AVVAKTA", "KÖP INTE"}
        assert all(v["icon"] and v["head"] for v in g["status"].values())
