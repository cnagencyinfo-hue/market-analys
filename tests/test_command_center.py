"""Tester för Command Center-lagret. All data här är SYNTETISK testdata (FakeMD) – ingen live-data."""
import json
import time

import numpy as np
import pytest

from analyst import config, db, positions, proposals, forecast, drawings
from analyst.analysis import evaluate, prepare
from test_analyst import synth


class FakeMD:
    def __init__(self, price=100.0, daily=None, state="LIVE"):
        self.price, self.daily, self.state = price, daily or [], state

    def asset(self, aid):
        return {"id": aid, "name": aid.upper()}

    def quote(self, aid, force=False, cache_only=False):
        return {"asset_id": aid, "price": self.price, "ts": int(time.time()), "change_pct": 0.0,
                "freshness": {"state": self.state, "label": self.state}}

    def get_bars(self, aid, tf="1d", **k):
        return {"bars": self.daily, "partial_last": False, "freshness": {"state": self.state}}

    def symbol_quote(self, s):
        return None


@pytest.fixture()
def tdb(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    db.init()
    db.x("INSERT INTO assets(id,name,grp,sort) VALUES('gold','Gold','Råvaror',1)")
    db.x("INSERT INTO assets(id,name,grp,sort) VALUES('nq','Nasdaq','Index',2)")
    return tmp_path


def M(typ, **k):
    base = {"type": typ, "lev": 5, "dir": 1, "fin_level0": 90, "ko_level": None, "ratio": 1.0, "p0": 100.0, "entry_ts": 1_000_000,
            "fin_rate": 0.0, "prod_fee": 0.0}
    base.update(k)
    return base


def bar(day, c, h=None, l=None):
    ts = 1_000_000 + day * 86400
    return {"ts": ts, "c": c, "h": h or c, "l": l or c, "o": c, "v": 0}


# ------------------------------------------------------------ produktmodeller
def test_daily_leveraged_is_compounded_not_underlying_times_leverage():
    # underliggande +10 % sedan -10 % => -1 %. Naiv x5 = -5 % (95). Daglig ombalansering ger 100*1.5*0.5 = 75.
    daily = [bar(0, 110.0), bar(1, 99.0)]
    fv = positions.fair_value(M("daily_leveraged"), 99.0, 1_000_000 + 1 * 86400, daily, partial_last=True)
    assert fv["fair"] == pytest.approx(75.0, rel=1e-6)
    assert fv["fair"] != pytest.approx(95.0)


def test_daily_leveraged_financing_and_fee_reduce_value():
    daily = [bar(0, 100.0), bar(1, 100.0)]
    a = positions.fair_value(M("daily_leveraged"), 100.0, 1_000_000 + 86400, daily, True)["fair"]
    b = positions.fair_value(M("daily_leveraged", fin_rate=5.0, prod_fee=1.0), 100.0, 1_000_000 + 86400 * 30, daily, True)["fair"]
    assert b < a == pytest.approx(100.0)


def test_mini_knockout_uses_intraday_low_and_goes_to_zero():
    daily = [bar(0, 98.0, h=101, l=91.5)]          # lågt 91,5 <= KO 92
    fv = positions.fair_value(M("mini", ko_level=92.0), 99.0, 1_000_000 + 3600, daily, False)
    assert fv["ko"] and fv["fair"] == 0.0
    fv2 = positions.fair_value(M("mini", ko_level=85.0), 99.0, 1_000_000 + 3600, daily, False)
    assert not fv2["ko"] and fv2["fair"] == pytest.approx(9.0)


def test_mini_financing_level_drifts_up_for_long():
    fv = positions.fair_value(M("mini", fin_rate=10.0), 100.0, 1_000_000 + 365 * 86400, [], False)
    assert fv["financing_level"] == pytest.approx(99.0, rel=1e-3)   # 90 * 1.10


# ----------------------------------------------------------------- affärer
def test_average_cost_and_realized(tdb):
    md = FakeMD()
    v = positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 10, "price": 100, "fees": 5, "instrument_name": "X", "ts": int(time.time()) - 500})
    pid = v["id"]
    positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 10, "price": 110, "fees": 5, "instrument_name": "X", "ts": int(time.time()) - 400})
    positions.register_real(md, {"side": "sell", "asset_id": "gold", "qty": 5, "price": 120, "fees": 3, "instrument_name": "X", "ts": int(time.time()) - 300})
    c = positions._calc(pid)
    assert c["open_qty"] == 15
    assert c["avg_cost"] == pytest.approx(105.5)
    assert c["realized"] == pytest.approx(5 * 120 - 3 - 5 * 105.5)


