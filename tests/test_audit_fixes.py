"""Regressionstester för fynd i djupgranskningen (robusthet/notiser/data)."""
import time

from analyst import db, marketdata, monitor, notify, proposals
from test_command_center import tdb  # noqa: F401


def test_run_all_isolates_failing_check(tdb, monkeypatch):
    ran = []
    monkeypatch.setattr(monitor, "check_pending", lambda md: (_ for _ in ()).throw(RuntimeError("trasig")))
    for n in ("check_positions", "check_watched", "check_fast_moves", "check_hot", "check_strategy_signals"):
        monkeypatch.setattr(monitor, n, lambda md, n=n: ran.append(n) or 0)
    monkeypatch.setattr(monitor, "check_forward_done", lambda: ran.append("fwd") or 0)
    out = monitor.run_all(None)
    assert out["filled"].startswith("fel") and out["position_events"] == 0 and len(ran) == 6
    assert db.one("SELECT 1 x FROM events WHERE kind='monitor_error'")


def test_critical_alarm_sent_first_and_exempt_from_hourly_cap(tdb, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "hemlig-topic-123456789012345")
    sent = []
    for i in range(15):
        db.event("position_hint", f"tips {i}", "high", dedupe=f"h{i}")
    db.event("stop_hit", "STOP NÅDD: X", "critical", dedupe="s")
    noon = time.time()
    monkeypatch.setattr(notify, "QUIET", (24, 0))
    notify.dispatch(lambda url, data, headers: sent.append(data.decode()), now=noon)
    assert sent[0] == "X"                                          # kritiskt först (rubriken STOP NÅDD står i titeln, inte dubbelt i texten)
    assert len(sent) == 13                                         # 12 vanliga + 1 kritisk


def test_orphan_proposal_does_not_crash(tdb):
    db.x("INSERT INTO proposals(id,asset_id,created_at,strategy,status,score) VALUES('gold-20260101-1','gold',?,?,?,?)", (db.now(), "x", "MÖJLIG ENTRY", 50))
    assert proposals.latest_snap("gold-20260101-1") is None
    assert monitor.check_watched(None) == 0                         # kraschar inte
    assert proposals.cleanup_orphans() == 1
    assert db.one("SELECT 1 x FROM proposals WHERE id='gold-20260101-1'") is None


def test_stale_cache_is_not_market_closed():
    now = 2_000_000_000
    meta = {"reg_start": now - 7 * 86400, "reg_end": now - 7 * 86400 + 30000, "price_ts": now - 7 * 86400}
    f = marketdata.freshness("1d", "yahoo:x", meta, now - 7 * 86400, now - 7 * 86400, False, now=now)
    assert f["state"] == "CACHAD" and "INAKTUELL" in f["label"]
    meta2 = {"reg_start": now - 20 * 3600, "reg_end": now - 14 * 3600, "price_ts": now - 14 * 3600}
    assert marketdata.freshness("1d", "yahoo:x", meta2, now - 14 * 3600, now - 100, False, now=now)["state"] == "STÄNGD"


def test_stake_rounds_down_and_respects_exposure(tdb):
    from analyst import risk
    prof = {"max_leveraged_exposure": 50000}
    s = risk.stake_for(1000, 4.8, 3, {"max_leveraged_exposure": 10**9})                  # 20 833 kr -> avrundas NEDÅT
    assert s == 20250 and s * 4.8 / 100 + 2 * s * 0.069 / 100 <= 1000            # courtage köp+sälj ingår i förlusten
    assert risk.stake_for(1000, 1.0, 3, prof) <= 50000 / 3  # exponeringstak
    for _ in range(200):                                     # en rimlig insats ska alltid passera gate
        import random
        loss = random.uniform(2, 40)
        st = risk.stake_for(1000, loss, 3, {"max_leveraged_exposure": 10**9})
        assert st * loss / 100 <= 1000 + 1e-9


def test_stale_data_gives_no_signal(tdb):
    from analyst import strategies
    now = int(time.time())
    for i in range(3):
        db.x("INSERT OR REPLACE INTO bars(asset_id,tf,ts,o,h,l,c) VALUES('gold','1d',?,1,1,1,1)", (now - 30 * 86400 + i * 86400,))
    assert strategies.signal_for("gold") is None


