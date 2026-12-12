"""Tester som tillkom efter mutationsgranskningen: varje test låser en pengakritisk gräns som tidigare kunde ändras utan att något test märkte det."""
import time
from datetime import datetime

import numpy as np
import pytest

from analyst import db, events_cal, marketdata, monitor, notify, positions, risk, stats, strategies
from test_command_center import FakeMD, tdb  # noqa: F401  (fixture)


def _buy(md, asset="gold", qty=10, price=100.0, name="P", **k):
    return positions.register_real(md, {"side": "buy", "asset_id": asset, "qty": qty, "price": price, "instrument_name": name, "ts": int(time.time()) - 300, **k})


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(events_cal, "blackout", lambda *a, **k: None)
    risk.save_profile({"daily_loss_limit": 0, "weekly_loss_limit": 0, "cooldown_losses": 99, "max_loss_pct_of_stake": 100, "max_leverage": 5})


def test_gate_blocks_max_loss_per_trade(tdb, quiet):
    risk.save_profile({"max_loss_per_trade": 500, "max_open_risk": 100000, "max_leveraged_exposure": 1e6})
    g = risk.gate("real", "gold", stake=10000, lev=1, loss_at_stop_pct=10)             # 1 000 kr risk > 500
    assert not g["allowed"] and any("gräns per affär" in b for b in g["blocks"])
    assert risk.gate("real", "gold", stake=10000, lev=1, loss_at_stop_pct=5)["allowed"]  # exakt 500 = på gränsen: tillåtet


def test_gate_total_open_risk_counts_existing_positions_fully_when_no_plan(tdb, quiet):
    md = FakeMD()
    _buy(md, "gold", 10, 100.0)                                                          # 1 000 kr utan plan = hela insatsen räknas som risk
    risk.save_profile({"max_loss_per_trade": 100000, "max_open_risk": 1500, "max_leveraged_exposure": 1e6})
    st = risk.limits_status("real")
    assert st["open_risk"] == pytest.approx(1000.0, abs=5)                                # öppet köpvärde (ev. courtage) – ingen plan ⇒ total förlust antas
    g = risk.gate("real", "nq", stake=1000, lev=1, loss_at_stop_pct=60)                  # 1 000 + 600 > 1 500
    assert not g["allowed"] and any("Total öppen risk" in b for b in g["blocks"])
    assert not any("Total öppen risk" in b for b in risk.gate("real", "nq", stake=1000, lev=1, loss_at_stop_pct=40)["blocks"])   # 1 400 ≤ 1 500


def test_open_risk_scales_with_leverage_when_plan_exists(tdb, quiet):
    md = FakeMD()
    _buy(md, "gold", 10, 100.0, name="BULL X5", instrument_type="daily_leveraged", leverage=5, plan={"entry": 100, "stop": 90, "t1": 120, "hold_days": 10})
    st = risk.limits_status("real")
    cost = positions._calc(db.one("SELECT id FROM positions")["id"])["open_cost"]
    assert st["open_risk"] == pytest.approx(cost * 0.5, rel=1e-6)                         # 10 % mot stop × hävstång 5 = 50 % av insatsen
    assert st["exposure"] == pytest.approx(cost * 5, rel=1e-6)


def test_gate_exposure_includes_leverage(tdb, quiet):
    risk.save_profile({"max_leveraged_exposure": 10000, "max_loss_per_trade": 1e6, "max_open_risk": 1e6})
    g = risk.gate("real", "gold", stake=4000, lev=3, loss_at_stop_pct=5)                  # 12 000 > 10 000
    assert not g["allowed"] and any("Hävstångsexponering" in b for b in g["blocks"])
    assert risk.gate("real", "gold", stake=3000, lev=3, loss_at_stop_pct=5)["allowed"]    # exakt 9 000 ≤ 10 000


def test_gate_leverage_limit_boundary(tdb, quiet):
    risk.save_profile({"max_leverage": 5})
    assert not risk.gate("real", "gold", stake=1000, lev=6)["allowed"]
    assert not any("överstiger din gräns" in b for b in risk.gate("real", "gold", stake=1000, lev=5)["blocks"])


def test_daily_limit_triggers_exactly_at_limit_and_week_starts_on_monday(tdb, monkeypatch):
    md = FakeMD()
    monkeypatch.setattr(events_cal, "blackout", lambda *a, **k: None)
    risk.save_profile({"daily_loss_limit": 0, "weekly_loss_limit": 0, "cooldown_losses": 99})
    sun = datetime(2026, 12, 6, 12, 0, tzinfo=risk.SE).timestamp()                        # söndag
    mon = datetime(2026, 12, 7, 12, 0, tzinfo=risk.SE).timestamp()                        # måndag
    positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 10, "price": 100, "instrument_name": "S", "ts": int(sun) - 3600})
    positions.register_real(md, {"side": "sell", "asset_id": "gold", "qty": 10, "price": 50, "instrument_name": "S", "ts": int(sun)})
    st = risk.limits_status("real", now=mon + 3600)
    assert st["week_pnl"] == 0 and st["day_pnl"] == 0                                     # söndagens förlust hör till föregående vecka
    st = risk.limits_status("real", now=sun + 3600)
    loss = -st["week_pnl"]
    assert loss > 400
    risk.save_profile({"weekly_loss_limit": loss, "daily_loss_limit": loss})
    st = risk.limits_status("real", now=sun + 3600)
    assert st["halted"] and len(st["halts"]) == 2                                          # förlust exakt lika med gränsen stoppar (>=)


def test_zero_result_trade_breaks_loss_streak(tdb, monkeypatch):
    md = FakeMD()
    risk.save_profile({"cooldown_losses": 1, "cooldown_hours": 24, "daily_loss_limit": 0, "weekly_loss_limit": 0})
    monkeypatch.setattr(events_cal, "blackout", lambda *a, **k: None)
    t = int(time.time())
    positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 10, "price": 100, "instrument_name": "Z1", "ts": t - 900, "fees": 0})
    positions.register_real(md, {"side": "sell", "asset_id": "gold", "qty": 10, "price": 90, "instrument_name": "Z1", "ts": t - 800, "fees": 0})
    positions.register_real(md, {"side": "buy", "asset_id": "nq", "qty": 10, "price": 100, "instrument_name": "Z2", "ts": t - 700, "fees": 0})
    positions.register_real(md, {"side": "sell", "asset_id": "nq", "qty": 10, "price": 100, "instrument_name": "Z2", "ts": t - 600, "fees": 0})
    assert risk.limits_status("real")["loss_streak"] == 0                                  # senaste affären gick exakt 0 ⇒ ingen förlustföljd


def test_stake_for_minimum_courtage(tdb):
    prof = {"max_leveraged_exposure": 0}
    # litet belopp: courtaget är minimicourtage 39 kr per sida ⇒ (100 − 78) / 5 % = 440
    assert risk.stake_for(100, 5, 1, prof, fees=(0.069, 39)) == 440.0
    assert risk.stake_for(100, 5, 1, prof, fees=(0.0, 0.0)) == 2000.0


# --------------------------------------------------------------------------- monitor
def _real_with_plan(md):
    return positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 10, "price": 50, "instrument_name": "BULL GOLD X3", "instrument_type": "daily_leveraged", "leverage": 3,
                                        "plan": {"entry": 100, "stop": 95, "t1": 110, "hold_days": 10}, "ts": int(time.time()) - 60})


def test_stop_and_target_trigger_exactly_at_level(tdb):
    md = FakeMD(price=95.0)
    _real_with_plan(md)
    monitor.check_positions(md)
    assert db.one("SELECT 1 x FROM events WHERE kind='stop_hit'")                           # kurs == stop ⇒ larm
    db.x("DELETE FROM events")
    md.price = 110.0
    monitor.check_positions(md)
    assert db.one("SELECT 1 x FROM events WHERE kind='target_hit'")                         # kurs == mål ⇒ larm


@pytest.mark.parametrize("state", ["CACHE", "NO_DATA"])
def test_no_stop_alarm_on_untrusted_price_but_blind_warning(tdb, state):
    md = FakeMD(price=90.0, state=state)
    q0 = md.quote
    md.quote = lambda aid, **k: {**q0(aid, **k), "freshness": {"state": state, "label": state, "age_s": 3 * 3600}}      # kursen är 3 timmar gammal
    _real_with_plan(md)
    monitor.check_positions(md)
    assert not db.q("SELECT 1 FROM events WHERE kind IN ('stop_hit','target_hit')")
    assert db.one("SELECT 1 x FROM events WHERE kind='stop_blind'")


