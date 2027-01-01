"""Tester: strategibiblioteket (inga framåtblickar, rätt signal), urval mot slumpkontroll, live-signal, notis."""
import numpy as np
import pytest

from analyst import config, db, monitor, playbook, strategies
from test_command_center import tdb  # noqa: F401


@pytest.fixture(autouse=True)
def _old_data_ok(monkeypatch):
    """Testserier har gamla datum – åldersgränsen för live-signaler stängs av här (testas separat)."""
    from analyst import strategies as _s
    monkeypatch.setattr(_s, "MAX_SIGNAL_AGE_DAYS", 10**6)



def series(n=500, seed=1, jump=False):
    rng = np.random.default_rng(seed)
    r = rng.normal(0.0003, 0.01, n)
    c = 100 * np.cumprod(1 + r)
    if jump:
        c[-1] = c[-25:-1].max() * 1.03                       # stänger klart över 20-dagarshögsta
    o = np.r_[c[0], c[:-1]]
    h, l = np.maximum(o, c) * 1.003, np.minimum(o, c) * 0.997
    ts = 1_500_000_000 + np.arange(n) * 86400
    prev = np.r_[c[0], c[:-1]]
    tr = np.maximum.reduce([h - l, abs(h - prev), abs(l - prev)])
    import pandas as pd
    return {"o": o, "h": h, "l": l, "c": c, "ts": ts.astype(np.int64), "atr": pd.Series(tr).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean().values,
            "sma200": pd.Series(c).rolling(200).mean().values, "r": np.r_[0.0, c[1:] / c[:-1] - 1]}


def test_no_strategy_looks_into_the_future():
    a = series(600, 3)
    full = {k: np.asarray(s["fn"](dict(a), strategies._prep(dict(a))), bool) for k, s in strategies.STRATS.items()}
    cut = 450
    b = {k: v[:cut] for k, v in a.items() if k in ("o", "h", "l", "c", "ts", "atr", "sma200")}
    for k, s in strategies.STRATS.items():
        part = np.asarray(s["fn"](b, strategies._prep(dict(b))), bool)
        assert (part == full[k][:cut]).all(), f"{k} ändrar gårdagens signal när framtiden läggs till"


def test_breakout_fires_only_on_a_real_new_high_and_not_when_falling():
    a = series(500, 2, jump=True)
    sig = strategies.STRATS["brytning20"]["fn"](a, strategies._prep(a))
    assert sig[-1]
    p = strategies._prep(a)
    assert a["c"][-1] > p["hh20"][-1]
    d = series(500, 2)
    d["c"][-1] = d["c"][-25:-1].min() * 0.95                  # faller under allt => aldrig köp
    d = {**d}
    d.pop("_p", None)
    assert not strategies.STRATS["brytning20"]["fn"](d, strategies._prep(d))[-1]


def test_selection_compares_to_random_entries_and_reports_oos(tdb):
    cfg = config.load_config()["paper"]
    a = series(2500, 5)
    ev = strategies.evaluate_asset(a, cfg)
    assert ("_kontroll", 0) in ev["stats"] and any(k != "_kontroll" for k, _ in ev["stats"])
    pk = strategies.pick_asset(ev)
    assert pk["strategy"] in strategies.STRATS and pk["is"]["n"] >= strategies.MIN_IS_N and "excess" in pk["oos"]
    # validerad kräver plus i BÅDE urval och test
    if pk["validated"]:
        assert pk["is"]["t"] >= strategies.IS_T_MIN and pk["oos"]["mean"] > 0 and pk["oos"]["excess"] > 0


def test_random_walk_selection_has_no_real_edge():
    """Ren slump: 'bästa strategin' ska i snitt inte slå kontrollen i testet (annars läcker framtid eller urvalet är fel)."""
    cfg = config.load_config()["paper"]
    ex = []
    for seed in range(8):
        pk = strategies.pick_asset(strategies.evaluate_asset(series(3000, 100 + seed), cfg))
        if pk.get("oos", {}).get("excess") is not None:
            ex.append(pk["oos"]["excess"])
    assert len(ex) >= 6 and abs(np.mean(ex)) < 0.01             # < 1 % per affär i snitt; ingen systematisk fördel


def _seed(aid, a):
    db.x("INSERT INTO assets(id,name,grp,sort) VALUES(?,?,?,1)", (aid, "Testguld", "Råvaror"))
    for i in range(len(a["c"])):
        db.x("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v) VALUES(?,'1d',?,?,?,?,?,1000)", (aid, int(a["ts"][i]), a["o"][i], a["h"][i], a["l"][i], a["c"][i]))


PK = {"validated": True, "strategy": "brytning20", "stop_atr": 1.5, "target_atr": 2.0, "hold": 10, "name": "Testguld", "cls": "råvaror",
      "is": {"n": 50, "mean": 0.01, "win": 0.5, "t": 2.5}, "oos": {"n": 20, "mean": 0.004, "win": 0.5, "excess": 0.002}}