def test_bars_dedupe_across_sources_and_sanity(tdb):
    import pandas as pd
    day = 1_700_000_000 // 86400 * 86400
    def frame(off, close):
        return pd.DataFrame({"ts": [day + off, day + 86400 + off], "o": [close, close], "h": [close + 1, close + 1], "l": [close - 1, close - 1], "c": [close, close], "v": [0, 0]})
    marketdata._store("gold", "1d", frame(14 * 3600 + 1800, 100.0), {}, "yahoo:GC=F")       # öppningstid
    marketdata._store("gold", "1d", frame(0, 101.0), {}, "stooq:xauusd")                      # 00:00 UTC
    rows = db.q("SELECT ts,c FROM bars WHERE asset_id='gold' AND tf='1d' ORDER BY ts")
    assert len(rows) == 2 and all(r["c"] == 101.0 for r in rows)                            # en rad per dag
    bad = pd.DataFrame({"ts": [day + 5 * 86400, day + 6 * 86400, day + 7 * 86400], "o": [1, 1, 1], "h": [2, 0.5, 2], "l": [1, 1, 1], "c": [1.5, 0.7, 0], "v": [0, 0, 0]})
    marketdata._store("gold", "1d", bad, {}, "x")
    assert len(db.q("SELECT 1 FROM bars WHERE asset_id='gold' AND tf='1d'")) == 3           # bara rad 1 av de tre nya var giltig
    c = db.conn()
    c.execute("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES('gold','1d',?,1,2,1,1.5,0,'old',1)", (day + 3600,))
    assert db.dedupe_daily_bars(c) == 1


def test_real_trades_atomic_validated_and_deletable(tdb):
    import pytest
    from analyst import positions
    from test_command_center import FakeMD
    md = FakeMD()
    now = int(time.time())
    base = {"side": "buy", "asset_id": "gold", "qty": 10, "price": 100, "instrument_name": "X"}
    n0 = len(db.q("SELECT 1 FROM positions"))
    for bad in ({"instrument_id": 9999, "instrument_name": None}, {"plan": {"entry": 100, "stop": 0, "t1": 110}}, {"plan": {"entry": 100, "stop": 101, "t1": 110}}, {"direction": 2}, {"ts": 5}):
        with pytest.raises(ValueError):
            positions.register_real(md, {**base, "ts": now - 60, **bad})
    assert len(db.q("SELECT 1 FROM positions")) == n0                       # inget halvt skapat
    v = positions.register_real(md, {**base, "ts": now - 600})
    pid = v["id"]
    with pytest.raises(ValueError):                                         # sälj med tidpunkt FÖRE köpet => ingen fantomvinst
        positions.register_real(md, {**base, "side": "sell", "qty": 10, "price": 90, "ts": now - 3 * 86400})
    positions.register_real(md, {**base, "side": "sell", "qty": 4, "price": 110, "ts": now - 300})
    t = db.q("SELECT id,side FROM trades WHERE position_id=? ORDER BY id", (pid,))
    with pytest.raises(ValueError):                                         # köpet kan inte tas bort medan en säljning bygger på det
        positions.delete_real_trade(md, t[0]["id"])
    positions.delete_real_trade(md, t[1]["id"])
    assert positions._calc(pid)["open_qty"] == 10
    r = positions.delete_real_trade(md, t[0]["id"])
    assert r["position_removed"] and db.one("SELECT 1 x FROM positions WHERE id=?", (pid,)) is None


def test_expanding_qualification_has_no_lookahead():
    """En tillgång kvalificerar sig på dag e bara med affärer som avslutats före e: ändrar vi framtiden får historiken inte ändras."""
    import numpy as np
    from analyst import forward, strategies
    from test_strategies import series
    a = series(900, 5, jump=True)
    cfg = {"spread_pct": 0.05, "slippage_pct": 0.03, "lev_spread_pct": 0.3, "financing_rate_pct": 4.0, "product_fee_pct": 0.5}
    alt = {"strategy": "brytning20", "stop_atr": 1.5, "target_atr": 2.0, "hold": 10}
    keep = list(range(300, 880, 6))
    arr = strategies.arrays([{"ts": int(a["ts"][i]), "o": a["o"][i], "h": a["h"][i], "l": a["l"][i], "c": a["c"][i]} for i in range(len(a["c"]))])
    q_full = forward._qualified(arr, keep, alt, cfg)
    cut = 700
    arr2 = strategies.arrays([{"ts": int(a["ts"][i]), "o": a["o"][i], "h": a["h"][i], "l": a["l"][i], "c": a["c"][i] * (0.5 if i > cut else 1.0)} for i in range(len(a["c"]))])
    q_alt = forward._qualified(arr2, keep, alt, cfg)
    ok = [j for j, e in enumerate(keep) if e <= cut - 1]
    assert [bool(q_full[j]) for j in ok] == [bool(q_alt[j]) for j in ok]
    assert q_full.dtype == bool and not q_full[:2].any()                      # för få tidigare affärer i början ⇒ inte kvalificerad