def test_paper_position_hints_never_push(tdb, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "hemlig-topic-123456789012345")
    md = FakeMD(price=100.0)
    v = positions.open_paper(md, "gold", 5000, order_type="market")
    monkeypatch.setattr(positions, "hints", lambda *a, **k: [{"key": "x", "sev": "high", "text": "test"}], raising=False)
    md.price = 80.0
    monitor.check_positions(md)
    sev = [r["severity"] for r in db.q("SELECT severity FROM events WHERE kind='position_hint'")]
    assert all(s == "info" for s in sev)
    sent = []
    monkeypatch.setattr(notify, "QUIET", (24, 0))
    notify.dispatch(lambda url, data, headers: sent.append(data), now=time.time())
    assert not sent and v["mode"] == "paper"


# --------------------------------------------------------------------------- notiser
def test_critical_alarm_ignores_hourly_cap_even_when_cap_is_used_up(tdb, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "hemlig-topic-123456789012345")
    monkeypatch.setattr(notify, "QUIET", (24, 0))
    now = time.time()
    for i in range(notify.MAX_PER_HOUR):                                                    # taket är redan förbrukat av vanliga larm den senaste timmen
        eid = db.event("position_hint", f"gammalt {i}", "high", dedupe=f"old{i}")
        db.x("INSERT INTO notify_log(ts,event_id,channel,ok,info) VALUES(?,?,?,?,?)", (int(now) - 60, eid, "ntfy", 1, ""))
        db.x("UPDATE events SET notified=1 WHERE id=?", (eid,))
    db.event("position_hint", "ny vanlig", "high", dedupe="newhigh")
    db.event("stop_hit", "STOP NÅDD: Y", "critical", dedupe="s2")
    sent = []
    notify.dispatch(lambda url, data, headers: sent.append(data.decode()), now=now)
    assert len(sent) == 1 and sent[0] == "Y"                                # vanligt larm hålls, kritiskt går igenom


def test_dispatch_stops_after_two_failed_sends(tdb, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "hemlig-topic-123456789012345")
    monkeypatch.setattr(notify, "QUIET", (24, 0))
    for i in range(5):
        db.event("position_hint", f"h{i}", "high", dedupe=f"f{i}")
    calls = []

    def boom(url, data, headers):
        calls.append(1)
        raise OSError("nere")
    notify.dispatch(boom, now=time.time())
    assert len(calls) == 2                                                                 # kanalen verkar nere: avbryt efter två försök


def test_backoff_between_attempts_is_capped_at_ten_minutes(tdb, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "hemlig-topic-123456789012345")
    monkeypatch.setattr(notify, "QUIET", (24, 0))
    now = time.time()
    eid = db.event("stop_hit", "STOP NÅDD: Z", "critical", dedupe="bo")
    for k in range(8):                                                                    # åtta misslyckade tillfällen ⇒ 20·2^5 = 640 s skulle överstiga taket
        db.x("INSERT INTO notify_log(ts,event_id,channel,ok,info) VALUES(?,?,?,?,?)", (int(now) - 700 + k, eid, "ntfy", 0, "fel"))
    sent = []
    notify.dispatch(lambda url, data, headers: sent.append(data), now=now)                 # senaste försöket för 692 s sedan > 600 s tak ⇒ nytt försök
    assert len(sent) == 1


# --------------------------------------------------------------------------- statistik / data
def test_cluster_p_needs_at_least_three_clusters_and_uses_small_sample_correction():
    assert stats.cluster_p(np.arange(6.0), [1, 1, 1, 2, 2, 2]) is None
    x = np.array([1.0, 1.0, 2.0, 2.0, 3.0, 3.0, 4.0, 4.0])
    g = [1, 1, 2, 2, 3, 3, 4, 4]
    cp = stats.cluster_p(x, g)
    sums = np.array([2.0, 4.0, 6.0, 8.0])
    k, n = 4, len(x)
    se = np.sqrt(k / (k - 1) * np.sum((sums - x.mean() * 2) ** 2)) / n
    assert cp["z"] == pytest.approx(x.mean() / se, rel=1e-6)


def test_sane_rows_rejects_zero_low_and_widens_to_close():
    import pandas as pd
    df = pd.DataFrame({"ts": [1, 2], "o": [9.0, 100.0], "h": [10.0, 101.0], "l": [0.0, 97.0], "c": [9.0, 96.0], "v": 0.0})
    d, rej = marketdata.sane_rows(df)
    assert rej == 1 and list(d.ts) == [2] and d.l.iloc[0] == 96.0 and d.c.iloc[0] == 96.0   # l=0 kastas; c<l vidgar låg till stängningen


def test_drop_partial_without_session_data_uses_utc_day_and_22h_rule(tdb):
    import calendar
    midday = calendar.timegm((2026, 12, 9, 15, 0, 0))
    rows = [{"ts": midday - 86400 * (3 - i) - 3600 * 5, "o": 1, "h": 1, "l": 1, "c": 1} for i in range(4)]       # sista stapeln stämplad idag (UTC) 10:00
    assert len(strategies._drop_partial("nometa", rows, now=midday)) == 3                    # kl 15 UTC samma dag ⇒ pågående
    assert len(strategies._drop_partial("nometa", rows, now=midday + 9 * 3600)) == 4          # efter 22 UTC ⇒ stängd


def _fake_trades(base, n, ret=0.10, cls="aktier", atr_pct=2.0):
    return [{"name": f"A{i}", "asset_id": f"a{i}", "cls": cls, "strategy": "bb_studs", "strategy_name": "x", "signal_ts": base + i * 3600, "state": "stängd", "reason": "mål",
             "bars": 3, "entry": 100.0, "exit_ts": base + 10 * 86400, "exit_px": 101.0, "hold": 20, "stop_atr": 3.0, "atr_pct": atr_pct, "ret": {L: ret for L in (1, 2, 3, 5, 10, 15, 20)}}
            for i in range(n)]


def test_replay_fee_is_two_sided_and_pnl_uses_chosen_leverage_once(tdb, monkeypatch):
    from analyst import forward
    from analyst.config import load_config
    base = 1_700_000_000
    monkeypatch.setattr(forward, "_trades_cached", lambda days, profile=None, selection="expanding", **k: _fake_trades(base, 1))
    r = forward.replay(base - 1, _cmp=False)
    t = r["trades"][-1]
    cp = load_config()["paper"]
    fee = 2 * max(t["stake"] * float(cp.get("fee_pct", 0.069)) / 100, float(cp.get("min_fee", 1.0)))
    assert r["fees_total"] == pytest.approx(fee)
    assert t["pnl"] == pytest.approx(t["stake"] * 0.10 - fee)                              # ret är redan per insats vid vald hävstång: ingen extra multiplikation


def test_replay_skips_when_total_risk_or_exposure_exceeded(tdb, monkeypatch):
    from analyst import forward
    base = 1_700_000_000
    monkeypatch.setattr(forward, "_trades_cached", lambda days, profile=None, selection="expanding", **k: _fake_trades(base, 4))
    risk.save_profile({"max_positions": 10, "max_open_risk": 0.0001, "max_leveraged_exposure": 1e9})                # ryms inte ens en affärs risk
    r = forward.replay(base - 1, _cmp=False)
    assert r["kpi"]["taken"] == 0 and r["skipped"]["risk"] == 4
    risk.save_profile({"max_positions": 10, "max_open_risk": 1e9, "max_leveraged_exposure": 1})                     # exponeringstak 1 kr: stake_for kapar till 0, men taket får inte ignoreras
    r2 = forward.replay(base - 1, _cmp=False)
    assert r2["kpi"]["taken"] + r2["skipped"]["exponering"] + r2["skipped"]["risk"] + r2["skipped"]["platser"] + r2["skipped"].get("samma tillgång", 0) == 4
    risk.save_profile({"max_positions": 10, "max_open_risk": 1e9, "max_leveraged_exposure": 1e9})
    one = forward.replay(base - 1, _cmp=False)["trades"][-1]
    cap = one["stake"] * one["lev"] * 1.5                                                                           # ryms en affär men inte två
    risk.save_profile({"max_positions": 10, "max_open_risk": 1e9, "max_leveraged_exposure": cap})
    r3 = forward.replay(base - 1, _cmp=False)
    assert r3["kpi"]["taken"] == 1 and r3["skipped"]["exponering"] == 3