def test_cannot_sell_more_than_owned_or_future_trades(tdb):
    md = FakeMD()
    positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 2, "price": 10, "instrument_name": "Y", "ts": int(time.time()) - 60})
    with pytest.raises(ValueError):
        positions.register_real(md, {"side": "sell", "asset_id": "gold", "qty": 3, "price": 10, "instrument_name": "Y"})
    with pytest.raises(ValueError):
        positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 1, "price": 10, "instrument_name": "Y", "ts": int(time.time()) + 99999})


def test_real_position_without_price_shows_no_return(tdb):
    md = FakeMD(price=105.0)
    v = positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 100, "price": 25.0, "fees": 39, "instrument_name": "BULL GULD X15",
                                     "instrument_type": "daily_leveraged", "leverage": 15, "ts": int(time.time()) - 100})
    assert v["price"]["status"] == "SAKNAS"
    assert v["unrealized"] is None and v["unrealized_pct"] is None
    assert any("ingen avkastning" in w for w in v["warnings"])
    # manuell kurs -> avkastning beräknas på PRODUKTENS kurs, inte på underliggande * hävstång
    positions.add_manual_quote(v["instrument"]["id"], 26.0)
    v2 = positions.position_view(md, v["id"])
    assert v2["price"]["status"] == "MANUELL"
    assert v2["unrealized"] == pytest.approx(100 * 26.0 - (100 * 25.0 + 39))


def test_paper_and_real_never_mix_in_stats(tdb):
    md = FakeMD(price=100.0)
    p = positions.open_paper(md, "gold", 10000, order_type="market")
    assert p["mode"] == "paper" and p["state"] == "open" and p["trades"][0]["fees"] > 0
    positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 5, "price": 100, "instrument_name": "R", "ts": int(time.time()) - 60})
    sr, sp = positions.stats(md, "real"), positions.stats(md, "paper")
    assert sr["n_open"] == 1 and sp["n_open"] == 1
    assert sr["invested_open"] == pytest.approx(500) and sp["invested_open"] == pytest.approx(10000, rel=1e-6)
    assert "capital" in sp and "capital" not in sr


def test_paper_costs_are_charged_and_close_realizes_loss_at_flat_price(tdb):
    md = FakeMD(price=100.0)
    p = positions.open_paper(md, "gold", 10000, order_type="market")
    out = positions.close_paper(md, p["id"])
    assert out["state"] == "closed"
    assert out["realized"] < 0                       # spread + slippage + courtage ger förlust vid oförändrat pris
    assert out["realized"] > -100                    # men rimligt (<1 %)


def test_paper_refuses_market_order_on_stale_data(tdb):
    md = FakeMD(price=100.0, state="CACHAD")
    with pytest.raises(ValueError, match="inte aktuell"):
        positions.open_paper(md, "gold", 1000, order_type="market")


def test_paper_stake_cannot_exceed_free_capital(tdb):
    md = FakeMD()
    positions.set_paper_capital(5000)
    with pytest.raises(ValueError, match="ledigt"):
        positions.open_paper(md, "gold", 6000, order_type="market")