def test_dumps_never_emits_invalid_json():
    import json
    import numpy as np
    from analyst import db
    for o in ({"a": float("nan")}, {"a": np.float64("nan"), "b": [float("inf"), np.float64(1.5)]}, {"x": {"y": (np.nan, 1)}}, np.array([1.0, np.nan])):
        t = db.dumps(o)
        assert "NaN" not in t and "Infinity" not in t
        json.loads(t)                                                           # strikt parsning (null i stället för NaN)
    assert json.loads(db.dumps({"a": 1.25}))["a"] == 1.25


def test_stale_jobs_detected():
    import time
    from analyst import server
    now = time.time()
    server.JOB_EVERY.clear(); server.STATE["workers"].clear(); server.STATE["running"] = {}
    server.JOB_EVERY.update({"monitor": 30, "forward": 3300})
    server.STATE["workers"]["monitor"] = {"ok": True, "at": int(now - 60)}
    server.STATE["workers"]["forward"] = {"ok": True, "at": int(now - 3600)}
    assert server.stale_jobs(now) == []
    server.STATE["workers"]["monitor"]["at"] = int(now - 3000)                       # 50 min utan körning
    assert server.stale_jobs(now) == ["monitor"]
    server.STATE["workers"]["monitor"]["at"] = int(now)
    server.STATE["running"]["forward"] = now - 1500                                  # tung värmning: 25 min är ok för forward
    assert server.stale_jobs(now) == []
    server.STATE["running"]["monitor"] = now - 1500                                  # men hänger bevakningen i 25 min är det fel
    assert server.stale_jobs(now) == ["monitor"]
    server.STATE["running"].pop("monitor")
    server.STATE["running"]["forward"] = now - 3900
    assert server.stale_jobs(now) == ["forward"]
    server.JOB_EVERY.clear(); server.STATE["workers"].clear(); server.STATE["running"] = {}


def test_export_backup_contains_user_data_and_is_valid_json(tmp_path, monkeypatch):
    from test_improvements import _client
    from analyst import positions, db
    from test_command_center import FakeMD
    server, c = _client(tmp_path, monkeypatch)
    with c:
        db.init() if hasattr(db, "init") else None
        positions.register_real(FakeMD(), {"side": "buy", "asset_id": "gold", "qty": 5, "price": 100, "instrument_name": "BULL GULD X3"})
        r = c.get("/api/export", cookies={"cc_token": server.token()}, headers={"X-Requested-With": "cc"})
        assert r.status_code == 200, r.text[:200]
        j = r.json()
        assert j["tables"]["trades"] and "attachment" in r.headers["content-disposition"]


def test_prune_removes_old_rows_only(tdb):
    import time
    from analyst import db
    old, new = int(time.time()) - 400 * 86400, int(time.time()) - 86400
    for ts in (old, new):
        db.x("INSERT INTO events(ts,kind,severity,message,dedupe) VALUES(?,?,?,?,?)", (ts, "k", "info", "m", f"d{ts}"))
        db.x("INSERT INTO chat(ts,role,content) VALUES(?,?,?)", (ts, "user", "hej"))
    out = db.prune()
    assert out["events"] == 1 and out["chat"] == 1
    assert db.one("SELECT COUNT(*) n FROM events")["n"] == 1


def test_bad_symbol_is_paused_without_blocking_provider(monkeypatch):
    import json, urllib.error
    from analyst import marketdata as m
    m.SYM_FAIL.clear(); m.HEALTH.ok("yahoo")
    calls = {"n": 0}
    def boom(url, timeout=15):
        calls["n"] += 1
        return json.dumps({"chart": {"result": None}}).encode()
    monkeypatch.setattr(m, "_http", boom)
    for _ in range(3):
        try:
            m.fetch_yahoo("XYZ.BAD", "1d")
        except RuntimeError:
            pass
    assert calls["n"] == 1                                       # pausad efter första felet – inga fler anrop
    assert not m.HEALTH.blocked("yahoo")                         # och hela leverantören blockeras inte
    m.SYM_FAIL.clear()