# --------------------------------------------------------------------------- kaosgranskningen: stopp-bevakningen får inte tystna
def test_stop_alarm_is_sent_directly_when_database_cannot_write(tdb, monkeypatch):
    import sqlite3
    md = FakeMD(price=90.0)
    _real_with_plan(md)
    sent = []
    monkeypatch.setattr(notify, "send", lambda title, msg, sev="high", transport=None: sent.append((title, msg, sev)) or [])
    real_event = db.event

    def boom(*a, **k):
        raise sqlite3.OperationalError("database or disk is full")
    monkeypatch.setattr(db, "event", boom)
    monitor.check_positions(md)                                                 # kastar inte, och larmet går direkt
    monkeypatch.setattr(db, "event", real_event)
    assert any(t == "STOP NÅDD" and s == "critical" for t, m, s in sent)


def test_stale_but_trusted_price_gives_blind_warning(tdb):
    md = FakeMD(price=100.0, state="FÖRSENAD")                                   # över stop, under mål, kursen är 3 timmar gammal under öppen marknad
    q0 = md.quote
    md.quote = lambda aid, **k: {**q0(aid, **k), "freshness": {"state": "FÖRSENAD", "label": "FÖRSENAD", "age_s": 3 * 3600, "market_open": True}}
    _real_with_plan(md)
    monitor.check_positions(md)
    assert db.one("SELECT 1 x FROM events WHERE kind='stop_blind'") and not db.q("SELECT 1 FROM events WHERE kind IN ('stop_hit','target_hit')")


def test_unfollowable_real_position_is_pushed_as_high(tdb, monkeypatch):
    md = FakeMD(price=90.0)
    _real_with_plan(md)
    monkeypatch.setattr(positions, "position_view", lambda *a, **k: (_ for _ in ()).throw(KeyError("entries")))
    monitor.check_positions(md)
    e = db.one("SELECT severity,kind FROM events WHERE kind IN ('stop_blind','monitor_error')")
    assert e["kind"] == "stop_blind" and e["severity"] == "high"


def test_critical_and_target_alarms_survive_a_long_notification_outage(tdb, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "hemlig-topic-123456789012345")
    monkeypatch.setattr(notify, "QUIET", (24, 0))
    now = time.time()
    for kind, sev in (("stop_hit", "critical"), ("target_hit", "high"), ("position_hint", "high")):
        eid = db.event(kind, f"{kind} gammalt", sev, dedupe=kind)
        db.x("UPDATE events SET ts=? WHERE id=?", (int(now) - 14 * 3600, eid))                  # 14 timmar gammalt (ntfy var nere)
    sent = []
    notify.dispatch(lambda url, data, headers: sent.append(data.decode()), now=now)
    assert len(sent) == 2 and not any("position_hint" in x for x in sent)                    # stop och mål skickas, gamla tips släpps


def test_backoff_ignores_clock_that_jumped_back(tdb, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "hemlig-topic-123456789012345")
    monkeypatch.setattr(notify, "QUIET", (24, 0))
    now = time.time()
    eid = db.event("stop_hit", "STOP NÅDD: K", "critical", dedupe="clk")
    db.x("INSERT INTO notify_log(ts,event_id,channel,ok,info) VALUES(?,?,?,?,?)", (int(now) + 7200, eid, "ntfy", 0, "fel"))   # försöket loggades när klockan låg 2 h fram
    sent = []
    notify.dispatch(lambda url, data, headers: sent.append(data), now=now)
    assert len(sent) == 1


def test_monitor_counts_as_stale_after_repeated_failures():
    from analyst import server
    server.STATE["workers"]["monitor"] = {"ok": False, "at": int(time.time()), "error": "x", "fails": 6}
    server.JOB_EVERY.setdefault("monitor", 60)
    assert "monitor" in server.stale_jobs()
    server.STATE["workers"]["monitor"] = {"ok": True, "at": int(time.time())}


@pytest.mark.parametrize("bad", [float("nan"), -5.0, 1e300, 1e12])
def test_quote_rejects_implausible_prices(tdb, bad):
    import json
    now = int(time.time())
    rs, re_ = now - 3600 * 5, now + 3600 * 3
    with db.tx() as c:
        c.execute("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES('gold','1d',?,100,101,99,100,0,'t',?)", (rs - 86400, now))
        c.execute("INSERT OR REPLACE INTO feed_meta(asset_id,tf,json,fetched_at,source) VALUES('gold','1d',?,?,'t')", (json.dumps({"reg_start": rs, "reg_end": re_}), now))
        c.execute("INSERT OR REPLACE INTO feed_meta(asset_id,tf,json,fetched_at,source) VALUES('gold','5m',?,?,'t')",
                  (json.dumps({"price": None if bad != bad else bad, "price_ts": now, "reg_start": rs, "reg_end": re_}), now))
    q = marketdata.MarketData().quote("gold", cache_only=True)
    assert q["price"] is None or 40 <= q["price"] <= 250                                      # orimligt värde används aldrig; fallback = senaste lagrade stängning


def test_plan_and_manual_quote_validation(tdb):
    md = FakeMD()
    base = {"side": "buy", "asset_id": "gold", "qty": 1, "price": 10, "instrument_name": "V"}
    for bad_plan in ({"entry": 100, "stop": 95, "t1": 110, "hold_days": -5}, {"entry": 100, "stop": 95, "t1": 110, "t2": 105}, {"entry": 100, "stop": 95, "t1": float("inf")}):
        with pytest.raises(ValueError):
            positions.register_real(md, {**base, "plan": bad_plan})
    with pytest.raises(ValueError):
        positions.add_manual_quote(1, float("nan"))
    with pytest.raises(ValueError):
        positions.add_manual_quote(1, 10.0, ts=int(time.time()) + 86400)


def test_delayed_alarm_for_closed_position_is_not_sent(tdb, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "hemlig-topic-123456789012345")
    monkeypatch.setattr(notify, "QUIET", (24, 0))
    md = FakeMD(price=90.0)
    v = _real_with_plan(md)
    monitor.check_positions(md)
    db.x("UPDATE events SET ts=ts-7200 WHERE kind='stop_hit'")                    # larmet blev försenat (kanalen var nere)
    db.x("UPDATE positions SET state='closed' WHERE id=?", (v["id"],))             # och positionen hann stängas
    sent = []
    notify.dispatch(lambda url, data, headers: sent.append(data), now=time.time())
    assert not sent and db.one("SELECT notified FROM events WHERE kind='stop_hit'")["notified"] == 1