def test_live_signal_plan_and_push_with_product_name(tdb, monkeypatch):
    db.set_setting("focus_mode", "alla")                                   # testar reglerna för alla tillgångar, inte Nasdaq-filtret
    from analyst import hours
    monkeypatch.setattr(hours, "tradable", lambda *a, **k: {"ok": True, "reasons": [], "underlying_open": True})
    _seed("gx", series(500, 2, jump=True))
    strategies._CACHE["v"] = {"per_asset": {"gx": PK}, "selection_test": {"n": 217, "picked_oos_excess_mean": 0.0001}}
    sf = strategies.signal_for("gx")
    assert sf["fires"] and sf["stop"] < sf["entry"] < sf["target"] and sf["hold"] == 10
    assert sf["stop"] == pytest.approx(sf["entry"] - 1.5 * sf["atr"]) and sf["target"] == pytest.approx(sf["entry"] + 2.0 * sf["atr"])
    ok = hours.tradable
    monkeypatch.setattr(hours, "tradable", lambda *a, **k: {"ok": False, "reasons": ["Stängt"], "underlying_open": False})
    assert monitor.check_strategy_signals(None) == 0 and not db.one("SELECT 1 x FROM events WHERE kind='buy_signal'")     # stängd marknad: ingen push, nyckeln förbrukas inte
    monkeypatch.setattr(hours, "tradable", ok)
    n = monitor.check_strategy_signals(None)
    ev = db.one("SELECT * FROM events WHERE kind='buy_signal'")
    assert n == 1 and ev["severity"] == "high" and ev["message"].startswith("KÖPLÄGE enligt din plan: Testguld") and "Testguld" in ev["message"] and "för ca" in ev["message"]
    assert "stop" in ev["message"] and "mål" in ev["message"] and "Ingång" in ev["message"] and " kr" in ev["message"]   # ingång, mål, stop, insats i kronor
    assert monitor.check_strategy_signals(None) == 0                                                     # ingen dubblett för samma stapel
    plan = strategies.plan_of(sf)
    assert plan["entries"][0]["price"] == sf["entry"] and plan["horizon_bars"] == 10


def test_no_signal_for_unvalidated_or_when_not_firing(tdb):
    _seed("gy", series(500, 2))                                   # ingen brytning sista dagen
    strategies._CACHE["v"] = {"per_asset": {"gy": PK, "gz": {**PK, "validated": False}}, "selection_test": {}}
    assert not strategies.signal_for("gy")["fires"] and strategies.signal_for("gz") is None
    assert monitor.check_strategy_signals(None) == 0


def test_evidence_text_is_honest_and_uses_class_level_numbers():
    strategies._CACHE["v"] = {"class_evidence": {"råvaror": {"brytning20": {"excess": 0.0045, "t": 4.8, "first_half": 0.004, "second_half": 0.005, "from": 1971, "to": 2026}}}}
    assert "fördelen är okänd" in strategies.evidence_text(PK) and "t = 4.8" not in strategies.evidence_text(PK)          # de gamla månadsviktade siffrorna visas inte längre
    t = strategies.evidence_text({**PK, "cls": "index", "strategy": "bb_studs", "oos": {"n": 20, "mean": 0.004, "win": 0.5}})
    assert "20 affärer" in t and "slumpdag i samma trendläge" in t and "går inte att skilja från slumpen" in t and "inte bevis" in t and "+0,45" not in t
    assert "överlevnadsbias" in strategies.evidence_text({**PK, "cls": "aktier"})


def test_expectation_lookup_nearest_leverage():
    strategies._CACHE["v"] = {"economics": {"index|bb_studs|5": {"n": 100, "mean": 0.012, "median": -0.001, "win": 0.5, "p10": -0.16, "big_win": 0.013, "big_loss": 0.02}}}
    e = strategies.expectation("index", "bb_studs", 6)
    assert e["lev"] == 5 and e["big_win"] == 0.013 and strategies.expectation("index", "bb_studs", 1) is None


def test_shipped_table_has_all_strategies_and_honest_selection_test(monkeypatch):
    monkeypatch.undo()
    strategies._CACHE["v"] = None
    t = strategies.table()
    assert t and t["assets"] >= 150 and set(t["strategies"]) == set(strategies.STRATS) and t["selection_test"]["n"] >= 150
    assert all(("validated" in v) for v in t["per_asset"].values())
    # bara klassens strategi styr signaler; råvaror har bara en svag indikation (djup dipp), aldrig annan strategi
    assert {v["strategy"] for v in t["per_asset"].values() if v["cls"] == "råvaror" and v["validated"]} <= {"djup_dipp"}
    assert t["class_evidence"]["index"]["bb_studs"]["t"] > 3 and t["economics"]["index|bb_studs|5"]["n"] > 1000
    strategies._CACHE["v"] = None