# ------------------------------------------------------- förslag & versioner
def fake_analysis(stop=95.0, t1=110.0, status="BEVAKA", atr=2.0, bar_ts=1):
    plan = {"entries": [{"price": 100.0, "share": 1.0}], "stop": stop, "t1": t1, "t1_src": "x", "t2": t1 + 8, "rr1": 2.0, "rr_net": 1.9, "rr2": 3.0,
            "cost_pct": 0.1, "horizon": "veckor", "horizon_bars": 20, "risk_per_unit": 5.0}
    return {"ok": True, "status": status, "score": 60.0, "close": 100.0, "atr": atr, "plan": plan, "reasons": [["Läge", 10, "x"]], "against": ["a"],
            "strategy": "Trend-pullback", "bar_ts": bar_ts, "supports": [[95.0, 3]], "resistances": [[110.0, 2]], "analysis_basis": "test",
            "forecast": {"probabilities": None}, "backtest": {"n": 0}}


def test_followed_plan_is_never_changed_silently(tdb):
    md = FakeMD(price=100.0)
    p = proposals.sync("gold", fake_analysis())
    v = positions.open_paper(md, "gold", 5000, proposal_id=p["id"], order_type="market")
    original = json.loads(db.one("SELECT plan_json FROM positions WHERE id=?", (v["id"],))["plan_json"])
    proposals.sync("gold", fake_analysis(stop=97.5, t1=112.0, bar_ts=2))            # AI ändrar sig
    row = db.one("SELECT plan_json, pending_version FROM positions WHERE id=?", (v["id"],))
    assert json.loads(row["plan_json"]) == original                                    # din plan oförändrad
    assert row["pending_version"] == 2
    vs = proposals.versions(p["id"])
    assert len(vs) == 2 and "Stop-loss" in vs[1]["reason"]                              # ändring + orsak sparad
    assert db.one("SELECT 1 FROM events WHERE kind='plan_suggestion'")
    positions.accept_pending_plan(md, v["id"])                                          # först nu när du godkänner
    new = json.loads(db.one("SELECT plan_json FROM positions WHERE id=?", (v["id"],))["plan_json"])
    assert new["plan"]["stop"] == 97.5
    assert db.one("SELECT 1 FROM events WHERE kind='plan_accepted'")


def test_unfollowed_proposal_updates_with_reason_and_small_moves_are_ignored(tdb):
    p = proposals.sync("gold", fake_analysis())
    proposals.sync("gold", fake_analysis(stop=95.2, bar_ts=2))                          # 0,2 < 0,25*ATR(2)=0,5 => ignoreras
    assert len(proposals.versions(p["id"])) == 1
    proposals.sync("gold", fake_analysis(stop=93.0, bar_ts=3))
    vs = proposals.versions(p["id"])
    assert len(vs) == 2 and vs[1]["snap"]["plan"]["stop"] == 93.0


def test_analysis_invalid_marks_proposal_and_warns_open_position(tdb):
    md = FakeMD(price=100.0)
    p = proposals.sync("gold", fake_analysis())
    v = positions.open_paper(md, "gold", 5000, proposal_id=p["id"], order_type="market")
    proposals.sync("gold", fake_analysis(status="KÖP INTE", bar_ts=2))
    assert db.one("SELECT engine_state FROM proposals WHERE id=?", (p["id"],))["engine_state"] == "UPPHÄVD"
    assert db.one("SELECT 1 FROM events WHERE kind='analysis_invalid' AND position_id=?", (v["id"],))


def test_rejected_proposal_is_not_immediately_reproposed(tdb):
    p = proposals.sync("gold", fake_analysis())
    proposals.act(p["id"], "reject")
    assert proposals.sync("gold", fake_analysis(bar_ts=2)) is None


def test_assets_are_isolated(tdb):
    a = proposals.sync("gold", fake_analysis())
    b = proposals.sync("nq", fake_analysis())
    assert a["id"] != b["id"] and a["asset_id"] == "gold" and b["asset_id"] == "nq"
    assert {p["asset_id"] for p in proposals.listing()} == {"gold", "nq"}