def test_real_crash_over_60_percent_still_alarms(tdb):
    import json
    md = marketdata.MarketData()
    now = int(time.time())
    rs, re_ = now - 3600 * 5, now + 3600 * 3
    with db.tx() as c:
        c.execute("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES('gold','1d',?,100,101,99,100,0,'t',?)", (rs - 86400, now))
        c.execute("INSERT OR REPLACE INTO feed_meta(asset_id,tf,json,fetched_at,source) VALUES('gold','1d',?,?,'t')", (json.dumps({"reg_start": rs, "reg_end": re_}), now))
        c.execute("INSERT OR REPLACE INTO feed_meta(asset_id,tf,json,fetched_at,source) VALUES('gold','5m',?,?,'t')", (json.dumps({"price": 35.0, "price_ts": now, "reg_start": rs, "reg_end": re_}), now))
        c.execute("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES('gold','5m',?,40,41,34,35,0,'t',?)", (now // 300 * 300, now))
    q = md.quote("gold", cache_only=True)
    assert q["price"] == 35.0                                                   # kraschen (−65 %) är trovärdig och används: STOPP-larmet går
    v = positions.register_real(FakeMD(), {"side": "buy", "asset_id": "gold", "qty": 10, "price": 50, "instrument_name": "B", "instrument_type": "daily_leveraged", "leverage": 3,
                                           "plan": {"entry": 100, "stop": 95, "t1": 110, "hold_days": 10}, "ts": now - 600})
    monitor.check_positions(md)
    assert db.one("SELECT 1 x FROM events WHERE kind='stop_hit'") and v["id"]


def test_fallback_alarm_is_not_repeated_every_cycle(tdb, monkeypatch):
    import sqlite3
    monitor._DIRECT_SENT.clear()
    monitor._DIRECT_TRY.clear()
    sent = []
    monkeypatch.setattr(notify, "send", lambda *a, **k: sent.append(a) or [{"channel": "ntfy", "ok": True}])
    real = db.event
    monkeypatch.setattr(db, "event", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("full")))
    for _ in range(5):
        monitor._alarm("stop_hit", "STOP NÅDD: X", "critical", dedupe="stp:1:d")
    monitor._alarm("buy_signal", "KÖP", "high", dedupe="b")                       # köpsignaler skickas inte som reserv
    monkeypatch.setattr(db, "event", real)
    assert len(sent) == 1


def test_network_failure_pauses_symbol_only_briefly():
    marketdata.SYM_FAIL.clear()
    marketdata._sym_fail("X", "5m", net=True)
    assert marketdata.SYM_FAIL[("X", "5m")][1] - time.time() <= 21
    for _ in range(6):
        marketdata._sym_fail("X", "5m", net=True)
    assert marketdata.SYM_FAIL[("X", "5m")][1] - time.time() <= 121               # tak 2 min för nätfel
    marketdata._sym_fail("Y", "1d")
    assert marketdata.SYM_FAIL[("Y", "1d")][1] - time.time() >= 590                # trasig symbol (404/tomt): lång paus
    marketdata.SYM_FAIL.clear()


def test_only_latest_delayed_stop_alarm_per_position_is_sent_with_age_note(tdb, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "hemlig-topic-123456789012345")
    monkeypatch.setattr(notify, "QUIET", (24, 0))
    md = FakeMD(price=90.0)
    v = _real_with_plan(md)
    now = time.time()
    for k, hrs in enumerate((60, 36, 12)):
        eid = db.event("stop_hit", f"STOP NÅDD: P{k}", "critical", position_id=v["id"], dedupe=f"old{k}")
        db.x("UPDATE events SET ts=? WHERE id=?", (int(now - hrs * 3600), eid))
    sent = []
    notify.dispatch(lambda url, data, headers: sent.append(data.decode()), now=now)
    assert len(sent) == 1 and "P2" in sent[0] and "kontrollera nuvarande kurs" in sent[0]


def test_implausible_price_below_stop_still_raises_critical(tdb):
    import json
    now = int(time.time())
    rs, re_ = now - 3600 * 5, now + 3600 * 3
    with db.tx() as c:
        c.execute("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES('gold','1d',?,100,101,99,100,0,'t',?)", (rs - 86400, now))
        c.execute("INSERT OR REPLACE INTO feed_meta(asset_id,tf,json,fetched_at,source) VALUES('gold','1d',?,?,'t')", (json.dumps({"reg_start": rs, "reg_end": re_}), now))
        c.execute("INSERT OR REPLACE INTO feed_meta(asset_id,tf,json,fetched_at,source) VALUES('gold','5m',?,?,'t')", (json.dumps({"price": 5.0, "price_ts": now, "reg_start": rs, "reg_end": re_}), now))
        c.execute("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES('gold','5m',?,40,41,4,5,0,'t',?)", (now // 300 * 300, now))
    md = marketdata.MarketData()
    q = md.quote("gold", cache_only=True)
    assert q["price"] is None and q["raw_price"] == 5.0                                     # −95 %: utanför ×0,1 ⇒ otrovärdig
    positions.register_real(FakeMD(), {"side": "buy", "asset_id": "gold", "qty": 10, "price": 50, "instrument_name": "B", "instrument_type": "daily_leveraged", "leverage": 3,
                                       "plan": {"entry": 100, "stop": 95, "t1": 110, "hold_days": 10}, "ts": now - 600})
    monitor.check_positions(md)
    e = db.one("SELECT severity,message FROM events WHERE kind='stop_hit'")
    assert e and e["severity"] == "critical" and "orimlig" in e["message"]


def test_fallback_send_failure_is_retried_next_cycle(tdb, monkeypatch):
    import sqlite3
    monitor._DIRECT_SENT.clear()
    monitor._DIRECT_TRY.clear()
    calls = []
    monkeypatch.setattr(notify, "send", lambda *a, **k: calls.append(1) or [{"channel": "ntfy", "ok": False}])
    monkeypatch.setattr(db, "event", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("full")))
    monitor._alarm("stop_hit", "STOP NÅDD: X", "critical", dedupe="k")
    monitor._alarm("stop_hit", "STOP NÅDD: X", "critical", dedupe="k")                        # direkt efter: väntar en minut (hängande ntfy ska inte låsa bevakningen)
    assert len(calls) == 1
    monitor._DIRECT_TRY.clear()                                                               # en minut senare: nytt försök, eftersom det första misslyckades
    monitor._alarm("stop_hit", "STOP NÅDD: X", "critical", dedupe="k")
    assert len(calls) == 2


def test_network_failures_flag_provider_even_with_short_pauses():
    marketdata.SYM_FAIL.clear()
    marketdata.NET_FAIL.clear()
    marketdata.HEALTH.ok("yahoo")
    for i in range(10):
        marketdata._sym_fail(f"S{i}", "5m", net=True)
    assert marketdata.HEALTH.get("yahoo")["fails"] >= 1 and marketdata.HEALTH.get("yahoo")["err"]
    marketdata.SYM_FAIL.clear()
    marketdata.NET_FAIL.clear()
    marketdata.HEALTH.ok("yahoo")


def test_stop_question_alarm_needs_open_market_fresh_price_and_no_scale_error(tdb):
    import json
    md = marketdata.MarketData()
    now = int(time.time())

    def setup(price, closed=False, age=0):
        db.x("DELETE FROM events"); db.x("DELETE FROM bars"); db.x("DELETE FROM feed_meta")
        rs, re_ = (now - 7 * 3600, now - 3600) if closed else (now - 3600 * 5, now + 3600 * 3)
        with db.tx() as c:
            c.execute("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES('gold','1d',?,100,101,99,100,0,'t',?)", (rs - 86400, now))
            c.execute("INSERT OR REPLACE INTO feed_meta(asset_id,tf,json,fetched_at,source) VALUES('gold','1d',?,?,'t')", (json.dumps({"reg_start": rs, "reg_end": re_}), now))
            c.execute("INSERT OR REPLACE INTO feed_meta(asset_id,tf,json,fetched_at,source) VALUES('gold','5m',?,?,'t')", (json.dumps({"price": price, "price_ts": now - age, "reg_start": rs, "reg_end": re_}), now))
            c.execute("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES('gold','5m',?,40,41,1,?,0,'t',?)", ((now - age) // 300 * 300, price, now))
    positions.register_real(FakeMD(), {"side": "buy", "asset_id": "gold", "qty": 10, "price": 50, "instrument_name": "B", "instrument_type": "daily_leveraged", "leverage": 3,
                                       "plan": {"entry": 100, "stop": 95, "t1": 110, "hold_days": 10}, "ts": now - 600})
    setup(5.0, closed=True)
    monitor.check_positions(md)
    assert not db.q("SELECT 1 FROM events WHERE kind='stop_hit'")                           # marknaden stängd: inget STOP?
    setup(5.0, age=3 * 3600)
    monitor.check_positions(md)
    assert not db.q("SELECT 1 FROM events WHERE kind='stop_hit'")                           # kursen 3 timmar gammal: inget STOP?
    setup(1.0)
    monitor.check_positions(md)
    assert not db.q("SELECT 1 FROM events WHERE kind='stop_hit'")                           # ×0,01 = skalfel (pence/pund): ingen STOP?
    setup(5.0)
    monitor.check_positions(md)
    monitor.check_positions(md)
    assert len(db.q("SELECT 1 FROM events WHERE kind='stop_hit'")) == 1                     # färsk, orimlig, under stop: en gång per dag


def test_recovered_symbols_do_not_count_as_net_failures():
    marketdata.SYM_FAIL.clear(); marketdata.NET_FAIL.clear(); marketdata.HEALTH.ok("yahoo")
    for i in range(9):
        marketdata._sym_fail(f"R{i}", "5m", net=True)
    marketdata.NET_FAIL.pop("R0", None); marketdata.SYM_FAIL.pop(("R0", "5m"), None)       # en återhämtar sig (lyckad hämtning rensar båda)
    marketdata._sym_fail("R9", "5m", net=True)
    assert marketdata.HEALTH.get("yahoo")["fails"] == 0                                    # 9 samtidiga: under tröskeln
    marketdata.SYM_FAIL.clear(); marketdata.NET_FAIL.clear()


def test_duplicate_trade_is_rejected_unless_allowed(tdb):
    now = int(time.time())
    d = {"side": "buy", "asset_id": "gold", "qty": 10, "price": 50, "instrument_name": "B", "instrument_type": "daily_leveraged", "leverage": 3, "ts": now - 30}
    pid = positions.register_real(FakeMD(), dict(d))
    import pytest
    with pytest.raises(ValueError, match="dubbeltryck"):
        positions.register_real(FakeMD(), {**d, "ts": now - 10})                             # samma affär 20 s senare = dubbeltryck
    assert db.one("SELECT COUNT(*) n FROM trades")["n"] == 1
    positions.register_real(FakeMD(), {**d, "ts": now - 10, "allow_duplicate": True})        # medvetet två lika affärer
    positions.register_real(FakeMD(), {**d, "qty": 11, "ts": now - 5})                       # annat antal är ok
    assert db.one("SELECT COUNT(*) n FROM trades")["n"] == 3


def test_bear_instrument_cannot_follow_buy_plan_even_by_instrument_id(tdb):
    now = int(time.time())
    iid = positions.get_or_create_instrument({"name": "BEAR X", "underlying_asset_id": "gold", "type": "daily_leveraged", "direction": -1, "leverage": 3})
    import pytest
    with pytest.raises(ValueError, match="BEAR"):
        positions.register_real(FakeMD(), {"side": "buy", "asset_id": "gold", "qty": 1, "price": 10, "instrument_id": iid,
                                           "plan": {"entry": 100, "stop": 95, "t1": 110, "hold_days": 10}, "ts": now - 10})


def test_loss_limit_halt_survives_deleting_the_losing_trade(tdb, monkeypatch):
    from analyst import risk, events_cal
    monkeypatch.setattr(events_cal, "blackout", lambda *a, **k: None)
    risk.save_profile({"daily_loss_limit": 800, "cooldown_losses": 99})
    now = int(time.time())
    md = FakeMD()
    positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 10, "price": 100, "instrument_name": "A", "ts": now - 900})
    positions.register_real(md, {"side": "sell", "asset_id": "gold", "qty": 10, "price": 10, "instrument_name": "A", "ts": now - 600})   # −900 kr
    assert risk.limits_status("real")["halted"]
    sell = db.one("SELECT id FROM trades WHERE side='sell'")["id"]
    positions.delete_real_trade(md, sell)
    st = risk.limits_status("real")
    assert st["halted"] and "ligger kvar" in st["halts"][0]                                  # att radera förlusten häver inte dagsspärren


def test_trades_cache_single_flight_and_stale_while_revalidate(monkeypatch):
    import threading
    from analyst import forward
    forward._HCACHE.clear(); forward._KLOCKS.clear()
    calls = []
    gate = threading.Event()

    def slow(since, profile=None, selection="expanding"):
        calls.append(1)
        gate.wait(5)
        return [{"n": len(calls)}]
    monkeypatch.setattr(forward, "trades", slow)
    monkeypatch.setattr(forward.strategies, "profile_name", lambda: "p")
    gate.set()
    assert forward._trades_cached(365) == [{"n": 1}]
    assert forward._trades_cached(365, compute=False) == [{"n": 1}]
    key = (365, "p", "expanding")
    forward._HCACHE[key] = (-1, [{"n": 0}])                                                   # gammal timme
    gate.clear()
    out = []
    t = threading.Thread(target=lambda: out.append(forward._trades_cached(365)))
    t.start(); time.sleep(0.3)
    assert forward._trades_cached(365) == [{"n": 0}]                                          # andra tråden får gamla värdet direkt, räknar inte om
    assert forward._trades_cached(365, compute=False) == [{"n": 0}]
    gate.set(); t.join(5)
    assert len(calls) == 2 and out[0] == [{"n": 2}]
    forward._HCACHE.clear()
    assert forward._trades_cached(7, compute=False) is None                                   # bevakningsloopen räknar aldrig själv


def test_prune_drops_old_intraday_bars_but_never_daily(tdb):
    now = int(time.time())
    with db.tx() as c:
        for tf, ts in (("5m", now - 200 * 86400), ("5m", now - 10 * 86400), ("1d", now - 3000 * 86400)):
            c.execute("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES('gold',?,?,1,1,1,1,0,'t',?)", (tf, ts, now))
    db.prune(now)
    left = sorted((r["tf"], r["ts"]) for r in db.q("SELECT tf,ts FROM bars WHERE asset_id='gold'"))
    assert ("1d", now - 3000 * 86400) in left and ("5m", now - 10 * 86400) in left and ("5m", now - 200 * 86400) not in left


def test_held_asset_bypasses_global_yahoo_pause_but_rate_limited(tdb):
    now = int(time.time())
    positions.register_real(FakeMD(), {"side": "buy", "asset_id": "gold", "qty": 1, "price": 10, "instrument_name": "H", "ts": now - 60})
    marketdata._HELD_TRY.clear()
    assert marketdata._held_bypass("yahoo", "gold") is True                                  # första försöket släpps igenom
    assert marketdata._held_bypass("yahoo", "gold") is False                                 # sedan högst ett per 45 s
    assert marketdata._held_bypass("yahoo", "silver") is False                               # ej innehavd tillgång väntar ut uppehållet
    assert marketdata._held_bypass("stooq", "gold") is False


def test_bear_by_name_cannot_follow_buy_plan(tdb):
    now = int(time.time())
    positions.get_or_create_instrument({"name": "BEAR Y X3", "underlying_asset_id": "gold", "type": "daily_leveraged", "direction": -1, "leverage": 3})
    import pytest
    with pytest.raises(ValueError, match="BEAR"):                                            # UI skickar namn + direction 1: produktens riktning gäller
        positions.register_real(FakeMD(), {"side": "buy", "asset_id": "gold", "qty": 1, "price": 10, "instrument_name": "BEAR Y X3", "direction": 1,
                                           "plan": {"entry": 100, "stop": 95, "t1": 110, "hold_days": 10}, "ts": now - 10})


def test_limits_status_survives_failed_halt_write_and_refreshes_record(tdb, monkeypatch):
    from analyst import risk
    risk.save_profile({"daily_loss_limit": 800, "cooldown_losses": 99})
    now = int(time.time())
    md = FakeMD()
    positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 10, "price": 100, "instrument_name": "A", "ts": now - 900})
    positions.register_real(md, {"side": "sell", "asset_id": "gold", "qty": 10, "price": 10, "instrument_name": "A", "ts": now - 600})
    monkeypatch.setattr(db, "set_setting", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("readonly")))
    st = risk.limits_status("real")
    assert st["halted"]                                                                       # skrivfel => ändå spärr (räknas på levande siffror)