def test_partial_bar_is_not_a_signal(tdb):
    """Dagens pågående stapel får inte ge köpsignal (kan försvinna till stängning)."""
    import json, time
    now = 1_700_000_000
    rows = [{"ts": now - 86400 * (3 - i), "o": 1, "h": 1, "l": 1, "c": 1} for i in range(4)]
    db.x("INSERT OR REPLACE INTO feed_meta(asset_id,tf,source,fetched_at,json) VALUES('a','1d','t',?,?)", (now, json.dumps({"reg_start": now - 3600, "reg_end": now + 3600})))
    assert len(strategies._drop_partial("a", rows, now=now)) == 3          # marknaden öppen och sista stapeln = idag
    assert len(strategies._drop_partial("a", rows, now=now + 7200)) == 3   # efter stängning men stapeln hämtades före stängning: slutkursen saknas än
    db.x("UPDATE feed_meta SET fetched_at=? WHERE asset_id='a'", (now + 7000,))
    assert len(strategies._drop_partial("a", rows, now=now + 7200)) == 4   # hämtad efter stängning = slutgiltig
    db.x("DELETE FROM feed_meta WHERE asset_id='a'")
    assert len(strategies._drop_partial("a", rows, now=rows[-1]["ts"] + 3600)) in (3, 4)   # utan sessionsdata: konservativ gissning
    assert strategies._drop_partial("a", [], now=now) == []


def test_deals_list_matches_push_rules(tdb, monkeypatch):
    db.set_setting("focus_mode", "alla")                                   # testar reglerna för alla tillgångar, inte Nasdaq-filtret
    from analyst import deals, hours
    _seed("gx", series(500, 2, jump=True))
    strategies._CACHE["v"] = {"per_asset": {"gx": PK}, "selection_test": {"n": 217, "picked_oos_excess_mean": 0.0001}}
    openv = {"ok": True, "reasons": [], "underlying_open": True}
    monkeypatch.setattr(hours, "tradable", lambda *a, **k: openv)
    d = deals.build(None)
    assert d["verdict"] == "KÖP" and len(d["deals"]) == 1
    x = d["deals"][0]
    assert x["rank"] == 1 and x["name"] == "Testguld" and x["stop"] < x["entry"] < x["target"] and x["hold_days"] == 10
    assert x["loss_kr"] > 0 and x["gain_kr"] > 0 and x["stake"] > 0 and ("BULL" in x["product"] or x["lev"] == 1)
    assert "ej bekräftad" in x["honesty"]                                                              # ingen bekräftad fördel utan beviskort
    # skärmen och notisen väljer samma
    assert monitor.check_strategy_signals(None) == 1
    # stängd marknad: ingen köp-rad, men väntar-rad
    monkeypatch.setattr(hours, "tradable", lambda *a, **k: {"ok": False, "reasons": ["Stängt"], "underlying_open": False})
    d = deals.build(None)
    assert d["verdict"] == "VÄNTA" and not d["deals"] and d["waiting"][0]["verdict"] == "VÄNTA PÅ ÖPPNING"
    # ingen validerad strategi alls: tydligt 'avvakta'
    monkeypatch.setattr(hours, "tradable", lambda *a, **k: openv)
    strategies._CACHE["v"] = {"per_asset": {}, "selection_test": {}}
    assert deals.build(None)["verdict"] == "AVVAKTA"


def test_bull_ranking_prefers_cheap_fitting_product_and_flags_wide_spread(tdb, monkeypatch):
    from analyst import bullrank
    _seed("gx", series(500, 2, jump=True))
    strategies._CACHE["v"] = {"per_asset": {"gx": PK}, "selection_test": {"n": 217, "picked_oos_excess_mean": 0.0001}}
    assert bullrank.rank("gx")["products"] == []
    bullrank.add("gx", "BULL TEST X3 AVA 1", 3, bid=9.97, ask=10.0)          # spread 0,3 %
    bullrank.add("gx", "BULL TEST X3 AVA 2", 3, bid=9.0, ask=10.0)           # spread 10 %
    bullrank.add("gx", "BULL TEST X20 AVA 9", 20, spread_pct=0.5)            # över maxgränsen
    r = bullrank.rank("gx")
    names = [p["name"] for p in r["products"]]
    assert names[0] == "BULL TEST X3 AVA 1" and r["products"][0]["best"] and r["products"][0]["ok"]
    wide = next(p for p in r["products"] if p["name"].endswith("AVA 2"))
    assert not wide["ok"] and any("spreaden" in x for x in wide["reasons"]) and wide["reward_risk"] < r["products"][0]["reward_risk"]
    x20 = next(p for p in r["products"] if "X20" in p["name"])
    assert not x20["ok"] and any("maxgräns" in x or "förlust" in x for x in x20["reasons"]) and not x20["best"]
    bullrank.add("gx", "BULL TEST X3 AVA 1", 3, bid=9.5, ask=10.0)           # uppdaterar samma produkt, ingen dubblett
    assert len(bullrank.rank("gx")["products"]) == 3
    for bad in (dict(bid=11, ask=10), dict(), dict(leverage=1)):
        with pytest.raises(ValueError):
            bullrank.add("gx", "X", **{"leverage": 3, **bad})
    with pytest.raises(ValueError):
        bullrank.add("nope", "X", 3, spread_pct=1)