def test_query_params_reject_nan_and_zero(tmp_path, monkeypatch):
    from test_improvements import _client
    server, c = _client(tmp_path, monkeypatch)
    with c:
        h = {"X-Requested-With": "cc"}
        ck = {"cc_token": server.token()}
        for url in ("/api/risk/gate?mode=paper&asset_id=gold&stake=nan", "/api/risk/gate?mode=paper&asset_id=gold&stake=0", "/api/asset/gold/playbook?stake=0",
                    "/api/asset/gold/playbook?stake=inf", "/api/history?lev=0"):
            r = c.get(url, cookies=ck, headers=h)
            assert r.status_code == 422, (url, r.status_code)
        assert c.post("/api/logout", cookies=ck, headers=h).status_code == 204


def test_default_deny_and_headers_on_early_responses(tmp_path, monkeypatch):
    from test_improvements import _client
    server, c = _client(tmp_path, monkeypatch)
    with c:
        for url, code in (("/healthz", 200), ("/anything", 401), ("/api/overview", 401), ("/static/app.js", 200)):
            r = c.get(url)
            assert r.status_code == code, (url, r.status_code)
            assert r.headers.get("x-content-type-options") == "nosniff" and r.headers.get("x-frame-options") == "DENY" and "frame-ancestors" in r.headers.get("content-security-policy", ""), url
        big = c.post("/api/assets", cookies={"cc_token": server.token()}, headers={"X-Requested-With": "cc"}, json={"id": "abc", "name": "x" * 500, "yahoo": "AAPL"})
        assert big.status_code == 422