def test_halt_record_is_tightened_when_loss_grows(tdb):
    from analyst import risk
    risk.save_profile({"daily_loss_limit": 800, "cooldown_losses": 99})
    now = int(time.time())
    md = FakeMD()
    positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 10, "price": 100, "instrument_name": "A", "ts": now - 900})
    positions.register_real(md, {"side": "sell", "asset_id": "gold", "qty": 10, "price": 10, "instrument_name": "A", "ts": now - 600})    # −900
    risk.limits_status("real")
    key = [r["key"] for r in db.q("SELECT key FROM settings WHERE key LIKE 'halt_day:real:%'")][0]
    assert db.setting(key)["pnl"] == -900
    risk.save_profile({"daily_loss_limit": 1000})                                              # höjd gräns släpper spärren
    assert not risk.limits_status("real")["halted"]
    positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 10, "price": 100, "instrument_name": "B", "ts": now - 500})
    positions.register_real(md, {"side": "sell", "asset_id": "gold", "qty": 10, "price": 50, "instrument_name": "B", "ts": now - 400})    # −500 till => −1400
    assert risk.limits_status("real")["halted"] and db.setting(key)["pnl"] <= -1400


def test_halt_recorded_even_if_losing_sell_is_deleted_before_any_read(tdb):
    from analyst import risk
    risk.save_profile({"daily_loss_limit": 800, "cooldown_losses": 99})
    now = int(time.time())
    md = FakeMD()
    positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 10, "price": 100, "instrument_name": "A", "ts": now - 900})
    positions.register_real(md, {"side": "sell", "asset_id": "gold", "qty": 10, "price": 10, "instrument_name": "A", "ts": now - 600})
    positions.delete_real_trade(md, db.one("SELECT id FROM trades WHERE side='sell'")["id"])
    assert risk.limits_status("real")["halted"]


def test_non_dict_values_give_400_not_500(tdb):
    from fastapi.testclient import TestClient
    from analyst import server
    c = TestClient(server.app, base_url="http://localhost")
    h = {"X-Requested-With": "cc"}
    assert c.post("/api/profile", json={"profile": ["x"]}, headers=h).status_code in (400, 401)
    assert c.get("/api/events?limit=-1", headers=h).status_code in (422, 401)


def test_weekly_stats_has_deflated_sharpe_that_shrinks_with_trials():
    from analyst import forward
    now = 1_700_000_000
    closed = [{"exit_ts": now - (80 - i) * 7 * 86400 + 3600, "pnl": 50.0 + (i % 5) * 40 - 60 * (i % 3 == 0)} for i in range(80)]
    w = forward.weekly_stats(closed, closed[0]["exit_ts"] - 86400, now=now)
    assert w["dsr"]["prob_after_22_trials"] <= w["dsr"]["prob_single"] <= 1.0