def test_focus_order_and_month_turn(tdb):
    import datetime as dt
    from analyst import deals
    mk = lambda a, p: {"asset_id": a, "prio": p}
    xs = sorted([mk("gold", 5.0), mk("xixic", 1.0), mk("nasdaq-100", 0.5), mk("aapl", 9.0)], key=deals._order)
    assert [x["asset_id"] for x in xs] == ["nasdaq-100", "xixic", "aapl", "gold"]              # fokus först, sedan volatilitet
    d = deals._next_month_turn(dt.date(2026, 12, 12))
    assert d == dt.date(2026, 12, 31)                                                           # strategin följer USA:s kalender: 31 dec är en handelsdag där
    assert "nyårsafton" in deals._turn_note(d)                                                  # men svenska certifikat är stängda den dagen => varning
    assert deals._turn_note(dt.date(2026, 11, 30)) is None
    assert deals._next_month_turn(dt.date(2026, 12, 31)) == dt.date(2026, 12, 31) and deals._next_month_turn(dt.date(2027, 1, 1)) == dt.date(2027, 1, 29)
    assert deals.us_last_trading_day(2026, 5) == dt.date(2026, 5, 29)                           # Memorial Day (mån 25/5) påverkar inte, men fredag 29:e är sista
    assert deals.us_last_trading_day(2024, 3) == dt.date(2024, 3, 28)                           # långfredag 29/3 stängd
    assert deals.us_last_trading_day(2026, 9) == dt.date(2026, 9, 30) and deals.us_last_trading_day(2026, 1) == dt.date(2026, 1, 30)
    assert deals.focus(None, "nope") == {"asset_id": "nope", "available": False}
    db.x("INSERT INTO assets(id,name,grp,sort) VALUES('nasdaq-100','Nasdaq 100','Index',1)")
    f = deals.focus(None)
    assert f["available"] and f["signal"] is False and f["history"] == []


def test_override_is_logged_not_executed(tdb):
    from analyst import memory
    from analyst.server import OverrideIn, bulls_override
    db.x("INSERT INTO assets(id,name,grp,sort) VALUES('gx','Testguld','Råvaror',1)")
    r = bulls_override(OverrideIn(asset_id="gx", name="BULL TEST X20", leverage=20, reasons=["över din maxgräns x5"]))
    assert r["ok"] and r["lesson_id"]
    assert db.one("SELECT 1 x FROM events WHERE kind='override' AND severity='low'")
    assert "avvikelse" == db.one("SELECT kind FROM lessons WHERE id=?", (r["lesson_id"],))["kind"]
    assert not db.one("SELECT 1 x FROM positions") and not db.one("SELECT 1 x FROM trades")  # inget köps/registreras


def test_signal_logbook_is_automatic_and_never_downgrades(tdb, monkeypatch):
    db.set_setting("focus_mode", "alla")                                   # testar reglerna för alla tillgångar, inte Nasdaq-filtret
    from analyst import hours, memory
    _seed("gx", series(500, 2, jump=True))
    strategies._CACHE["v"] = {"per_asset": {"gx": PK}, "selection_test": {"n": 217, "picked_oos_excess_mean": 0.0001}}
    ok = hours.tradable
    monkeypatch.setattr(hours, "tradable", lambda *a, **k: {"ok": False, "reasons": ["Stängt"], "underlying_open": False})
    assert monitor.check_strategy_signals(None) == 0
    lg = memory.focus_log("gx")
    assert lg["counts"]["signals"] == 1 and lg["signals"][0]["status"] == "väntar på öppning" and lg["signals"][0]["state"] == "ÖPPEN"      # loggad trots stängd marknad
    entry, stop = lg["signals"][0]["entry"], lg["signals"][0]["stop"]
    monkeypatch.setattr(hours, "tradable", ok)
    monkeypatch.setattr(hours, "tradable", lambda *a, **k: {"ok": True, "reasons": [], "underlying_open": True})
    assert monitor.check_strategy_signals(None) == 1
    lg = memory.focus_log("gx")
    assert lg["counts"]["signals"] == 1 and lg["signals"][0]["status"] == "pushad" and lg["counts"]["pushed"] == 1
    assert lg["signals"][0]["entry"] == entry and lg["signals"][0]["stop"] == stop                 # planen låst vid signalen
    sf = strategies.signal_for("gx")
    memory.log_signal("gx", "Testguld", sf, 3, 1000.0, "blockerad av riskregel: x")
    assert memory.focus_log("gx")["signals"][0]["status"] == "pushad"                               # ingen nedgradering
    assert db.one("SELECT COUNT(*) n FROM decisions WHERE asset_id='gx'")["n"] == 1                 # aldrig dubbletter