# -------------------------------------------------------- prognos & ritningar
def _eval(seed=32):
    d = prepare(synth(n=600, seed=seed, drift=0.0006))
    return d, evaluate(d, len(d) - 1)


def test_forecast_is_deterministic_and_well_formed():
    d, a = _eval()
    f1, f2 = forecast.build(d, a, "gold"), forecast.build(d, a, "gold")
    assert f1 == f2
    assert f1["asset_id"] == "gold" and f1["times"][0] > f1["base_ts"]
    c = f1["cone"]
    assert all(lo <= m <= hi for lo, m, hi in zip(c["p10"], c["p50"], c["p90"]))
    if f1["probabilities"]:
        p = f1["probabilities"]
        assert p["t1_first"] + p["stop_first"] <= 1 + 1e-9
        assert all(sc["kind"] == "schematic" for sc in f1["scenarios"])
    assert "inte säkra" in f1["disclaimer"]


def test_forecast_differs_per_asset_and_no_plan_means_cone_only():
    d, a = _eval()
    assert forecast.build(d, a, "gold")["cone"] != forecast.build(d, a, "nq")["cone"]
    a2 = dict(a, status="AVVAKTA")
    f = forecast.build(d, a2, "gold")
    assert f["scenarios"] == [] and f["probabilities"] is None


def test_every_drawing_carries_asset_id():
    d, a = _eval()
    out = drawings.build(d, a, "gold")
    assert out and all(x["asset_id"] == "gold" for x in out)
    ids = [x["id"] for x in out]
    assert len(ids) == len(set(ids))


# ------------------------------------------------------------------ chat
def test_chat_refs_only_reference_existing_levels(tdb):
    from analyst import chat
    d, a = _eval()
    out = drawings.build(d, a, "gold")
    ctx = {"assets_overview": [{"id": "gold", "name": "Gold", "status": a["status"], "score": a["score"], "close": a["close"], "rsi": a["rsi"], "uptrend": True,
                                "downtrend": False, "pct_from_sma200": 5.0, "rr_net": a["plan"]["rr_net"], "entry": 1, "stop": 1, "t1": 1, "t2": 1, "basis": "x"}],
           "selected": {"asset_id": "gold", "analysis": {**{k: a[k] for k in ("status", "score", "close", "atr", "rsi", "sma50", "sma200", "uptrend", "downtrend", "reasons", "against", "plan", "supports", "resistances")},
                                                         "backtest": {"n": 0}},
                        "drawings": [{k: x.get(k) for k in ("id", "kind", "label", "price", "p1", "p2")} for x in out],
                        "forecast": {"probabilities": None, "confirm": [], "invalidate": [{"id": "stop", "label": "Ogiltig", "price": 1.0}]}}}
    valid = {x["id"] for x in out}
    for q in ("Varför är guld intressant?", "Vad väntar du på?", "När ta hem vinst?", "Vad ändrar analysen?", "status"):
        text, _ = chat.rule_based(q, ctx, "gold")
        assert set(chat.REF.findall(text)) <= valid | {"stop"}