def _held_position(now, entry=100, stop=95, t1=110):
    return positions.register_real(FakeMD(), {"side": "buy", "asset_id": "gold", "qty": 10, "price": 50, "instrument_name": "B", "instrument_type": "daily_leveraged", "leverage": 3,
                                              "plan": {"entry": entry, "stop": stop, "t1": t1, "hold_days": 10}, "ts": now - 3600})


def _feed(now, price, last_low=None, last_high=None, age=0, rs=None, re_=None, state_fetch=None):
    import json
    rs = now - 3 * 3600 if rs is None else rs
    re_ = now + 3 * 3600 if re_ is None else re_
    db.x("DELETE FROM bars"); db.x("DELETE FROM feed_meta")
    with db.tx() as c:
        c.execute("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES('gold','1d',?,100,101,99,100,0,'t',?)", (rs - 86400, now))
        c.execute("INSERT OR REPLACE INTO feed_meta(asset_id,tf,json,fetched_at,source) VALUES('gold','1d',?,?,'t')", (json.dumps({"reg_start": rs, "reg_end": re_}), now))
        c.execute("INSERT OR REPLACE INTO feed_meta(asset_id,tf,json,fetched_at,source) VALUES('gold','5m',?,?,'t')", (json.dumps({"price": price, "price_ts": now - age, "reg_start": rs, "reg_end": re_}), now))
        t0 = (now - age) // 300 * 300
        c.execute("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES('gold','5m',?,?,?,?,?,0,'t',?)",
                  (t0 - 600, price, last_high or price, last_low or price, price, now))
        c.execute("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES('gold','5m',?,?,?,?,?,0,'t',?)", (t0, price, price, price, price, now))


def test_wick_below_stop_alarms_even_if_price_recovered(tdb):
    now = int(time.time())
    _held_position(now)
    _feed(now, 101.0, last_low=94.0)                                                          # lågt 94 < stop 95, nu 101
    monitor.check_positions(marketdata.MarketData())
    ev = db.q("SELECT message,severity FROM events WHERE kind='stop_hit'")
    assert len(ev) == 1 and ev[0]["severity"] == "critical" and "intradag" in ev[0]["message"] and "Din plan säger: sälj" in ev[0]["message"]
    monitor.check_positions(marketdata.MarketData())
    assert len(db.q("SELECT 1 FROM events WHERE kind='stop_hit'")) == 1                       # en gång per dag


def test_wick_above_target_alarms_target(tdb):
    now = int(time.time())
    _held_position(now)
    _feed(now, 104.0, last_high=111.0)
    monitor.check_positions(marketdata.MarketData())
    assert len(db.q("SELECT 1 FROM events WHERE kind='target_hit'")) == 1


def test_dead_feed_over_a_weekday_night_is_blind_even_though_market_looks_closed(tdb, monkeypatch):
    now = int(time.time())
    _held_position(now)
    monkeypatch.setattr(monitor.time, "gmtime", lambda *a: time.struct_time((2026, 12, 9, 12, 0, 0, 2, 343, 0)))        # onsdag
    _feed(now, 100.0, age=20 * 3600, rs=now - 30 * 3600, re_=now - 24 * 3600)                  # sessionsfönstret ligger gammalt: market_open=False
    monkeypatch.setattr(marketdata.MarketData, "quote", lambda self, aid, **k: {"asset_id": aid, "price": 100.0, "ts": now - 20 * 3600, "freshness": {"state": "CACHAD", "age_s": 20 * 3600, "market_open": False}, "prev_close": 100.0, "change_pct": 0.0})
    monitor.check_positions(marketdata.MarketData())
    assert db.q("SELECT 1 FROM events WHERE kind='stop_blind'")


def test_stats_work_for_closed_strategy_position_without_rr_net(tdb):
    now = int(time.time())
    positions.register_real(FakeMD(), {"side": "buy", "asset_id": "gold", "qty": 10, "price": 50, "instrument_name": "S", "plan": {"entry": 100, "stop": 95, "t1": 110, "hold_days": 10}, "ts": now - 7200})
    positions.register_real(FakeMD(), {"side": "sell", "asset_id": "gold", "qty": 10, "price": 52, "instrument_name": "S", "ts": now - 3600})
    s = positions.stats(FakeMD(), "real")
    assert s and s["n_closed"] >= 1 if "n_closed" in s else s is not None


def test_addon_buy_warns_about_total_exposure_and_ignored_plan(tdb):
    from analyst import risk
    risk.save_profile({"max_leveraged_exposure": 20000.0, "max_loss_per_trade": 1000.0, "max_open_risk": 100000.0})
    now = int(time.time())
    md = FakeMD()
    base = {"side": "buy", "asset_id": "gold", "qty": 100, "price": 100, "instrument_name": "B", "instrument_type": "daily_leveraged", "leverage": 3, "plan": {"entry": 100, "stop": 95, "t1": 110, "hold_days": 10}}
    positions.register_real(md, {**base, "ts": now - 3600})
    v = positions.register_real(md, {**base, "qty": 90, "ts": now - 600, "plan": {"entry": 100, "stop": 97, "t1": 110, "hold_days": 10}})
    w = " ".join(v["rule_warnings"])
    assert "ursprungliga plan" in w and "exponering" in w


def test_wick_ignores_implausible_bars_and_uses_own_target_key(tdb):
    now = int(time.time())
    _held_position(now)
    _feed(now, 104.0, last_high=300.0)                                                        # datafel: stapel 3× över kurs
    monitor.check_positions(marketdata.MarketData())
    assert not db.q("SELECT 1 FROM events WHERE kind='target_hit'")
    _feed(now, 101.0, last_low=52.0)                                                          # −48 % på 5 min: datafel, inget kritiskt larm
    monitor.check_positions(marketdata.MarketData())
    assert not db.q("SELECT 1 FROM events WHERE kind='stop_hit'")
    _feed(now, 104.0, last_high=111.0)                                                        # trovärdig topp: larm med eget nyckelnamn
    monitor.check_positions(marketdata.MarketData())
    assert db.one("SELECT dedupe FROM events WHERE kind='target_hit'")["dedupe"].startswith("wktgt:")
    _feed(now, 111.0)                                                                         # senare riktig målträff larmar fortfarande
    monitor.check_positions(marketdata.MarketData())
    assert len(db.q("SELECT 1 FROM events WHERE kind='target_hit'")) == 2