def test_autopsy_variants_and_honest_lines(tdb):
    from analyst import autopsy
    a = series(500, 2, jump=True)
    _seed("gx", a)
    rows = db.q("SELECT ts FROM bars WHERE asset_id='gx' AND tf='1d' ORDER BY ts")
    ts = rows[300]["ts"]
    r = autopsy.signal("gx", ts, "brytning20", 1.5, 2.0, 10)
    assert r and len(r["variants"]) == len(autopsy.ENTRIES) * len(autopsy.EXITS)
    base = next(v for v in r["variants"] if v["entry_key"] == "close" and v["exit"] == "Systemets plan")
    assert isinstance(base["entry"], str) and base["entry_price"] > 0                                   # etiketten skrivs inte över av kursen
    assert base["state"] in ("STOP", "MÅL", "TID") and base["lev"]["1"] == pytest.approx(base["ret"], abs=1e-9)
    assert all(l.startswith("OBSERVERAT") or l.startswith("Detta beskriver") for l in r["lines"])           # bara beskrivning, inga orsaksanspråk
    assert r["lines"][-1].startswith("Detta beskriver vad som hände")
    assert autopsy.signal("gx", 12345) is None
    w = autopsy.window_report([{"asset_id": "gx", "name": "Testguld", "signal_ts": ts, "strategy": "brytning20", "state": "stängd", "stop_atr": 1.5, "target_atr": 2.0, "hold": 10}])
    assert w["enough"] is False and "För få" in w["note"] and w["signals"][0]["variants"]


def test_forward_open_trade_is_json_serialisable():
    import json
    import numpy as np
    from analyst import forward
    from analyst.config import load_config
    a = strategies.arrays([{"ts": 1_600_000_000 + 86400 * i, "o": 100 + i * 0.1, "h": 101 + i * 0.1, "l": 99 + i * 0.1, "c": 100 + i * 0.1} for i in range(80)])
    sim = forward._simulate(a, np.int64(77), 2.0, 3.0, 7, load_config()["paper"])          # signalen 2 staplar före slutet: affären är fortfarande öppen
    assert sim["state"] == "öppen"
    json.dumps(sim, default=None)                                                          # får inte kasta TypeError (numpy-heltal)


def test_execlab_mechanics_and_no_lookahead(tdb):
    import numpy as np
    from analyst import execlab
    a = series(1500, 4)
    _seed("gx", a)
    r = execlab.run("gx", "brytning20")
    assert r is None or r["n_designs"] == 400
    # ren mekanik: syntetiskt fönster där stop/mål/gap är kända
    n = 3
    W = {"o": np.array([[100, 100, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99]] * n, float), "h": np.full((n, 13), 101.0), "l": np.full((n, 13), 99.0), "c": np.full((n, 13), 100.0),
         "atr": np.full(n, 2.0), "ts": np.arange(n)}
    W["l"][0, 1] = 90.0                                     # signal 0: stop (100-2*2=96) slås dag 1
    W["h"][1, 1] = 110.0                                    # signal 1: mål (100+3*2=106) nås dag 1
    s = execlab.simulate(W, "close0", 2.0, 3.0, 3)
    assert s["days"][0] == 1 and s["days"][1] == 1 and s["days"][2] == 3
    assert s["und"][0] == pytest.approx(96 / 100 - 1) and s["und"][1] == pytest.approx(106 / 100 - 1) and abs(s["und"][2]) < 0.02
    assert s[1][0] < 0 < s[1][1]                             # förlust vid stop, vinst vid mål (efter kostnader)
    lim = execlab.simulate(W, "limit", 2.0, 3.0, 3)         # limit 100-0,5*2=99: dag 1 low 90 (signal 0) och 99 (övriga) => alla fylls dag 1
    assert lim["filled"].all()
    W2 = {k: v.copy() for k, v in W.items()}
    W2["l"][:, 1:3] = 99.5                                   # ingen dipp till 99 => väntande order fylls inte, och ger 0 (ingen affär)
    W2["o"][:, 1:3] = 100.0
    lim2 = execlab.simulate(W2, "limit", 2.0, 3.0, 3)
    assert not lim2["filled"].any() and (lim2[3] == 0).all()
    cf = execlab.simulate(W2, "confirm", 2.0, 3.0, 3)       # dag 1 stänger 100 = inte över signaldagens 100 => ingen bekräftelse
    assert not cf["filled"].any()
    d = execlab._recommend([])
    assert "För lite" in d["headline"]