# ------------------------------------------------------------- serverskydd
def test_server_guards(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYST_NO_WORKERS", "1")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "s.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    from fastapi.testclient import TestClient
    from analyst import server
    with TestClient(server.app, base_url="http://127.0.0.1:8765") as c:
        assert c.get("/api/overview").status_code == 401
        tk = server.token()
        assert c.get("/api/overview", cookies={"cc_token": tk}).status_code == 403          # saknar X-Requested-With
        r = c.get("/api/overview", cookies={"cc_token": tk}, headers={"X-Requested-With": "cc"})
        assert r.status_code == 200
        assert c.get("/api/health", cookies={"cc_token": tk}, headers={"X-Requested-With": "cc", "Origin": "http://evil.example"}).status_code == 403
        assert c.get("/", headers={"Host": "evil.com"}).status_code == 403
        assert c.get("/", headers={"Host": "evil.com.localhost.attacker.se"}).status_code == 403
        assert c.get("/", headers={"Host": "trading.localhost:8765"}).status_code == 401          # tillåten host, saknar token
        assert c.get(f"/?token={tk}", headers={"Host": "trading.localhost:8765"}, follow_redirects=False).status_code == 303
        assert c.get("/?token=fel").status_code == 403
        assert "orderläggning" in c.get("/api/health", cookies={"cc_token": tk}, headers={"X-Requested-With": "cc"}).json()["trading"]
    assert config.HOST == "127.0.0.1"


def test_persistence_survives_restart(tdb, monkeypatch):
    p = proposals.sync("gold", fake_analysis())
    path = config.DB_PATH
    db._local.__dict__.clear()                                  # simulera ny process: ny anslutning
    assert db.one("SELECT id FROM proposals WHERE id=?", (p["id"],)) is not None
    assert proposals.versions(p["id"])[0]["snap"]["plan"]["stop"] == 95.0


def test_llm_answer_refs_are_filtered_to_real_levels(tdb, monkeypatch):
    from analyst import chat
    d, a = _eval()
    out = drawings.build(d, a, "gold")
    db.x("INSERT OR REPLACE INTO analysis_latest(asset_id,bar_ts,computed_at,json) VALUES('gold',1,?,?)",
         (db.now(), db.dumps({"ok": True, "status": a["status"], "score": a["score"], "close": a["close"], "atr": a["atr"], "rsi": a["rsi"], "sma50": a["sma50"],
                              "sma200": a["sma200"], "uptrend": True, "downtrend": False, "reasons": a["reasons"], "against": a["against"], "plan": a["plan"],
                              "supports": a["supports"], "resistances": a["resistances"], "backtest": {"n": 0}, "analysis_basis": "t", "strategy": "x",
                              "drawings": out, "forecast": {"probabilities": None, "confirm": [], "invalidate": []}})))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-nyckel")
    seen = {}
    def fake(question, ctx, hist):
        seen["ctx"] = ctx
        return "Stödet [[support_1]] håller, men [[finns_inte]] är påhittat."
    monkeypatch.setattr(chat, "ask_llm", fake)
    r = chat.answer(FakeMD(), "Varför?", "gold")
    assert r["mode"] == "LLM" and r["refs"] == ["support_1"]            # påhittad referens filtreras bort
    assert "selected" in seen["ctx"] and seen["ctx"]["selected"]["asset_id"] == "gold"
    # LLM-fel -> tydlig reservlösning, ingen krasch
    monkeypatch.setattr(chat, "ask_llm", lambda *a: (_ for _ in ()).throw(RuntimeError("nere")))
    r2 = chat.answer(FakeMD(), "Varför?", "gold")
    assert r2["mode"] == "regelbaserad" and "misslyckades" in r2["note"]


def test_freshness_labels_are_honest():
    from analyst.marketdata import freshness
    now = 2_000_000_000
    meta_open = {"price_ts": now - 660, "reg_start": now - 3600, "reg_end": now + 3600}
    f = freshness("1d", "yahoo:X", meta_open, now - 660, now, False, now=now)
    assert f["state"] == "FÖRSENAD"                       # 11 min gammal kurs är aldrig 'LIVE', även i dagsvyn
    assert freshness("5m", "yahoo:X", {**meta_open, "price_ts": now - 30}, now - 30, now, False, now=now)["state"] == "LIVE"
    assert freshness("5m", "yahoo:X", {**meta_open, "reg_start": now - 99999, "reg_end": now - 10}, now - 30, now, False, now=now)["state"] == "STÄNGD"
    assert freshness("5m", "yahoo:X", meta_open, now - 30, now, True, now=now)["state"] == "CACHAD"
    assert freshness("5m", "yahoo:X", {**meta_open, "delay_s": 900}, now - 30, now, False, now=now)["state"] == "FÖRDRÖJD"
    assert freshness("1d", "csv:f", {}, now, now, False, now=now)["state"] == "FIL"
    assert freshness("1d", "yahoo:X", {}, None, None, False, now=now)["state"] == "NO_DATA"


def test_csv_epoch_is_correct(tmp_path):
    from analyst import marketdata as m
    df = synth(n=40, seed=1)
    p = tmp_path / "a.csv"
    df.rename(columns=str.title).to_csv(p)
    out, _ = m.load_csv(str(p))
    assert out["ts"].iloc[-1] == int(df.index[-1].timestamp())      # regression: pandas 3 tidsupplösning


def test_granularity_guard_and_gap_trim():
    from analyst import marketdata as m
    day = 86400
    daily = [1_700_000_000 + k * day for k in range(60)]
    m.check_granularity(daily, "1d")                                     # ok
    monthly = [1_700_000_000 + k * 30 * day for k in range(60)]
    with pytest.raises(RuntimeError, match="grövre intervall"):
        m.check_granularity(monthly, "1d")
    m.check_granularity([1_700_000_000 + k * 300 for k in range(50)], "5m")
    rows = [{"ts": t} for t in monthly[:10]] + [{"ts": monthly[9] + 40 * day + k * day} for k in range(30)]
    kept, cut = m.consistent_suffix(rows, "1d")
    assert cut == 10 and len(kept) == 30                                   # månadsdelen kapas, dagsdelen behålls
    kept2, cut2 = m.consistent_suffix([{"ts": t} for t in daily], "1d")
    assert cut2 == 0 and len(kept2) == 60


def test_get_bars_heals_mixed_granularity_in_db(tdb):
    from analyst import marketdata as m
    base = 1_600_000_000
    for k in range(12):                                                    # skadade månadsstaplar
        db.x("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v) VALUES('gold','1d',?,1,1,1,1,0)", (base + k * 30 * 86400,))
    for k in range(40):
        db.x("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v) VALUES('gold','1d',?,1,1,1,1,0)", (base + 400 * 86400 + k * 86400,))
    db.x("INSERT INTO feed_meta(asset_id,tf,json,fetched_at,source) VALUES('gold','1d','{}',?,'csv:x')", (int(time.time()),))
    r = m.MarketData().get_bars("gold", "1d")
    assert len(r["bars"]) == 40 and r["freshness"]["trimmed_bars"] == 12


def test_public_mode_requires_strong_token_host_and_secure_cookie(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "p.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setenv("ANALYST_NO_WORKERS", "1")
    monkeypatch.setenv("ANALYST_PUBLIC", "1")
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME", "min-app.onrender.com")
    from fastapi.testclient import TestClient
    from analyst import server
    monkeypatch.delenv("ANALYST_ACCESS_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="ANALYST_ACCESS_TOKEN"):
        with TestClient(server.app, base_url="https://min-app.onrender.com"):
            pass
    monkeypatch.setenv("ANALYST_ACCESS_TOKEN", "kort")
    with pytest.raises(RuntimeError):
        with TestClient(server.app, base_url="https://min-app.onrender.com"):
            pass
    good = "x" * 12 + "Y" * 12 + "-token-"
    monkeypatch.setenv("ANALYST_ACCESS_TOKEN", good)
    server.FAILS.clear()
    with TestClient(server.app, base_url="https://min-app.onrender.com") as c:
        assert c.get("/healthz").text == "ok"                                                      # öppen men avslöjar inget
        assert c.get("/api/overview").status_code == 401
        assert c.get("/", headers={"Host": "annan.onrender.com"}).status_code == 403                # fel värdnamn
        r = c.get(f"/?token={good}", follow_redirects=False)
        assert r.status_code == 303 and "secure" in r.headers["set-cookie"].lower() and "httponly" in r.headers["set-cookie"].lower()
        c.cookies.set("cc_token", good)
        assert c.get("/api/overview", headers={"X-Requested-With": "cc"}).status_code == 200
    # brute force-skydd: efter 8 felaktiga försök spärras fler gissningar – men rätt token släpps alltid in (ingen utelåsning av ägaren)
    with TestClient(server.app, base_url="https://min-app.onrender.com") as c:
        for _ in range(8):
            assert c.get("/?token=fel", follow_redirects=False).status_code == 403
        assert c.get("/?token=fel", follow_redirects=False).status_code == 429
        assert c.get(f"/?token={good}", follow_redirects=False).status_code == 303
    server.FAILS.clear()


def test_unwritable_data_dir_falls_back_instead_of_crashing(tmp_path):
    import subprocess, sys, os
    env = {**os.environ, "ANALYST_DATA_DIR": "/proc/finns-inte/data", "PYTHONPATH": str(config.ROOT)}
    env.pop("ANALYST_DB", None)
    out = subprocess.run([sys.executable, "-c", "from analyst import config; print(config.DATA_DIR); print(bool(config.STORAGE_WARNING)); print(config.DB_PATH)"],
                         env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    lines = out.stdout.strip().splitlines()
    assert "analyst-data" in lines[-3] and lines[-2] == "True" and lines[-1].endswith("command_center.db")


def test_real_trade_from_buy_card_carries_plan(tdb):
    md = FakeMD()
    v = positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 100, "price": 12.5, "instrument_name": "BULL GULD X3", "instrument_type": "daily_leveraged",
                                     "leverage": 3, "strategy": "bb_studs", "plan": {"entry": 100, "stop": 95, "t1": 110, "hold_days": 10}, "ts": int(time.time()) - 60})
    assert v["strategy"] == "bb_studs" and v["plan"]["plan"]["t1"] == 110 and v["plan"]["plan"]["horizon_bars"] == 10
    with pytest.raises(ValueError):
        positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 1, "price": 1, "instrument_name": "Z", "plan": {"entry": 100, "stop": 105, "t1": 110}})