def test_wick_before_purchase_does_not_count(tdb):
    now = int(time.time())
    _held_position(now, entry=100, stop=99.7, t1=110)
    _feed(now, 100.5, last_low=99.0)                                                          # lågt i stapeln före köpet (köp 3600 s sedan; staplar skapas vid nu)
    db.x("UPDATE bars SET ts=? WHERE tf='5m' AND l=99.0", ((now - 3600) // 300 * 300,))
    monitor.check_positions(marketdata.MarketData())
    assert not db.q("SELECT 1 FROM events WHERE kind='stop_hit'")


def _dead_feed_run(monkeypatch, now, age, wday, hour):
    for t in ("events", "trades", "positions"):
        db.x(f"DELETE FROM {t}")
    _held_position(now)
    monkeypatch.setattr(monitor.time, "gmtime", lambda *a: time.struct_time((2026, 12, 7 + wday, hour, 0, 0, wday, 340 + wday, 0)))
    _feed(now, 100.0, age=age, rs=now - age - 6 * 3600, re_=now - age)
    monkeypatch.setattr(marketdata.MarketData, "quote", lambda self, aid, **k: {"asset_id": aid, "price": 100.0, "ts": now - age, "freshness": {"state": "CACHAD", "age_s": age, "market_open": False}, "prev_close": 100.0, "change_pct": 0.0})
    monitor.check_positions(marketdata.MarketData())
    return len(db.q("SELECT 1 FROM events WHERE kind='stop_blind'"))


def test_dead_feed_alarm_window_and_once_per_day(tdb, monkeypatch):
    now = int(time.time())
    assert _dead_feed_run(monkeypatch, now, 20 * 3600, 0, 6) == 0                              # måndag före 07 UTC: ingen larm
    assert _dead_feed_run(monkeypatch, now, 3 * 3600, 2, 12) == 0                              # kort tystnad: ingen
    assert _dead_feed_run(monkeypatch, now, 20 * 86400, 2, 12) == 0                            # >14 dygn: ligger vilande, inte ett nytt avbrott
    assert _dead_feed_run(monkeypatch, now, 6 * 86400, 2, 12) == 1                             # 6 dygn tyst: ska larma (ingen 5-dygnsgräns)
    monkeypatch.setattr(monitor.time, "gmtime", lambda *a: time.struct_time((2026, 12, 9, 18, 0, 0, 2, 343, 0)))
    monitor.check_positions(marketdata.MarketData())
    assert len(db.q("SELECT 1 FROM events WHERE kind='stop_blind'")) == 1                      # samma dygn: en gång (inte var 6:e timme)


def test_stop_ladder_is_capped_and_addon_without_plan_has_no_loss_warning(tdb):
    now = int(time.time())
    _held_position(now)
    _feed(now, 70.0)                                                                           # −26 % under stop 95
    monitor.check_positions(marketdata.MarketData())
    assert db.one("SELECT dedupe FROM events WHERE kind='stop_hit'")["dedupe"].endswith(":3")
    md = FakeMD()
    v1 = positions.register_real(md, {"side": "buy", "asset_id": "silver", "qty": 100, "price": 100, "instrument_name": "NP", "ts": now - 900})
    v2 = positions.register_real(md, {"side": "buy", "asset_id": "silver", "qty": 100, "price": 100, "instrument_name": "NP", "ts": now - 300})
    assert not any("förlust vid stop" in w.lower() for w in v2["rule_warnings"])


def test_venue_hours_and_holidays():
    import datetime as dt
    from analyst import hours
    Z = hours.TZ
    assert hours.status(dt.datetime(2026, 12, 11, 12, 0, tzinfo=Z))["open"]
    assert hours.status(dt.datetime(2026, 12, 11, 21, 59, tzinfo=Z))["open"]          # Avanza: 08:15–22:00
    assert not hours.status(dt.datetime(2026, 12, 11, 22, 1, tzinfo=Z))["open"]
    assert not hours.status(dt.datetime(2026, 12, 11, 8, 0, tzinfo=Z))["open"]        # före 08:15
    assert not hours.status(dt.datetime(2026, 12, 12, 12, 0, tzinfo=Z))["open"]       # lördag
    k = hours.status(dt.datetime(2026, 5, 14, 12, 0, tzinfo=Z))                       # Kristi himmelsfärd: USA öppet, certifikaten stängda
    assert not k["open"] and "kristi" in k["reason"].lower() and k["next_open"].startswith("2026-05-15")
    assert dt.date(2026, 6, 19) in hours.holidays(2026)                                # midsommarafton
    assert hours._easter(2026) == dt.date(2026, 4, 5) and hours._easter(2027) == dt.date(2027, 3, 28)


def test_buy_message_warns_when_venue_closed(monkeypatch, tdb):
    from analyst import hours, proposals
    monkeypatch.setattr(hours, "venue_reason", lambda *a, **k: "Stängt (helg) – certifikaten går inte att handla.")
    assert "går inte att handla just nu" in proposals._venue_note("x")
    monkeypatch.setattr(hours, "venue_reason", lambda *a, **k: None)
    assert proposals._venue_note("x") == ""


class _FakeMD:
    def __init__(self, market_open=True, age=60, price=100.0, boom=False):
        self.a = (market_open, age, price, boom)

    def quote(self, aid, force=False, cache_only=False):
        if self.a[3]:
            raise RuntimeError("x")
        return {"price": self.a[2], "freshness": {"market_open": self.a[0], "age_s": self.a[1]}}


def test_tradable_requires_open_venue_open_underlying_and_fresh_quote(tdb):
    import datetime as dt
    from analyst import hours
    Z = hours.TZ
    mid = dt.datetime(2026, 12, 11, 17, 0, tzinfo=Z)       # fredag eftermiddag
    assert hours.tradable(_FakeMD(), "x", now=mid)["ok"]
    assert not hours.tradable(_FakeMD(market_open=False), "x", now=mid)["ok"]            # underliggande stängd
    assert not hours.tradable(_FakeMD(age=3600), "x", now=mid)["ok"]                      # gammal kurs
    assert not hours.tradable(_FakeMD(price=None), "x", now=mid)["ok"]                    # ingen pålitlig kurs
    assert not hours.tradable(_FakeMD(market_open=None), "x", now=mid)["ok"]              # okänt = inte ok
    assert not hours.tradable(_FakeMD(boom=True), "x", now=mid)["ok"]                     # fel vid kontroll = inte ok
    assert not hours.tradable(_FakeMD(), "x", now=dt.datetime(2026, 12, 11, 22, 30, tzinfo=Z))["ok"]   # certifikaten stängda
    assert not hours.tradable(_FakeMD(), "x", now=dt.datetime(2026, 5, 14, 17, 0, tzinfo=Z))["ok"]      # Kristi himmelsfärd
    db.x("INSERT INTO assets(id,name,grp,yahoo,sort) VALUES('ft','FTSE 100','Index','^FTSE',1)")        # Avanza: övriga index 09:00–17:25
    r = hours.tradable(_FakeMD(), "ft", now=dt.datetime(2026, 12, 11, 18, 0, tzinfo=Z))
    assert not r["ok"] and "17:25" in r["reasons"][0]
    assert hours.tradable(_FakeMD(), "ft", now=dt.datetime(2026, 12, 11, 16, 0, tzinfo=Z))["ok"]
    assert not hours.tradable(_FakeMD(), "ft", now=dt.datetime(2026, 12, 11, 8, 30, tzinfo=Z))["ok"]     # före 09:00


def test_tradingview_symbols_cover_whole_watchlist_and_endpoint(tdb):
    import json
    import pathlib
    from analyst import tv
    w = json.loads((pathlib.Path(__file__).resolve().parents[1] / "config.json").read_text(encoding="utf-8"))["watchlist"]
    # 217 av 224 har en symbol som provladdats i webbläsare; sju index finns inte gratis i TradingViews widget (hellre inget diagram än ett trasigt)
    assert sorted(x["id"] for x in w if not tv.symbol(x.get("yahoo"))) == sorted(["xixic", "xatx", "xks11", "xnz50", "xnsei", "xklse", "xmxx"])
    assert tv.symbol("VOLV-B.ST") == "OMXSTO:VOLV_B" and tv.symbol("BRK-B") == "BRK.B" and tv.symbol("^GSPC") == "OANDA:SPX500USD" and tv.symbol("GC=F") == "OANDA:XAUUSD"
    assert not any(v.startswith(("COMEX:", "NYMEX:", "CBOT:", "CME_MINI:", "ICEUS:")) for v in list(tv.FUT.values()) + list(tv.INDEX.values()))   # blockerade i gratisvyn
    assert tv.symbol("???") is None and tv.symbol(None) is None
    u = tv.embed_url("NASDAQ:NDX", "bogus")
    assert u.startswith("https://s.tradingview.com/widgetembed/") and "interval=15" in u and "NASDAQ%3ANDX" in u


def test_scanner_bull_status_three_states(monkeypatch):
    import datetime as dt
    from analyst import hours, scanner
    Z = hours.TZ
    fr_open = {"market_open": True, "age_s": 30}
    real = hours.judge
    for when, expect in ((dt.datetime(2026, 12, 11, 17, 0, tzinfo=Z), "open"),      # fredag eftermiddag: allt öppet
                         (dt.datetime(2026, 12, 11, 22, 30, tzinfo=Z), "venue"),    # kväll: terminerna rör sig, certifikaten stängda
                         (dt.datetime(2026, 12, 12, 12, 0, tzinfo=Z), "venue")):    # lördag med öppen (krypto-lik) marknad
        monkeypatch.setattr(hours, "judge", lambda fr, price, window=(hours.OPEN, hours.CLOSE), now=None, _w=when: real(fr, price, window, _w))
        assert scanner._bull({"freshness": fr_open, "price": 10.0}, "Råvaror", "GC=F") == expect
    monkeypatch.setattr(hours, "judge", real)
    assert scanner._bull(None, "Index") is None
    monkeypatch.setattr(hours, "judge", lambda *a, **k: real(*a[:3], now=dt.datetime(2026, 12, 11, 17, 0, tzinfo=Z)))
    assert scanner._bull({"freshness": {"market_open": False, "age_s": 7200}, "price": 10.0}, "Råvaror", "GC=F") == "closed"


def test_avanza_windows_per_underlying():
    import datetime as dt
    from analyst import hours
    t = lambda h, m: dt.time(h, m)
    assert hours.window_for("Råvaror", "GC=F") == (t(8, 15), t(22, 0))
    assert hours.window_for("USA storbolag", "AAPL") == (t(8, 15), t(22, 0))
    assert hours.window_for("USA storbolag", "BRK-B") == (t(8, 15), t(22, 0))
    assert hours.window_for("Index", "^NDX") == (t(8, 15), t(22, 0))                # amerikanskt index
    assert hours.window_for("Index", "^GDAXI") == (t(9, 0), t(17, 25))              # övriga index: försiktigt
    assert hours.window_for("Sverige storbolag", "VOLV-B.ST") == (t(9, 0), t(17, 25))
    assert hours.window_for("Aktier", "VOLV-B.ST") == (t(9, 0), t(17, 25))


def test_default_profile_never_holds_longer_than_seven_days():
    ov = strategies.PROFILES[strategies.DEFAULT_PROFILE]
    for cls, rows in strategies.CLASS_STRATS.items():
        for key, stop, tgt, hold in rows:
            h = ov[key][2] if key in ov else hold
            assert h <= 7, (cls, key, h)


def _bars(rows):
    return [{"ts": 86400 * (i + 1), "o": o, "h": h, "l": l, "c": c} for i, (o, h, l, c) in enumerate(rows)]


def test_memory_resolve_rules():
    from analyst import memory
    # stop först om både stop och mål ryms samma dag
    r = memory.resolve(_bars([(100, 106, 94, 100)]), 100, 95, 105, 5)
    assert r["state"] == "STOP" and r["exit_price"] == 95 and r["days"] == 1
    # gap över målet fyller vid öppning
    r = memory.resolve(_bars([(101, 102, 100, 101), (108, 109, 107, 108)]), 100, 95, 105, 5)
    assert r["state"] == "MÅL" and r["exit_price"] == 108 and r["days"] == 2
    # tid ut: sista dagens stängning
    r = memory.resolve(_bars([(100, 101, 99, 100.5), (100.5, 101, 99.5, 101)]), 100, 95, 105, 2)
    assert r["state"] == "TID" and r["exit_price"] == 101
    # inte avgjord än
    assert memory.resolve(_bars([(100, 101, 99, 100.5)]), 100, 95, 105, 5) is None
    # produkt med daglig nollställning: -5 % dag nollar x20, x3 tappar 15 %
    lr = memory.lev_returns([-0.05])
    assert lr["20"] == -1.0 and abs(lr["3"] + 0.15) < 1e-9 and abs(lr["1"] + 0.05) < 1e-9
    lo, hi = memory.beta_ci(3, 5)
    assert 0 < lo < 0.6 < hi < 1 and memory.beta_ci(0, 0) is None
    assert (memory.beta_ci(30, 50)[1] - memory.beta_ci(30, 50)[0]) < (memory.beta_ci(3, 5)[1] - memory.beta_ci(3, 5)[0])


def test_memory_persists_resolves_and_learns(tdb):
    from analyst import memory
    db.x("INSERT INTO assets(id,name,grp,sort) VALUES('mx','Memtest','Index',1)")
    sf = {"bar_ts": 1000, "entry": 100.0, "stop": 95.0, "target": 105.0, "hold": 3}
    did = memory.record("mx", "Memtest", sf, "bb_studs", "vecka", 5, 3000.0, {"x": 1})
    assert did and memory.record("mx", "Memtest", sf, "bb_studs", "vecka", 5, 3000.0) is None        # idempotent
    assert memory.resolve_open() == 0                                                                  # inga staplar än
    for i, (o, h, l, c) in enumerate([(100, 101, 99, 100), (100, 106, 99, 105)]):
        db.x("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v) VALUES('mx','1d',?,?,?,?,?,1)", (1000 + 86400 * (i + 1), o, h, l, c))
    assert memory.resolve_open() == 1
    d = db.one("SELECT * FROM decisions WHERE id=?", (did,))
    assert d["state"] == "MÅL" and d["days"] == 2 and d["ret"] == pytest.approx(0.05)
    les = db.q("SELECT * FROM lessons WHERE decision_id=?", (did,))
    assert len(les) == 1 and "MÅL" in les[0]["text"]
    s = memory.summary()
    assert s["total"]["n"] == 1 and s["total"]["goal"] == 1 and s["by"]["profile:vecka"]["n"] == 1 and s["total"]["enough"] is False
    lid = memory.add_lesson("Köp inte före räntebesked", "mx")
    assert lid and memory.search("räntebesked")[0]["source"] == "du"
    with pytest.raises(ValueError):
        memory.add_lesson("   ")
    assert memory.resolve_open() == 0                                                                  # redan avgjord: ingen dubblett


def _synth_bars(n=900, seed=3):
    import numpy as np
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.012, n)))
    o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.002, n))
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.004, n)))
    l = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.004, n)))
    ts = 1_500_000_000 + 86400 * np.arange(n)
    return {"ts": ts, "o": o, "h": h, "l": l, "c": c, "v": np.ones(n)}


