"""Tester för hetlistan (scanner), prioriterad kursuppdatering och bolagsuniversumet. SYNTETISK data."""
import json
import time

import pytest

from analyst import config, db, engine, scanner
from test_command_center import FakeMD, fake_analysis, tdb  # noqa: F401
from test_improvements import FeedMD, _client
from test_analyst import synth


@pytest.fixture(autouse=True)
def _fresh_scanner_cache():
    scanner._CACHE.update(t=0, v=None)
    yield
    scanner._CACHE.update(t=0, v=None)


def A(status="AVVAKTA", score=50.0, close=100.0, atr=2.0, uptrend=True, downtrend=False, sup=95.0, res=110.0, state="LIVE"):
    return {"ok": True, "status": status, "score": score, "close": close, "atr": atr, "uptrend": uptrend, "downtrend": downtrend,
            "supports": [[sup, 3]], "resistances": [[res, 2]], "freshness": {"state": state}}


def bars(vols, closes=None):
    closes = closes or [100.0] * len(vols)
    return [{"ts": 1_700_000_000 + k * 86400, "c": c, "v": v} for k, (c, v) in enumerate(zip(closes, vols))]


def test_setup_beats_nothing_and_activity_raises_heat():
    calm = scanner.heat_for(A("AVVAKTA"), bars([100] * 25), {"change_pct": 0.1})
    entry = scanner.heat_for(A("MÖJLIG ENTRY", 75), bars([100] * 25), {"change_pct": 0.1})
    watch = scanner.heat_for(A("BEVAKA", 60), bars([100] * 25), {"change_pct": 0.1})
    assert entry["heat"] > watch["heat"] > calm["heat"]
    busy = scanner.heat_for(A("BEVAKA", 60), bars([100] * 24 + [300]), {"change_pct": 4.0})         # +4 % = 2 ATR, 3× volym
    assert busy["heat"] > watch["heat"] + 10
    txt = " ".join(busy["reasons"])
    assert "Stor uppgång idag" in txt and "Ovanligt hög volym" in txt and "4,0" in txt                  # svenska skäl med decimalkomma


def test_down_move_scores_less_than_same_up_move_and_downtrend_is_penalised():
    up = scanner.heat_for(A("AVVAKTA"), bars([100] * 25), {"change_pct": 4.0})
    dn = scanner.heat_for(A("AVVAKTA"), bars([100] * 25), {"change_pct": -4.0})
    assert up["heat"] > dn["heat"] > 0 and any("Stort fall" in r for r in dn["reasons"])
    bad = scanner.heat_for(A("AVVAKTA", uptrend=False, downtrend=True), bars([100] * 25), {"change_pct": 0.0})
    ok = scanner.heat_for(A("AVVAKTA", uptrend=True), bars([100] * 25), {"change_pct": 0.0})
    assert bad["heat"] < ok["heat"]


def test_levels_stale_data_and_bounds():
    near_sup = scanner.heat_for(A("AVVAKTA", close=96.0, sup=95.0), bars([100] * 25), {"change_pct": 0.0})
    far = scanner.heat_for(A("AVVAKTA", close=100.0, sup=90.0, res=120.0), bars([100] * 25), {"change_pct": 0.0})
    assert near_sup["heat"] > far["heat"] and any("stöd" in r for r in near_sup["reasons"])
    stale = scanner.heat_for(A("MÖJLIG ENTRY", 90, state="CACHAD"), bars([100] * 25), {"change_pct": 0.0})
    fresh = scanner.heat_for(A("MÖJLIG ENTRY", 90), bars([100] * 25), {"change_pct": 0.0})
    assert stale["heat"] <= fresh["heat"] - 25 and any("osäker" in r for r in stale["reasons"])
    for a in (A("MÖJLIG ENTRY", 100, state="LIVE"), A("KÖP INTE", 0, uptrend=False, downtrend=True, state="NO_DATA")):
        h = scanner.heat_for(a, bars([100] * 24 + [900]), {"change_pct": 50.0})["heat"]
        assert 0 <= h <= 100


def test_missing_analysis_is_pending_not_hot():
    h = scanner.heat_for(None, [], None)
    assert h["heat"] is None and "beräknas" in h["reasons"][0]