def test_month_turn_push_before_us_close(tdb, monkeypatch):
    import datetime as dt
    from analyst import hours
    db.x("INSERT INTO assets(id,name,grp,yahoo,sort) VALUES('nasdaq-100','Nasdaq 100','Index','^NDX',1)")
    a = series(500, 2)
    for i in range(len(a["c"])):
        db.x("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v) VALUES('nasdaq-100','1d',?,?,?,?,?,1000)", (int(a["ts"][i]), a["o"][i], a["h"][i], a["l"][i], a["c"][i]))
    pk = {**PK, "strategy": "bb_studs", "cls": "index", "name": "Nasdaq 100", "alts": [{"strategy": "bb_studs", "stop_atr": 2.0, "target_atr": 3.0, "hold": 10},
                                                                                       {"strategy": "manadsskifte", "stop_atr": 2.0, "target_atr": 3.0, "hold": 3}]}
    strategies._CACHE["v"] = {"per_asset": {"nasdaq-100": pk}, "selection_test": {}}
    class MD:
        def quote(self, aid, **k):
            return {"price": float(a["c"][-1]), "freshness": "live"}
    monkeypatch.setattr(hours, "tradable", lambda *a_, **k: {"ok": True, "reasons": [], "underlying_open": True})
    utc = dt.timezone.utc
    t = lambda y, m, d, hh, mm: dt.datetime(y, m, d, hh, mm, tzinfo=utc)
    assert monitor.check_month_turn(MD(), t(2026, 12, 31, 18, 0)) == 0                         # 13:00 New York: för tidigt
    assert monitor.check_month_turn(MD(), t(2026, 12, 30, 20, 40)) == 0                        # inte månadens sista handelsdag
    assert monitor.check_month_turn(MD(), t(2026, 12, 31, 21, 5)) == 0                         # 16:05: börsen stängd
    assert not db.one("SELECT 1 x FROM events WHERE kind='buy_signal'")
    n = monitor.check_month_turn(MD(), t(2026, 12, 31, 20, 40))                                # 15:40 New York
    ev = db.one("SELECT * FROM events WHERE kind='buy_signal'")
    assert n == 1 and ev["severity"] == "high" and ev["message"].startswith("MÅNADSSKIFTE – köp före stängning: Nasdaq 100") and "22:00" in ev["message"] and "för ca" in ev["message"]
    assert monitor.check_month_turn(MD(), t(2026, 12, 31, 20, 50)) == 0                        # en notis per dag
    from analyst import memory
    d = db.one("SELECT strategy,context FROM decisions WHERE asset_id='nasdaq-100' AND profile NOT LIKE 'hist:%'")
    assert d["strategy"] == "manadsskifte" and '"pushad"' in d["context"]


def test_month_turn_silent_when_venue_closed_or_owned(tdb, monkeypatch):
    import datetime as dt
    from analyst import hours
    db.x("INSERT INTO assets(id,name,grp,yahoo,sort) VALUES('nasdaq-100','Nasdaq 100','Index','^NDX',1)")
    a = series(500, 2)
    for i in range(len(a["c"])):
        db.x("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v) VALUES('nasdaq-100','1d',?,?,?,?,?,1000)", (int(a["ts"][i]), a["o"][i], a["h"][i], a["l"][i], a["c"][i]))
    pk = {**PK, "strategy": "manadsskifte", "cls": "index", "name": "Nasdaq 100"}
    strategies._CACHE["v"] = {"per_asset": {"nasdaq-100": pk}, "selection_test": {}}
    class MD:
        def quote(self, aid, **k):
            return {"price": float(a["c"][-1]), "freshness": "live"}
    now = dt.datetime(2026, 12, 31, 20, 40, tzinfo=dt.timezone.utc)
    monkeypatch.setattr(hours, "tradable", lambda *a_, **k: {"ok": False, "reasons": ["Stängt (nyårsafton)"], "underlying_open": True})
    assert monitor.check_month_turn(MD(), now) == 0 and not db.one("SELECT 1 x FROM events WHERE kind='buy_signal'")      # svensk helgdag: inget köp kan göras
    monkeypatch.setattr(hours, "tradable", lambda *a_, **k: {"ok": True, "reasons": [], "underlying_open": True})
    db.x("INSERT INTO positions(mode,asset_id,state,opened_at) VALUES('real','nasdaq-100','open',1)")
    assert monitor.check_month_turn(MD(), now) == 0                                                                        # redan ägd: ingen ny köpnotis
    db.x("DELETE FROM positions")
    assert monitor.check_month_turn(MD(), now) == 1                                                                        # utan position och med öppet: notis