def test_replay_order_robustness(tdb, monkeypatch):
    """Turordnings-kontrollen kör samma affärer med slumpad prioritet och ger ett spann."""
    import time
    import numpy as np
    from analyst import forward
    base = int(time.time()) - 400 * 86400
    rng = np.random.default_rng(1)
    fake = [{"signal_ts": base + (i // 3) * 86400 * 2, "exit_ts": base + (i // 3) * 86400 * 2 + 5 * 86400, "state": "stängd", "reason": "mål", "bars": 5, "hold": 5, "cls": "index", "asset_id": f"a{i}", "name": f"A{i}",
             "strategy_name": "s", "strategy": "s", "atr_pct": float(rng.uniform(0.5, 3)), "stop_atr": 2.0, "target_atr": 3.0, "entry": 100.0, "exit_px": 101.0,
             "ret": {1: 0.01, 2: 0.02, 3: 0.03, 5: 0.05, 10: 0.1}} for i in range(90)]
    monkeypatch.setattr(forward, "_trades_cached", lambda days, profile=None, selection="expanding", **k: fake)
    r = forward.replay(0, days=4000)
    assert r["order_mc"] and r["order_mc"]["runs"] == 24 and r["order_mc"]["p05"] <= r["order_mc"]["median"] <= r["order_mc"]["p95"]
    r2 = forward.replay(0, days=4000, _seed=3, _cmp=False)
    assert r2["order_mc"] is None and r2["kpi"]["taken"] > 0


def test_buy_queue_passes_plain_values_not_query_defaults(tdb, monkeypatch):
    """Regression: buy_queue anropade asset_playbook(aid) utan argument, så FastAPI:s Query(...)-objekt blev standardvärden och varje kandidat föll bort."""
    from analyst import server, strategies
    seen = {}
    def fake_pb(aid, lev=None, stake=None, goal=None):
        seen[aid] = (lev, stake, goal)
        assert not hasattr(lev, "default") and not hasattr(stake, "default")
        return {"sizing": {"stake": 4000.0, "risk_kr": 500.0}, "lev": 2, "stop_product_pct": 8.0}
    monkeypatch.setattr(server, "asset_playbook", fake_pb)
    monkeypatch.setattr(strategies, "signal_for", lambda aid: {"fires": True, "atr": 2.0, "entry": 100.0})
    out = server.buy_queue("a,b,c,d")
    assert [o["asset_id"] for o in out] == ["a", "b", "c", "d"] and set(seen) == {"a", "b", "c", "d"}
    assert all(isinstance(v[1], float) for v in seen.values())


def test_critical_alarm_is_never_given_up_while_channel_is_down(tdb, monkeypatch):
    """Regression: STOP-larmet gavs upp efter 8 försök (~4 min) och skickades aldrig när kanalen kom tillbaka."""
    from analyst import notify
    monkeypatch.setattr(notify, "channels", lambda: ["ntfy"])
    eid = db.event("stop_hit", "STOP NÅDD: X", "critical", dedupe="crit1")
    t0 = time.time()
    down = lambda *a, **k: [{"channel": "ntfy", "ok": False, "info": "nere"}]
    monkeypatch.setattr(notify, "send", down)
    for i in range(40):                                               # 40 försök över ~20 min med kanalen nere
        notify.dispatch(now=t0 + i * 30)
    assert db.one("SELECT notified FROM events WHERE id=?", (eid,))["notified"] == 0
    tries = db.one("SELECT COUNT(DISTINCT ts) n FROM notify_log WHERE event_id=?", (eid,))["n"]
    assert 3 <= tries < 20                                            # backoff, inte hamring
    monkeypatch.setattr(notify, "send", lambda *a, **k: [{"channel": "ntfy", "ok": True, "info": "ok"}])
    notify.dispatch(now=t0 + 40 * 30 + 700)
    assert db.one("SELECT notified FROM events WHERE id=?", (eid,))["notified"] == 1


def test_weekly_stats_ignores_trades_closed_in_the_running_week():
    """Regression: affärer avslutade denna vecka klämdes in i sista färdiga veckan och gav falskt dålig 'sämsta vecka'."""
    from analyst import forward
    mon = ((1_700_000_000 + 3 * 86400) // (7 * 86400)) * (7 * 86400) - 3 * 86400
    now = mon + 16 * 86400 + 3600                                         # onsdag i vecka 2: vecka 0 och 1 klara, vecka 2 pågår
    closed = [{"exit_ts": mon + 86400, "pnl": 100.0}, {"exit_ts": mon + 8 * 86400, "pnl": 50.0}, {"exit_ts": mon + 16 * 86400, "pnl": -1000.0}]
    w = forward.weekly_stats(closed, mon, now=now)
    assert w["weeks"] == 2 and w["worst"] == 50.0 and abs(w["avg"] - 75.0) < 1e-9


def test_sane_rows_widens_slightly_outside_close_but_rejects_garbage():
    import pandas as pd
    df = pd.DataFrame({"ts": [1, 2, 3, 4, 5], "o": [100, 100, 100, 100, 100], "h": [101, 101, 101, 101, 90], "l": [99, 99, 99, 99, 95], "c": [103, 100, 150, 100, 92], "v": [0] * 5})
    d, rej = marketdata.sane_rows(df)
    assert rej == 2 and list(d.ts) == [1, 2, 4]                           # c 150 (långt utanför) och h<l kastas, c 103 vid h 101 behålls
    assert d.iloc[0].h == 103 and d.iloc[0].l == 99


def test_cached_edge_survives_restart_via_saved_rows(tdb):
    import time
    from analyst import forward, strategies
    forward._ECACHE.clear()
    assert forward.cached_edge("index", "Månadsskifte") is None
    db.set_setting("edge_cache", {"profile": strategies.profile_name(), "ts": int(time.time()), "rows": [
        {"cls": "index", "name": "Månadsskifte", "excess": 0.002, "excess_ci": [-0.0004, 0.0045], "p": 0.047, "n": 100, "control": 0.001, "holm": False}]})
    e = forward.cached_edge("index", "Månadsskifte")
    assert e and e["ci"][0] < 0 and e["n"] == 100


def test_deleting_only_trade_restores_proposal_to_watching(tdb):
    from test_command_center import FakeMD
    from analyst import positions
    md = FakeMD()
    db.x("INSERT INTO proposals(id,asset_id,created_at,user_state) VALUES('p9','gold',1,'BEVAKAS')")
    v = positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 10, "price": 100, "instrument_name": "X", "proposal_id": "p9", "ts": int(time.time()) - 60})
    assert db.one("SELECT user_state s FROM proposals WHERE id='p9'")["s"] == "VERKLIG"
    tid = db.q("SELECT id FROM trades WHERE position_id=?", (v["id"],))[0]["id"]
    positions.delete_real_trade(md, tid)
    assert db.one("SELECT user_state s FROM proposals WHERE id='p9'")["s"] == "BEVAKAS"