def test_tiering_caps_and_dims_the_uninteresting():
    items = [{"id": f"a{k}", "heat": 90 - k * 2.0} for k in range(40)] + [{"id": "p", "heat": None}]
    out = scanner.tiering(items)
    tiers = [i["tier"] for i in out]
    assert tiers.count("hot") == scanner.HOT_N and tiers.count("pending") == 1 and out[-1]["id"] == "p"
    assert all(i["heat"] >= scanner.HOT_MIN for i in out if i["tier"] == "hot")
    assert all(i["heat"] >= scanner.WATCH_MIN for i in out if i["tier"] == "watch") and tiers.count("watch") <= scanner.WATCH_N
    assert tiers.count("rest") > 0
    # allt som är "rest" ligger under de som valts ut: sorteringen är fallande och nivåerna följer den
    scored = [(i["heat"], i["tier"]) for i in out if i["heat"] is not None]
    assert [h for h, _ in scored] == sorted([h for h, _ in scored], reverse=True)
    order = {"hot": 0, "watch": 1, "rest": 2}
    assert [order[t] for _, t in scored] == sorted(order[t] for _, t in scored)
    cold = scanner.tiering([{"id": "x", "heat": 10.0}, {"id": "y", "heat": 5.0}])
    assert {i["tier"] for i in cold} == {"rest"}                                                # inget hett => alla nedtonade, ingen tvingad topplista


def _seed(names):
    for k, (aid, a) in enumerate(names.items()):
        db.x("INSERT INTO assets(id,name,grp,sort) VALUES(?,?,?,?)", (aid, aid.upper(), "Aktier", k))
        if a is not None:
            db.x("INSERT INTO analysis_latest(asset_id,bar_ts,computed_at,json) VALUES(?,?,?,?)", (aid, 1, 1, json.dumps(a)))
        for j in range(25):
            db.x("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v) VALUES(?,'1d',?,100,101,99,100,1000)", (aid, 1_700_000_000 + j * 86400))


def test_rank_orders_assets_and_endpoint_serves_it(tmp_path, monkeypatch):
    server, c = _client(tmp_path, monkeypatch)
    with c:
        c.cookies.set("cc_token", server.token())
        _seed({"calm": A("AVVAKTA"), "hot": A("MÖJLIG ENTRY", 80), "mid": A("BEVAKA", 60), "none": None})
        scanner._CACHE.update(t=0, v=None)
        r = c.get("/api/scanner?force=true", headers={"X-Requested-With": "cc"}).json()
        ids = [i["id"] for i in r["items"]]
        assert ids[0] == "hot" and ids.index("mid") < ids.index("calm") and ids[-1] == "none"
        tiers = {i["id"]: i["tier"] for i in r["items"]}
        assert tiers["hot"] == "hot" and tiers["none"] == "pending" and tiers["calm"] == "rest"
        assert "inte en förutsägelse" in r["explain"] and r["thresholds"]["hot"] == scanner.HOT_MIN


def test_priority_batch_puts_positions_first_and_rotates_through_everyone(tdb):
    from test_improvements import FakeMD as _F  # noqa: F401
    for k in range(40):
        db.x("INSERT INTO assets(id,name,grp,sort) VALUES(?,?,?,?)", (f"s{k}", f"S{k}", "A", k + 10))
    db.x("INSERT INTO positions(mode,asset_id,state,opened_at) VALUES('real','s33','open',1)")
    scanner._CACHE.update(t=time.time(), v={"items": [{"id": "s5", "tier": "hot"}, {"id": "s7", "tier": "rest"}]})
    seen = set()
    first = scanner.priority_batch(None, n_hot=5, n_rest=6)
    assert first[0] == "s33" and "s5" in first[:3] and "s7" not in first[:3]
    seen |= set(first)
    for _ in range(10):
        seen |= set(scanner.priority_batch(None, n_hot=5, n_rest=6))
    assert {f"s{k}" for k in range(40)} <= seen                                       # alla får färsk kurs inom några varv