def test_backup_export_and_import_roundtrip(tdb):
    """Säkerhetskopia → omstart (tom databas) → inläsning: loggbok, produkter, lärdomar, händelser (så notiser inte skickas igen) och inställningar kommer tillbaka."""
    import json as _json
    from fastapi.testclient import TestClient
    from analyst import bullrank, memory, server
    db.x("INSERT INTO assets(id,name,grp,sort) VALUES('nasdaq-100','Nasdaq 100','Index',1)")
    bullrank.add("nasdaq-100", "BULL NASDAQ X3 AVA 4", 3, bid=9.9, ask=10.0)
    memory.add_lesson("en lärdom", "nasdaq-100")
    db.set_setting("capital", "12345")
    db.event("buy_signal", "redan skickad", "high", "nasdaq-100", dedupe="strat:nasdaq-100:1")
    db.x("INSERT INTO decisions(ts,asset_id,name,strategy,profile,bar_ts,entry,stop,target,hold,lev,stake,context) VALUES(1,'nasdaq-100','N','manadsskifte','vecka',5,1,0.9,1.1,3,3,1000,'{}')")
    db.x("INSERT INTO decisions(ts,asset_id,name,strategy,profile,bar_ts,entry,stop,target,hold,lev,stake,context) VALUES(1,'nasdaq-100','N','manadsskifte','hist:vecka',6,1,0.9,1.1,3,3,1000,'{}')")
    hdr = {"X-Requested-With": "cc"}
    with TestClient(server.app, base_url="http://127.0.0.1:8765") as c:
        tk = server.token()
        ck = {"cc_token": tk}
        r = c.get("/api/export", cookies=ck, headers=hdr)
        assert r.status_code == 200
        dump = r.json()
        assert len(dump["tables"]["decisions"]) == 1 and len(dump["tables"]["bull_products"]) == 1 and dump["tables"]["lessons"]      # historikrader ingår inte
        for t in ("bull_products", "lessons", "events", "decisions", "settings"):
            db.x(f"DELETE FROM {t}")
        assert not db.q("SELECT 1 FROM bull_products")
        bad = c.post("/api/import", cookies=ck, headers=hdr, content=b"inte json")
        assert bad.status_code == 400
        assert c.post("/api/import", cookies=ck, headers=hdr, content=_json.dumps({"app": "annat", "tables": {}}).encode()).status_code == 400
        r = c.post("/api/import", cookies=ck, headers=hdr, content=_json.dumps(dump).encode())
        assert r.status_code == 200 and r.json()["inserted"]["decisions"] == 1 and r.json()["inserted"]["bull_products"] == 1
        assert db.one("SELECT 1 x FROM events WHERE dedupe='strat:nasdaq-100:1'") and db.one("SELECT 1 x FROM lessons WHERE text='en lärdom'")
        assert db.setting("capital", None) == "12345"
        r2 = c.post("/api/import", cookies=ck, headers=hdr, content=_json.dumps(dump).encode())          # igen: inga dubbletter
        assert r2.status_code == 200 and r2.json()["inserted"]["decisions"] == 0 and r2.json()["inserted"]["bull_products"] == 0
        assert len(db.q("SELECT 1 FROM bull_products")) == 1
        evil = {"app": "trading-command-center", "tables": {"settings": [{"key": "x", "value": "y", "nope": 1}], "assets": [{"id": "hack"}], "decisions": [{"nope": "x; DROP TABLE decisions"}]}}
        assert c.post("/api/import", cookies=ck, headers=hdr, content=_json.dumps(evil).encode()).status_code == 200
        assert not db.one("SELECT 1 x FROM assets WHERE id='hack'") and db.q("SELECT 1 FROM decisions")             # okända tabeller/kolumner ignoreras