def test_month_turn_flag_survives_dst_gap_after_holiday():
    """NZ: sista dagen i mars 2018 följdes av stapel efter påsk 5,04 dagar senare (sommartidsskifte); ska ändå flaggas som månadsskifte."""
    import numpy as np
    from analyst import strategies
    d = lambda s: int(np.datetime64(s).astype("datetime64[s]").astype(np.int64))
    ts = [d("2018-03-27T21:00"), d("2018-03-28T21:00"), d("2018-03-29T21:00"), d("2018-04-03T22:00"), d("2018-04-04T22:00")]   # NZ-stapel 21:00 UTC, efter DST-byte 22:00
    a = {"ts": np.array(ts, dtype=np.int64)}
    tom = strategies._cal(a)["tom"]
    assert list(tom[:4]) == [False, False, True, False]


def test_prune_keeps_latest_manual_quote_per_instrument(tdb):
    import time
    old = int(time.time()) - 100 * 86400
    db.x("INSERT INTO instrument_quotes(instrument_id,price,ts,source) VALUES(1,10,?,'m')", (old - 1000,))
    db.x("INSERT INTO instrument_quotes(instrument_id,price,ts,source) VALUES(1,11,?,'m')", (old,))
    db.x("INSERT INTO instrument_quotes(instrument_id,price,ts,source) VALUES(2,5,?,'m')", (old,))
    db.prune()
    rows = db.q("SELECT instrument_id,price FROM instrument_quotes ORDER BY instrument_id")
    assert [(r["instrument_id"], r["price"]) for r in rows] == [(1, 11.0), (2, 5.0)]


def test_money_review_fixes(tdb):
    import pytest
    """Fynd från penge-granskningen: fantomvinst vid radering, dubbla öppna positioner, negativ hävstång, BEAR+plan, mini-hävstång, dubbel position i samma tillgång."""
    from test_command_center import FakeMD
    from analyst import positions, risk
    md = FakeMD(price=100.0)
    now = int(time.time()); T = now - 600
    base = {"asset_id": "gold", "instrument_name": "BULL GULD X3", "instrument_type": "daily_leveraged", "leverage": 3}
    # 5: fantomvinst vid radering av felaktigt köp när omregistrerat köp har samma tidpunkt som säljet
    v = positions.register_real(md, {**base, "side": "buy", "qty": 10, "price": 100, "ts": T - 3600})
    pid = v["id"]
    positions.register_real(md, {**base, "side": "sell", "qty": 5, "price": 100, "ts": T})
    positions.register_real(md, {**base, "side": "buy", "qty": 10, "price": 100, "ts": T})
    first = db.q("SELECT id FROM trades WHERE position_id=? ORDER BY id", (pid,))[0]["id"]
    positions.delete_real_trade(md, first)
    c = positions._calc(pid)
    assert abs(c["realized"]) < 1e-9 and abs(c["open_qty"] - 5) < 1e-9
    # 7: negativ/orimlig hävstång avvisas
    for bad in (-5, 0, 500):
        with pytest.raises(ValueError):
            positions.register_real(md, {**base, "asset_id": "silver", "side": "buy", "qty": 1, "price": 1, "leverage": bad, "ts": T})
    # BEAR + köpplan avvisas
    with pytest.raises(ValueError):
        positions.register_real(md, {**base, "side": "buy", "qty": 1, "price": 10, "direction": -1, "plan": {"entry": 100, "stop": 95, "t1": 110}, "ts": T})
    # 1: mini-future får hävstång ur finansieringsnivån (kurs 100, nivå 95 => x20)
    m = positions.register_real(md, {"asset_id": "gold", "instrument_name": "MINI L GULD", "instrument_type": "mini", "financing_level": 95, "knockout_level": 95.5, "side": "buy", "qty": 10, "price": 50, "ts": T, "underlying_price": 100})
    assert m["instrument"]["leverage"] >= 19.9
    # 10: dubbel position i samma tillgång blockeras av grinden
    assert any("redan en öppen position" in b for b in risk.gate("real", "gold", 1000, 2, 5)["blocks"])


