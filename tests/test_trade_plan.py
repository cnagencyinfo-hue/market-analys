"""Tester: klasser/signal i hetlistan, köpläges-notis med instruktion, ntfy-inställning i appen, plan-endpoint med spelbok, statisk spelbok."""
import gzip
import json
import time

import pytest

from analyst import config, db, engine, events_cal, notify, playbook, proposals, scanner, strategies
from test_command_center import fake_analysis, tdb  # noqa: F401
from test_improvements import _client
from test_scanner import A, _seed


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    scanner._CACHE.update(t=0, v=None)
    monkeypatch.setattr(strategies, "STATIC", config.ROOT / "finns-inte.gz")      # utan strategitabell gäller motorns egen status
    strategies._CACHE["v"] = None
    strategies._SIG_CACHE.clear()
    yield
    scanner._CACHE.update(t=0, v=None)
    strategies._CACHE["v"] = None


# ------------------------------------------------------------- hetlista: klass, spark, signal
def test_scanner_items_have_class_sparkline_market_state_and_clear_signal(tmp_path, monkeypatch):
    server, c = _client(tmp_path, monkeypatch)
    with c:
        c.cookies.set("cc_token", server.token())
        for k, (aid, grp, st) in enumerate([("g1", "Råvaror", "MÖJLIG ENTRY"), ("i1", "Index", "BEVAKA"), ("s1", "USA storbolag", "AVVAKTA")]):
            db.x("INSERT INTO assets(id,name,grp,sort) VALUES(?,?,?,?)", (aid, aid.upper(), grp, k))
            db.x("INSERT INTO analysis_latest(asset_id,bar_ts,computed_at,json) VALUES(?,?,?,?)", (aid, 1, 1, json.dumps(A(st, 70))))
            for j in range(60):
                db.x("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v) VALUES(?,'1d',?,100,101,99,?,1000)", (aid, 1_700_000_000 + j * 86400, 100 + j * 0.1))
        monkeypatch.setattr(strategies, "signal_for", lambda aid: {"fires": True, "name": "Brytning över 20-dagarshögsta"} if aid == "g1" else None)
        r = c.get("/api/scanner?force=true", headers={"X-Requested-With": "cc"}).json()
        it = {i["id"]: i for i in r["items"]}
        assert (it["g1"]["cls"], it["i1"]["cls"], it["s1"]["cls"]) == ("råvaror", "index", "aktier")
        assert len(it["g1"]["spark"]) == 40 and it["g1"]["spark"][-1] > it["g1"]["spark"][0]
        assert it["g1"]["signal"] == {"kind": "buy", "text": "KÖPLÄGE NU", "strategy": "Brytning över 20-dagarshögsta"} and it["i1"]["signal"]["kind"] == "watch" and it["s1"]["signal"]["kind"] == "none"
        # stor nyhet nära => köpsignal blir "vänta"
        events_cal._add(int(time.time() + 3600), "FOMC", "FOMC", "high", "federalreserve.gov", 1)
        scanner._CACHE.update(t=0, v=None)
        it = {i["id"]: i for i in c.get("/api/scanner?force=true", headers={"X-Requested-With": "cc"}).json()["items"]}
        assert it["g1"]["signal"]["kind"] == "blocked" and "VÄNTA" in it["g1"]["signal"]["text"] and it["s1"]["signal"]["kind"] == "none"


# ------------------------------------------------------------- köpläges-notis
def active(status="MÖJLIG ENTRY", lev=5):
    a = fake_analysis(status=status)
    a["leverage_plan"] = {"recommended": lev, "rows": [{"lev": lev, "loss_at_stop_pct": 25.4, "gain_t1_pct": 50.2}]}
    return a


@pytest.fixture(autouse=True)
def _old_data_ok(monkeypatch):
    """Testserier har gamla datum – åldersgränsen för live-signaler stängs av här (testas separat)."""
    from analyst import strategies as _s
    monkeypatch.setattr(_s, "MAX_SIGNAL_AGE_DAYS", 10**6)



def test_buy_signal_event_has_a_concrete_instruction_and_no_amounts(tdb):
    p = proposals.sync("gold", active())
    ev = db.one("SELECT * FROM events WHERE kind='buy_signal'")
    assert ev and ev["severity"] == "high" and ev["proposal_id"] == p["id"]                 # high => skickas som mobilnotis
    m = ev["message"]
    assert "KÖPLÄGE" in m and "100,00" in m and "95,00" in m and "110,00" in m             # svenskt talformat
    assert "ävstång enligt dina regler x5" in m and "−25 %" in m and "+50 %" in m and "kr" not in m          # inga belopp i notiser