def test_memory_features_and_heikin_ashi():
    import numpy as np
    from analyst import memory, strategies
    rows = [{"ts": int(t), "o": float(o), "h": float(h), "l": float(l), "c": float(c)} for t, o, h, l, c in zip(*(_synth_bars()[k] for k in ("ts", "o", "h", "l", "c")))]
    a = strategies.arrays(rows)
    f = memory.features_at(a, strategies._prep(a))
    assert set(f) == set(memory.FEATURES)
    assert 0 <= f["rsi14"] <= 100 and f["bb_pos"] is not None
    ha = memory.heikin_ashi(a)
    assert len(ha["bull"]) == len(a["c"]) and ha["bull"].dtype == bool and ha["nolower"].dtype == bool
    i = len(a["c"]) - 1                                                    # manuell kontroll av sista Heikin Ashi-ljuset
    hc = [(a["o"][j] + a["h"][j] + a["l"][j] + a["c"][j]) / 4 for j in range(i + 1)]
    ho = [(a["o"][0] + a["c"][0]) / 2]
    for j in range(1, i + 1):
        ho.append((ho[-1] + hc[j - 1]) / 2)
    assert bool(ha["bull"][i]) == (hc[i] > ho[i])
    # framtiden får inte läcka: ändra sista stapeln -> funktioner för stapel -2 oförändrade
    rows2 = [dict(r) for r in rows]
    rows2[-1]["c"] *= 1.2
    a2 = strategies.arrays(rows2)
    assert memory.features_at(a, strategies._prep(a), len(rows) - 2) == memory.features_at(a2, strategies._prep(a2), len(rows) - 2)


def _fill_hist(tdb, planted: bool):
    import json
    import numpy as np
    from analyst import memory
    memory.init()
    rng = np.random.default_rng(7)
    rows = []
    for i in range(1500):
        x = float(rng.normal())
        win = (rng.random() < (0.72 if x > 0.43 else 0.5)) if planted else (rng.random() < 0.55)
        ctx = {k: float(rng.normal()) for k in memory.FEATURES}
        ctx["rsi14"] = x
        ts = 1_500_000_000 + 86400 * (i % 900) + i
        rows.append((ts, "a%d" % (i % 20), "A", "bb_studs", "hist:vecka", ts, 100.0, 95.0, 105.0, 5, 1, 0.0, json.dumps(ctx), "MÅL" if win else "STOP", ts + 86400, 105.0 if win else 95.0, 2, 0.05 if win else -0.05, "{}"))
    with db.tx() as c:
        c.executemany("INSERT OR IGNORE INTO decisions(ts,asset_id,name,strategy,profile,bar_ts,entry,stop,target,hold,lev,stake,context,state,exit_ts,exit_price,days,ret,lev_ret) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)


def test_memory_analyze_finds_planted_pattern_but_not_noise(tdb):
    from analyst import memory
    _fill_hist(tdb, planted=True)
    f = {x["feature"]: x for x in memory.analyze()["strategies"]["bb_studs"]["findings"]}
    assert f["rsi14"]["verdict"] == "SAMBAND" and f["rsi14"]["high"]["win"] > f["rsi14"]["low"]["win"] + 0.1
    assert sum(1 for k, v in f.items() if k != "rsi14" and v["verdict"] == "SAMBAND") <= 1          # övriga är brus (högst ett falsklarm)
    # live-sammanfattningen blandas inte med historiken
    assert memory.summary()["total"]["n"] == 0 and memory.recent()["decisions"] == [] and memory.hist_count() == 1500


def test_memory_analyze_pure_noise_gives_no_samband(tdb):
    from analyst import memory
    _fill_hist(tdb, planted=False)
    res = memory.analyze()["strategies"]["bb_studs"]["findings"]
    assert sum(1 for v in res if v["verdict"] == "SAMBAND") == 0


def test_similar_note_silent_without_history(tdb):
    from analyst import memory
    assert memory.similar_note("nope") == ""
    assert memory.hist_count() == 0