def test_target_and_stop_push_events_for_real_positions(tdb):
    from analyst import monitor
    md = FakeMD(price=100.0)
    positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 10, "price": 50, "instrument_name": "BULL GOLD X3", "instrument_type": "daily_leveraged", "leverage": 3,
                                 "plan": {"entry": 100, "stop": 95, "t1": 110, "hold_days": 10}, "ts": int(time.time()) - 60})
    monitor.check_positions(md)
    assert not db.q("SELECT 1 FROM events WHERE kind IN ('target_hit','stop_hit')")
    md.price = 111.0
    monitor.check_positions(md)
    ev = db.one("SELECT * FROM events WHERE kind='target_hit'")
    assert ev and ev["severity"] == "high" and "MÅL NÅTT" in ev["message"] and "Din plan säger" in ev["message"]
    md.price = 94.0
    monitor.check_positions(md)
    assert db.one("SELECT * FROM events WHERE kind='stop_hit'")["severity"] == "critical"
    monitor.check_positions(md)
    assert len(db.q("SELECT 1 FROM events WHERE kind='stop_hit'")) == 1          # en gång per affär


def test_pick_buys_accumulates_risk_and_positions(tdb):
    from analyst import risk
    c = lambda a: {"asset_id": a, "stake": 5000, "lev": 3, "loss_pct": 20.0, "risk_kr": 1000.0}
    out = risk.pick_buys([c("a"), c("b"), c("c"), c("d")])
    assert [o["allowed"] for o in out] == [True, True, True, False]
    assert "positioner" in out[3]["blocks"][0] or "risk" in out[3]["blocks"][0].lower()
    big = risk.pick_buys([{**c("a"), "risk_kr": 2500.0, "loss_pct": 50.0}, c("b")])
    assert big[0]["allowed"] is False                                         # över gräns per affär (maxförlust 1 000 kr)