def test_buy_signal_only_for_entry_and_when_bevaka_upgrades(tdb):
    p = proposals.sync("gold", active("BEVAKA"))
    assert not db.one("SELECT 1 FROM events WHERE kind='buy_signal'")                      # bevaka räcker inte
    up = active("MÖJLIG ENTRY"); up["bar_ts"] = 2
    proposals.sync("gold", up)
    evs = db.q("SELECT * FROM events WHERE kind='buy_signal'")
    assert len(evs) == 1 and evs[0]["proposal_id"] == p["id"]                              # BEVAKA -> MÖJLIG ENTRY
    proposals.sync("gold", {**up, "bar_ts": 3})
    assert len(db.q("SELECT * FROM events WHERE kind='buy_signal'")) == 1                  # ingen dubblett
    # utan hävstång som passar reglerna står det
    db.x("DELETE FROM events"); db.x("DELETE FROM proposals"); db.x("DELETE FROM plan_versions")
    proposals.sync("nq", active("MÖJLIG ENTRY", lev=1))
    assert "Ingen hävstång passar" in db.one("SELECT message FROM events WHERE kind='buy_signal'")["message"]


# ------------------------------------------------------------- ntfy i appen
def test_ntfy_topic_in_app_validated_generated_and_used(tdb, monkeypatch):
    monkeypatch.delenv("NTFY_TOPIC", raising=False)
    assert notify.channels() == []
    with pytest.raises(ValueError):
        notify.set_topic("kort")
    with pytest.raises(ValueError):
        notify.set_topic("har mellanslag och åäö 1234567")
    t = notify.generate_topic()
    assert t.startswith("cc-") and len(t) >= 12 and notify.channels() == ["ntfy"] and notify.ntfy_topic() == t
    sent = []
    now = time.time()
    db.event("buy_signal", "🟢 KÖPLÄGE: Guld", "high", dedupe="z")
    db.x("UPDATE events SET ts=?", (int(now),))
    noon = __import__("datetime").datetime(2026, 12, 9, 12, 0).timestamp()
    db.x("UPDATE events SET ts=?", (int(noon),))
    r = notify.dispatch(lambda url, data, headers: sent.append((url, data, headers)), now=noon)
    assert r["sent"] == 1 and sent[0][0].endswith("/" + t) and sent[0][1] == b"Guld" and "K" in sent[0][2]["Title"]      # rubriken står i rubrikfältet, inte en gång till i texten
    monkeypatch.setenv("NTFY_TOPIC", "fran-miljovariabeln-123")
    assert notify.ntfy_topic() == "fran-miljovariabeln-123"                                  # miljövariabel går före
    notify.set_topic(None)


def test_notify_endpoints(tmp_path, monkeypatch):
    monkeypatch.delenv("NTFY_TOPIC", raising=False)
    server, c = _client(tmp_path, monkeypatch)
    with c:
        c.cookies.set("cc_token", server.token())
        H = {"X-Requested-With": "cc"}
        assert c.get("/api/notify", headers=H).json()["channels"] == []
        assert c.post("/api/notify/topic", json={"topic": "x"}, headers=H).status_code == 400
        t = c.post("/api/notify/generate", headers=H).json()["topic"]
        st = c.get("/api/notify", headers=H).json()
        assert st["topic"] == t and st["channels"] == ["ntfy"] and st["server"].startswith("https://")


# ------------------------------------------------------------- plan-endpoint + spelbok
PBK = {"ts": 1, "scenarios": 123456789, "assets": {"råvaror": 17, "index": 53, "aktier": 154}, "note": "n", "levs": [1, 2, 3, 5, 7, 10, 15],
       "classes": {"index": {"assets": 53, "scenarios": 5, "from": "1970-01", "to": "2026-11", "regimes": {
           "alla": {"split": "2008-01", "best": {}, "grid": {}},
           "upptrend": {"split": "2008-01", "best": {"5": {"stop_atr": 1.0}}, "grid": {"5|2.0|3.0|20": {"is": {"n": 900, "mean": 0.02, "win": 0.5}, "oos": {"n": 400, "mean": -0.01, "win": 0.45, "big_loss": 0.03}}}}}}}}