def test_monitor_blind_stop_no_plan_and_no_duplicate_hint_push(tdb):
    from test_command_center import FakeMD
    from analyst import positions, monitor
    md = FakeMD(price=100.0)
    positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 10, "price": 50, "instrument_name": "BULL GOLD X3", "instrument_type": "daily_leveraged", "leverage": 3,
                                 "plan": {"entry": 100, "stop": 95, "t1": 110, "hold_days": 10}, "ts": int(time.time()) - 60})
    md.price = 94.0
    monitor.check_positions(md)
    sev = [(r["kind"], r["severity"]) for r in db.q("SELECT kind,severity FROM events WHERE kind IN ('stop_hit','position_hint')")]
    assert ("stop_hit", "critical") in sev and not any(k == "position_hint" and s in ("critical", "high") for k, s in sev)      # inget dubblettlarm
    # position utan plan: appen säger det rakt ut
    md2 = FakeMD(price=100.0)
    positions.register_real(md2, {"side": "buy", "asset_id": "silver", "qty": 1, "price": 10, "instrument_name": "X", "ts": int(time.time()) - 60})
    monitor.check_positions(md2)
    assert db.one("SELECT 1 x FROM events WHERE kind='no_plan'")


def test_stop_hint_still_pushed_when_price_is_cached_and_bear_can_be_sold(tdb):
    """Regression omgång 2: tipset 'under stop' filtrerades bort även när stop_hit inte kunde larma (cachad kurs); BEAR-positioner gick inte att sälja."""
    import pytest
    from test_command_center import FakeMD
    from analyst import positions, monitor
    class Cached(FakeMD):
        def quote(self, aid, force=False, cache_only=False):
            q = super().quote(aid, force, cache_only)
            q["freshness"] = {**q["freshness"], "state": "CACHAD", "age_s": 600, "label": "CACHAD"}
            return q
    md = Cached(price=100.0)
    positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 10, "price": 50, "instrument_name": "BULL GOLD X3", "instrument_type": "daily_leveraged", "leverage": 3,
                                 "plan": {"entry": 100, "stop": 95, "t1": 110, "hold_days": 10}, "ts": int(time.time()) - 60})
    md.price = 90.0
    monitor.check_positions(md)
    assert db.one("SELECT 1 x FROM events WHERE kind='position_hint' AND severity='critical'")          # larmet finns kvar även om stop_hit är spärrat
    assert not db.one("SELECT 1 x FROM events WHERE kind='stop_hit'")
    # BEAR: registrera utan plan, sälj med proposal_id/instrument_id ska gå
    md2 = FakeMD(price=100.0)
    v = positions.register_real(md2, {"side": "buy", "asset_id": "silver", "qty": 10, "price": 20, "instrument_name": "BEAR SILVER X2", "instrument_type": "daily_leveraged", "direction": -1, "leverage": 2, "ts": int(time.time()) - 600})
    positions.register_real(md2, {"side": "sell", "asset_id": "silver", "qty": 10, "price": 21, "instrument_id": v["instrument"]["id"], "direction": -1, "ts": int(time.time()) - 60, "proposal_id": None})
    assert positions._calc(v["id"])["open_qty"] == 0


def test_valid_token_never_locked_out_and_bad_input_is_400(tmp_path, monkeypatch):
    """Säkerhetsgranskning 2: främlingar ska inte kunna låsa ut ägaren; ogiltig indata ger 400, inte 500."""
    from test_improvements import _client
    server, c = _client(tmp_path, monkeypatch)
    with c:
        server.FAILS.clear()
        for i in range(45):                                       # fyll den globala räknaren med felaktiga försök
            c.get(f"/?token=BAD{i}", follow_redirects=False)
        bad = c.get("/?token=BADX", follow_redirects=False)
        assert bad.status_code == 429                              # felaktiga försök spärras
        ok = c.get(f"/?token={server.token()}", follow_redirects=False)
        assert ok.status_code == 303                               # men rätt token släpps alltid in
        server.FAILS.clear()
        h, ck = {"X-Requested-With": "cc"}, {"cc_token": server.token()}
        assert c.get("/api/forward/replay?since=abc", cookies=ck, headers=h).status_code == 400
        r = c.post("/api/capital", cookies=ck, headers=h, json={"capital": "notnum"})
        assert r.status_code == 400 and "could not convert" not in r.text