def test_capital_is_single_source_for_sizing(tdb):
    from analyst import risk
    risk.set_capital(50000)
    cap, pct = risk.sizing_inputs()
    assert cap == 50000 and abs(cap * pct / 100 - 500) < 1e-6          # 1 % per affär
    p = risk.profile()
    assert p["max_open_risk"] == 1500 and p["daily_loss_limit"] == 1000
    with pytest.raises(ValueError):
        risk.set_capital(10)


def test_input_hardening_nan_and_bruteforce(tmp_path, monkeypatch):
    """Granskningsfynd: NaN/Infinity i POST, kapital/risk utan gränser, brute force-spärr som kringgicks med falsk X-Forwarded-For."""
    monkeypatch.setenv("ANALYST_NO_WORKERS", "1")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "h.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    from fastapi.testclient import TestClient
    from analyst import server
    server.FAILS.clear()
    H = {"X-Requested-With": "cc", "Content-Type": "application/json"}
    with TestClient(server.app, base_url="http://127.0.0.1:8765") as c:
        ck = {"cc_token": server.token()}
        for body in ('{"capital": NaN}', '{"capital": Infinity}', '{"capital": -Infinity}'):
            assert c.post("/api/capital", content=body, headers=H, cookies=ck).status_code == 400
        assert c.post("/api/capital", json={"capital": 1e15}, headers=H, cookies=ck).status_code == 400
        assert c.post("/api/capital", json={"capital": 50000}, headers=H, cookies=ck).status_code == 200
        assert c.post("/api/risk", json={"max_loss_per_trade": 1e30}, headers=H, cookies=ck).status_code == 400
        big = '{"x": "' + "a" * 300000 + '"}'
        assert c.post("/api/risk", content=big, headers=H, cookies=ck).status_code == 413
        # roterande X-Forwarded-For hjälper inte: det är SISTA värdet (proxyns) som räknas, och totalspärren slår till
        server.FAILS.clear()
        codes = [c.get("/?token=fel", headers={"X-Forwarded-For": f"1.2.3.{i}, 9.9.9.9"}).status_code for i in range(12)]
        assert codes[:8] == [403] * 8 and codes[8] == 429
        server.FAILS.clear()
        codes = [c.get("/?token=fel", headers={"X-Forwarded-For": f"9.9.{i}.1, 8.8.{i}.2"}).status_code for i in range(60)]
        assert 429 in codes and codes.count(403) <= 40 + 1
        server.FAILS.clear()
    from analyst import positions, risk
    for bad in (float("nan"), float("inf"), -1.0, 0.0):
        try:
            positions.register_real(None, {"side": "buy", "qty": bad, "price": 10, "asset_id": "x", "instrument_name": "t"})
            assert False
        except ValueError:
            pass
    try:
        risk.set_capital(float("nan"))
        assert False
    except ValueError:
        pass


def test_stop_alarm_warns_on_extreme_move_but_still_fires(tdb):
    """En orimlig kursrörelse (kan vara felkurs) ska inte tysta stoppalarmet men uppmana till kontroll."""
    from analyst import monitor
    class Spiky(FakeMD):
        def quote(self, aid, force=False, cache_only=False):
            q = super().quote(aid, force, cache_only)
            q["change_pct"] = -35.0
            return q
    md = Spiky(price=100.0)
    positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 10, "price": 50, "instrument_name": "BULL GOLD X3", "instrument_type": "daily_leveraged", "leverage": 3,
                                 "plan": {"entry": 100, "stop": 95, "t1": 110, "hold_days": 10}, "ts": int(time.time()) - 60})
    md.price = 60.0
    monitor.check_positions(md)
    ev = db.one("SELECT * FROM events WHERE kind='stop_hit'")
    assert ev and ev["severity"] == "critical" and "kontrollera kursen" in ev["message"]