def test_profile_compare_never_blocks_and_hourly_slice_is_shared(tdb, monkeypatch):
    import threading
    import time as _t
    from analyst import forward
    gate = threading.Event()
    forward._PC.update(key=None, val=None, running=False, err=None)
    monkeypatch.setattr(forward, "profile_compare", lambda days=1095: (gate.wait(5), {"current": "x", "profiles": {"vecka": {"n": 1}}})[1])
    t0 = _t.time()
    r = forward.profile_compare_bg()
    assert _t.time() - t0 < 1 and r["pending"] and r["profiles"] == {}                   # svarar direkt medan beräkningen pågår
    assert forward.profile_compare_bg()["pending"]                                        # ingen andra beräkning startas
    gate.set()
    for _ in range(50):
        if not forward._PC["running"]:
            break
        _t.sleep(0.1)
    r = forward.profile_compare_bg()
    assert not r["pending"] and r["profiles"]["vecka"]["n"] == 1
    # kortare fönster delas ur ett längre cachat (ingen ny uppspelning)
    now = _t.time()
    hour = int(now // forward.HCACHE_SECS)
    forward._HCACHE[(4000, "vecka", "expanding")] = (hour, [{"signal_ts": now - 10 * 86400}, {"signal_ts": now - 2000 * 86400}])
    monkeypatch.setattr(forward, "trades", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ska inte räknas om")))
    try:
        assert len(forward._trades_cached(1095, "vecka")) == 1
    finally:
        forward._HCACHE.clear()
        forward._PC.update(key=None, val=None, running=False, err=None)


def _pivots_loop(x, k, high):
    """Den ursprungliga långsamma slingan – facit för den vektoriserade versionen."""
    import numpy as np
    n = len(x)
    out = np.full(n, np.nan)
    last = np.nan
    for i in range(2 * k, n):
        j = i - k
        w = x[j - k:j + k + 1]
        if x[j] == (w.max() if high else w.min()) and (np.argmax(w) if high else np.argmin(w)) == k:
            last = x[j]
        out[i] = last
    return out


def test_vectorised_pivots_equal_original_loop_including_ties():
    import numpy as np
    from analyst import strategies
    rng = np.random.default_rng(4)
    for n in (5, 11, 12, 40, 600):
        x = np.round(100 + np.cumsum(rng.normal(0, 1, n)), 0)       # avrundat => många lika värden (ties)
        for k in (3, 5, 8):
            for high, fn in ((True, strategies.pivots_high), (False, strategies.pivots_low)):
                assert np.array_equal(fn(x, k), _pivots_loop(x, k, high), equal_nan=True)


def test_notification_title_not_repeated_and_raw_kinds_get_swedish_titles():
    from analyst import notify
    assert notify.strip_title("KÖPLÄGE", "KÖPLÄGE enligt din plan: Gilead. Köp BULL GILEAD X3") == "Gilead. Köp BULL GILEAD X3"
    assert notify.strip_title("KÖPLÄGE", "🟢 KÖPLÄGE: Guld") == "Guld"
    assert notify.strip_title("MÅL NÅTT", "Guld nådde målet") == "Guld nådde målet"          # annan text lämnas orörd
    assert notify.strip_title("KÖPLÄGE", "KÖPLÄGE") == "KÖPLÄGE"                             # aldrig ett tomt meddelande
    assert notify.TITLES["proposal_stop"] == "FÖRSLAG OGILTIGT" and not any(k in v.lower() for k, v in notify.TITLES.items() if "_" in v)


def test_trade_cache_keeps_only_active_profile_plus_one_other(monkeypatch):
    """Varje profils affärslista är 45–65 MB: cachen får aldrig hålla alla fyra (gratis-Render har 512 MB)."""
    from analyst import forward
    forward._HCACHE.clear()
    monkeypatch.setattr(forward, "_ACTIVE_PROFILE", lambda: "vecka")
    try:
        with forward._HLOCK:
            for prof in ("standard", "stabil", "vecka", "jamn"):
                forward._hstore((4000, prof, "expanding"), (1, [prof]))
                forward._hstore((365, prof, "expanding"), (1, [prof]))
            profs = {k[1] for k in forward._HCACHE}
        assert profs == {"vecka", "jamn"}                       # aktiv + senast räknade andra
    finally:
        forward._HCACHE.clear()


def test_evidence_report_runs_caches_and_is_single_flight(monkeypatch):
    """Regressionsvakt: omskrivningen med lås gav NameError (500 på /api/stats/evidence) – inget annat test körde rapporten."""
    import numpy as np
    from analyst import forward, strategies
    cls = next(iter(strategies.CLASS_STRATS))
    strat = strategies.CLASS_STRATS[cls][0][0]
    base = 1_600_000_000
    trades = [{"state": "stängd", "asset_id": "a1", "strategy": strat, "cls": cls, "stop_atr": 2.0, "target_atr": 3.0, "hold": 7, "signal_ts": base + i * 5 * 86400,
               "ret": {1: 0.02 if i % 3 else -0.01}} for i in range(60)]
    calls = []
    monkeypatch.setattr(forward, "_trades_cached", lambda *a, **k: trades)
    monkeypatch.setattr(forward, "_control_returns", lambda aid, alt, cfg: (np.array([base + i * 86400 for i in range(200)]), np.full(200, 0.001)))
    monkeypatch.setattr(forward.db, "set_setting", lambda *a, **k: calls.append(a))
    forward._ECACHE.clear()
    try:
        r = forward.evidence_report()
        assert r["n_trades"] == 60 and r["rows"] and "excess" in r["rows"][0]
        assert forward.evidence_report() is r                          # andra anropet ur cachen (ingen ny beräkning)
    finally:
        forward._ECACHE.clear()