def test_weekly_stats_has_bootstrap_ci_that_contains_the_mean():
    from analyst import forward
    mon = 4 * 86400 + 2 * 7 * 86400 * 52                      # en måndag
    closed = [{"exit_ts": mon + w * 7 * 86400 + 86400, "pnl": (100.0 if w % 3 else -80.0)} for w in range(60)]
    w = forward.weekly_stats(closed, mon, now=mon + 62 * 7 * 86400)
    lo, hi = w["avg_ci"]
    assert lo < w["avg"] < hi


def test_sane_rows_validates_open_and_spikes():
    import pandas as pd
    df = pd.DataFrame({"ts": [1, 2, 3, 4, 5], "o": [100.0, 0.0, 5000.0, 100.0, 100.0], "h": [101.0, 101.0, 101.0, 101.0, 1000.0],
                       "l": [99.0, 99.0, 99.0, 1.0, 99.0], "c": [100.0, 100.0, 100.0, 100.0, 100.0], "v": 0.0})
    d, rej = marketdata.sane_rows(df)
    assert rej == 2                                              # låg-spik (l=1) och hög-spik (h=1000) kastas
    assert list(d.ts) == [1, 2, 3]
    assert d.o.isna().iloc[1] and d.o.iloc[2] == 101.0           # o=0 → saknad (ersätts av stängningen), o=5000 kläms in i spannet


def test_store_deletes_previously_stored_bad_row_and_purge(tdb):
    import pandas as pd
    now = int(time.time())
    bad = (("zz", "1d", 1000, 8.05, 8.05, 8.05, 24.1, 0.0, "t", now),)
    with db.tx() as c:
        c.executemany("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES(?,?,?,?,?,?,?,?,?,?)", bad)
    marketdata._store("zz", "1d", pd.DataFrame({"ts": [1000], "o": [8.05], "h": [8.05], "l": [8.05], "c": [24.1], "v": [0.0]}), {}, "t")
    assert db.one("SELECT count(*) n FROM bars WHERE asset_id='zz'")["n"] == 0
    with db.tx() as c:
        c.executemany("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (("zz", "1d", 1000, 8.05, 8.05, 8.05, 24.1, 0.0, "t", now), ("zz", "1d", 2000, 0.0, 101.0, 99.0, 100.0, 0.0, "t", now), ("zz", "1d", 3000, 100.0, 101.0, 99.0, 100.0, 0.0, "t", now)))
    assert marketdata.purge_insane() == 1
    rows = db.q("SELECT ts,o FROM bars WHERE asset_id='zz' ORDER BY ts")
    assert [r["ts"] for r in rows] == [2000, 3000] and rows[0]["o"] == 100.0


def test_split_suspect_flags_stop_far_above_prev_close():
    assert monitor.split_suspect(9.0, 0.0, stop=85.0)           # 1:10-split: kursen 9, justerad gårdagskurs 9, gammalt stop 85
    assert not monitor.split_suspect(92.0, -3.0, stop=90.0)     # vanligt stop strax under
    assert not monitor.split_suspect(80.0, -20.0, stop=90.0)    # gap ner (prev 100) – stoppet ligger under gårdagens kurs
    assert monitor.split_suspect(200.0, 0.0, target=20.0)       # omvänd split: målet långt under kursen
    assert not monitor.split_suspect(None, 0.0, stop=1.0)


def test_quote_prev_close_is_last_day_before_session(tdb):
    """Dagsstapeln hämtad före stängning (c=103) får inte bli 'förra stängningen' när dagen är slut."""
    import json
    now = int(time.time())
    rs, re_ = now - 3600 * 10, now - 3600
    meta = json.dumps({"reg_start": rs, "reg_end": re_, "price": 105.0, "price_ts": now - 3700})
    with db.tx() as c:
        c.executemany("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      [("gold", "1d", rs - 86400, 99, 101, 98, 100.0, 0, "t", now), ("gold", "1d", rs, 100, 106, 99, 103.0, 0, "t", now - 3600 * 2)])
        c.execute("INSERT OR REPLACE INTO feed_meta(asset_id,tf,json,fetched_at,source) VALUES('gold','1d',?,?,'t')", (meta, now))
    q = marketdata.MarketData().quote("gold", cache_only=True)
    assert q["prev_close"] == 100.0 and abs(q["change_pct"] - 5.0) < 1e-6