def test_needs_refresh_logic(tdb):
    assert engine.needs_refresh("gold")                                                  # ingen analys
    db.x("INSERT INTO analysis_latest(asset_id,bar_ts,computed_at,json) VALUES('gold',1,1,?)", (json.dumps({"v": engine.SCHEMA_V}),))
    assert engine.needs_refresh("gold")                                                  # ingen kursmetadata
    db.x("INSERT INTO feed_meta(asset_id,tf,json,fetched_at,source) VALUES('gold','1d','{}',?,'x')", (int(time.time()),))
    assert not engine.needs_refresh("gold")                                              # färsk + rätt schema => hoppa över
    db.x("UPDATE feed_meta SET fetched_at=?", (int(time.time()) - 4000,))
    assert engine.needs_refresh("gold")                                                  # gammal kursdata => räkna om
    db.x("UPDATE feed_meta SET fetched_at=?", (int(time.time()),))
    db.x("UPDATE analysis_latest SET json=?", (json.dumps({"v": 1}),))
    assert engine.needs_refresh("gold")                                                  # gammalt format => räkna om


def test_backtest_only_computed_for_active_setups(tdb, monkeypatch):
    calls = []
    real = engine.backtest
    monkeypatch.setattr(engine, "backtest", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    n_inactive = None
    for seed in range(1, 40):
        out = engine.analyze_asset(FeedMD(synth(n=600, seed=seed, drift=0.0004)), "gold", force=True)
        if out["status"] not in ("MÖJLIG ENTRY", "BEVAKA"):
            n_inactive = len(calls)
            assert out["backtest"].get("skipped") is True
            break
    assert n_inactive == 0                                                              # ingen dyr backtest för ointressanta


def test_watchlist_has_150_plus_unique_companies_with_groups():
    cfg = json.loads(config.CONFIG_PATH.read_text())
    wl = cfg["watchlist"]
    ids = [w["id"] for w in wl]
    assert len(wl) >= 150 and len(ids) == len(set(ids))
    assert len({w["yahoo"] for w in wl}) == len(wl)                                      # inga dubbletter av symboler
    assert {"USA storbolag", "Sverige storbolag", "Råvaror", "Index"} <= {w["group"] for w in wl}
    assert all(w.get("yahoo") and w["id"].replace("-", "").isalnum() for w in wl)
    assert sum(w["group"] == "Sverige storbolag" for w in wl) >= 30 and sum(w["group"] == "USA storbolag" for w in wl) >= 90


def test_relative_strength_adds_context_points_only_for_the_strongest():
    base = scanner.heat_for(A("AVVAKTA"), bars([100] * 25), {"change_pct": 0.0})
    top = scanner.heat_for(A("AVVAKTA"), bars([100] * 25), {"change_pct": 0.0}, rs_pct=0.95)
    mid = scanner.heat_for(A("AVVAKTA"), bars([100] * 25), {"change_pct": 0.0}, rs_pct=0.5)
    assert top["heat"] == pytest.approx(base["heat"] + 10) and mid["heat"] == base["heat"]
    assert any("starkaste senaste 3 månaderna (topp 5 %)" in r for r in top["reasons"])
    assert top["parts"]["trend"] == 10 and set(top["parts"]) >= {"läge", "styrka", "aktivitet", "nivåer", "trend", "avdrag"}


def test_percentiles_are_per_group_and_need_enough_members():
    vals = {f"u{k}": ("US", k / 100) for k in range(10)}
    vals.update({f"s{k}": ("SE", 1.0 - k / 100) for k in range(3)})                    # för få i gruppen => ingen percentil
    p = scanner._percentiles(vals)
    assert p["u9"] == 1.0 and p["u0"] == 0.0 and "s0" not in p
    assert all(0 <= v <= 1 for v in p.values())


def test_new_hot_entries_trigger_one_event_per_day_and_first_run_is_silent(tdb, monkeypatch):
    db.set_setting("focus_mode", "alla")                                   # testar reglerna för alla tillgångar, inte Nasdaq-filtret
    from analyst import monitor

    def fake_rank(md, force=False):
        return {"items": [{"id": "gold", "name": "Guld", "tier": cur["gold"], "status": "MÖJLIG ENTRY", "heat": 70.0, "reasons": ["🟢 Möjligt köpläge"]},
                          {"id": "nq", "name": "Nasdaq", "tier": cur["nq"], "status": "BEVAKA", "heat": 40.0, "reasons": ["🟡 Intressant"]}]}
    cur = {"gold": "hot", "nq": "rest"}
    monkeypatch.setattr(monitor.scanner, "rank", fake_rank)
    assert monitor.check_hot(None) == 0 and db.setting("hot_prev") == ["gold"]            # första körningen: tyst
    assert monitor.check_hot(None) == 0                                                    # ingen förändring
    cur["nq"] = "hot"
    assert monitor.check_hot(None) == 1                                                    # nq blev ny
    ev = db.one("SELECT * FROM events WHERE kind='hot_new'")
    assert ev["asset_id"] == "nq" and ev["severity"] == "medium" and "ny bland de hetaste" in ev["message"]
    cur["nq"] = "rest"; monitor.check_hot(None)
    cur["nq"] = "hot"
    assert monitor.check_hot(None) == 0                                                    # samma dag igen => dedupe
    cur["gold"] = "rest"; monitor.check_hot(None); cur["gold"] = "hot"
    monitor.check_hot(None)
    assert db.one("SELECT severity FROM events WHERE asset_id='gold' AND kind='hot_new'")["severity"] == "high"   # MÖJLIG ENTRY => notifieras


# ------------------------------------------------------------- "Idag" för nybörjare
def test_today_summary_mood_headline_and_next_event(tmp_path, monkeypatch):
    from analyst import events_cal
    server, c = _client(tmp_path, monkeypatch)
    with c:
        c.cookies.set("cc_token", server.token())
        H = {"X-Requested-With": "cc"}
        t = c.get("/api/today", headers=H).json()                                       # tom databas: ingen krasch
        assert t["mood"]["label"] == "Okänd" and "Lugnt" in t["headline"] and t["hot"] == [] and t["next_event"] is None
        assert [x["id"] for x in t["checklist"]] == ["ask_ai", "watch", "real_first", "journal"] and not any(x["done"] for x in t["checklist"])
        spec = {f"u{k}": A("MÖJLIG ENTRY" if k == 0 else "BEVAKA" if k < 3 else "AVVAKTA", 70, uptrend=k < 8) for k in range(10)}
        _seed(spec)
        db.x("UPDATE analysis_latest SET json=json")                                   # (nöjd med seed)
        events_cal._add(int(time.time() + 5 * 3600), "FOMC räntebesked", "FOMC", "high", "federalreserve.gov", 1)
        events_cal._add(int(time.time() + 2 * 3600), "Lågprioriterad", "x", "low", "x", 0)
        scanner._CACHE.update(t=0, v=None)
        t = c.get("/api/today", headers=H).json()
        assert t["mood"]["label"] == "Uppåt" and "8 av 10" in t["mood"]["text"]            # 8 av 10 över trend
        assert "1 möjliga köplägen och 2 intressanta" in t["headline"] and "Inget är ett löfte" in t["headline"]
        assert t["next_event"]["name"] == "FOMC räntebesked" and 4 < t["next_event"]["hours_to"] < 6 and t["next_event"]["verified"]
        assert len(t["hot"]) <= 3 and all({"id", "name", "reason", "heat"} <= set(h) for h in t["hot"]) and "inte bevisade" in t["safety"]
        assert t["counts"]["analysed"] == 10 and t["counts"]["pending"] == t["counts"]["total"] - 10 and t["counts"]["total"] >= 168    # + bolagen från config utan analys


def test_today_checklist_follows_what_the_user_actually_did(tdb):
    from analyst import today
    assert not any(x["done"] for x in today.checklist())
    db.x("INSERT INTO chat(ts,asset_id,role,content) VALUES(1,NULL,'user','hej')")
    db.x("INSERT INTO positions(mode,asset_id,state,opened_at) VALUES('real','gold','open',1)")
    done = {x["id"]: x["done"] for x in today.checklist()}
    assert done == {"ask_ai": True, "watch": False, "real_first": True, "journal": False}
    db.x("UPDATE positions SET state='closed'")
    db.x("INSERT INTO journal(ts,kind,reason) VALUES(1,'entry','test')")
    db.x("INSERT INTO proposals(id,asset_id,created_at,user_state) VALUES('p1','gold',1,'BEVAKAS')")
    assert all(x["done"] for x in today.checklist())