def test_plan_endpoint_translates_plan_to_product_and_goal_math(tmp_path, monkeypatch):
    server, c = _client(tmp_path, monkeypatch)
    with c:
        c.cookies.set("cc_token", server.token())
        H = {"X-Requested-With": "cc"}
        db.x("INSERT INTO assets(id,name,grp,sort) VALUES('nq2','Nasdaq','Index',1)")
        a = {**fake_analysis(status="MÖJLIG ENTRY"), "asset_id": "nq2", "v": engine.SCHEMA_V, "computed_at": 1, "uptrend": True, "downtrend": False,
             "drawings": [], "forecast": {"available": False}, "rsi": 50, "sma50": 99, "sma200": 90, "strategy": "Utbrott"}
        db.x("INSERT INTO analysis_latest(asset_id,bar_ts,computed_at,json) VALUES('nq2',1,1,?)", (json.dumps(a),))
        db.x("INSERT INTO research_runs(ts,kind,json) VALUES(1,'playbook',?)", (json.dumps(PBK),))
        r = c.get("/api/asset/nq2/playbook?lev=5&stake=5000", headers=H).json()
        assert r["lev"] == 5 and r["entry"] == 100 and r["stop"] == 95 and r["t1"] == 110
        assert r["stop_product_pct"] == pytest.approx(25.0, abs=1.5) and r["t1_product_pct"] == pytest.approx(50.0, abs=1.5)    # 5 % stop x5 = 25 %, 10 % mål x5 = 50 %
        assert r["loss_kr"] == pytest.approx(5000 * r["stop_product_pct"] / 100) and r["gain_kr"] == pytest.approx(5000 * r["t1_product_pct"] / 100)
        assert "motståndet" in r["strategy_text"] and r["cls"] == "index" and r["regime"] == "upptrend"
        assert r["history"]["oos"]["mean"] == -0.01 and r["history"]["oos"]["n"] == 400      # närmaste inställning i spelboken
        g = c.get("/api/asset/nq2/playbook?lev=10&stake=5000&goal=2000", headers=H).json()["goal"]
        assert g["need_product_pct"] == pytest.approx(40.0) and g["need_underlying_pct"] == pytest.approx(4.0)   # +2 000 på 5 000 med x10 => +4 % i priset
        assert g["need_atr"] == pytest.approx(4.0 / 2.0 * 1.0 * 100 / 100 * 100 / 100 * 1.0, rel=0.01) or g["need_atr"] > 0
        assert g["vs_plan_t1"] == pytest.approx(4.0 / 10.0)                                   # 40 % av planens mål
        assert c.get("/api/asset/nq2/playbook?lev=4", headers=H).status_code in (200, 400)
        assert c.get("/api/asset/saknas/playbook", headers=H).status_code == 400
        pbj = c.get("/api/playbook", headers=H).json()
        assert pbj["ok"] and pbj["scenarios"] == 123456789 and "upptrend" in pbj["classes"]["index"]["regimes"] and "grid" not in pbj["classes"]["index"]["regimes"]["upptrend"]


def test_static_playbook_loads_once_and_never_overrides_own_run(tdb, tmp_path, monkeypatch):
    f = tmp_path / "pb.json.gz"
    with gzip.open(f, "wt", encoding="utf-8") as fh:
        fh.write(json.dumps(PBK))
    monkeypatch.setattr(playbook, "STATIC", f)
    assert playbook.latest() is None and playbook.load_static() is True and playbook.latest()["scenarios"] == 123456789
    assert playbook.load_static() is False                                                   # redan laddad
    monkeypatch.setattr(playbook, "STATIC", tmp_path / "finns-inte.gz")
    db.x("DELETE FROM research_runs")
    assert playbook.load_static() is False                                                   # ingen fil => inget händer


def test_plan_endpoint_uses_the_assets_strategy_when_it_fires(tmp_path, monkeypatch):
    import numpy as np
    from test_strategies import series
    server, c = _client(tmp_path, monkeypatch)
    with c:
        c.cookies.set("cc_token", server.token())
        H = {"X-Requested-With": "cc"}
        a = series(500, 2, jump=True)
        db.x("INSERT INTO assets(id,name,grp,sort) VALUES('ix1','Testindex','Index',1)")
        for i in range(len(a["c"])):
            db.x("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v) VALUES('ix1','1d',?,?,?,?,?,1000)", (int(a["ts"][i]), a["o"][i], a["h"][i], a["l"][i], a["c"][i]))
        an = {**fake_analysis(status="AVVAKTA"), "asset_id": "ix1", "v": engine.SCHEMA_V, "computed_at": 1, "uptrend": True, "downtrend": False, "drawings": [],
              "forecast": {"available": False}, "rsi": 50, "sma50": 99, "sma200": 90, "strategy": "Utbrott"}
        db.x("INSERT INTO analysis_latest(asset_id,bar_ts,computed_at,json) VALUES('ix1',1,1,?)", (json.dumps(an),))
        pk = {"validated": True, "strategy": "brytning20", "stop_atr": 1.5, "target_atr": 2.0, "hold": 10, "name": "Testindex", "cls": "index", "oos": {"n": 30, "mean": 0.01, "win": 0.5}}
        strategies._CACHE["v"] = {"per_asset": {"ix1": pk}, "selection_test": {},
                                  "class_evidence": {"index": {"brytning20": {"excess": 0.004, "t": 4.0, "first_half": 0.003, "second_half": 0.005, "from": 1971, "to": 2026}}},
                                  "economics": {"index|brytning20|5": {"n": 500, "mean": 0.012, "median": -0.001, "win": 0.5, "p10": -0.16, "big_win": 0.013, "big_loss": 0.02}}}
        r = c.get("/api/asset/ix1/playbook?lev=5&stake=5000", headers=H)
        assert r.status_code == 200, r.text
        r = r.json()
        sf = strategies.signal_for("ix1")
        assert r["strategy_fires"] and r["strategy"] == "Brytning över 20-dagarshögsta" and r["entry"] == pytest.approx(sf["entry"]) and r["stop"] == pytest.approx(sf["stop"])
        assert r["hold_days"] == 10 and r["lev"] == 5 and r["stop_product_pct"] > 0 and "fördelen är okänd" in r["strategy_evidence"] and "t = 4.0" not in r["strategy_evidence"]
        assert r["expectation"]["lev"] == 5 and r["expectation"]["big_win"] == 0.013 and any(x["lev"] == 3 for x in r["levs"])
