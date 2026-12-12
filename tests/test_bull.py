"""BULL-experten (analyst/bull.py), produktavläsningen (analyst/msprod.py) och BULL-larmen (monitor.check_bull). All data är SYNTETISK."""
import datetime as dt
import time

import numpy as np
import pytest

from analyst import bull, db, hours, monitor, msprod, positions, risk
from test_command_center import FakeMD, tdb  # noqa: F401  (fixture)

TZ = hours.TZ


# ------------------------------------------------------------------ nivåer och hävstång
def test_levels_match_morgan_stanley_mechanics():
    lv = bull.levels(100.0, 10, 0.02)
    assert lv["financing"] == pytest.approx(90.0)
    assert lv["reset"] == pytest.approx(91.8)
    assert lv["reset_move_pct"] == pytest.approx(-8.2)
    assert lv["left_at_reset_pct"] == pytest.approx(18.0)            # (L − 1) × buffert = 9 × 2 %
    assert lv["wipeout_move_pct"] == pytest.approx(-10.0)
    # produktsidan BULL GULD GSCI X4 AVA: Financing 162,9415, Reset 166,21 ⇒ buffert ≈ 2 %
    assert 166.21 / 162.9415 - 1 == pytest.approx(0.02, abs=2e-4)


def test_levels_bear_and_no_leverage():
    lv = bull.levels(100.0, 5, 0.04, direction=-1)
    assert lv["financing"] == pytest.approx(120.0) and lv["reset"] == pytest.approx(115.2)
    assert lv["left_at_reset_pct"] == pytest.approx(24.0)            # (L + 1) × buffert
    assert bull.levels(100.0, 1, 0.02)["reset"] is None
    with pytest.raises(ValueError):
        bull.levels(0, 5, 0.02)


def test_effective_leverage_rises_when_price_moves_against_you():
    F = bull.levels(100.0, 10, 0.02)["financing"]
    assert bull.effective_leverage(100.0, F) == pytest.approx(10.0)
    assert bull.effective_leverage(95.0, F) == pytest.approx(19.0)  # −5 % ⇒ x19, inte x10
    assert bull.effective_leverage(105.0, F) == pytest.approx(7.0)
    assert bull.effective_leverage(89.0, F) == float("inf")
    assert bull.value_ratio(95.0, 100.0, 10) == pytest.approx(0.5)
    assert bull.value_ratio(80.0, 100.0, 10) == 0.0


def test_decay_grows_with_leverage_and_volatility():
    a = bull.decay(3, 0.01, 5)
    b = bull.decay(10, 0.01, 5)
    c = bull.decay(10, 0.02, 5)
    assert a["per_day_pct"] < b["per_day_pct"] < c["per_day_pct"]
    assert b["vol_drag_pct_day"] == pytest.approx(10 * 9 / 2 * 0.01 ** 2 * 100)
    assert bull.decay(1, 0.02, 5)["vol_drag_pct_day"] == 0.0          # utan hävstång ingen nötning, bara avgift


# ------------------------------------------------------------------ natt/helg
def test_gap_outcomes_and_reset_probability():
    g = np.r_[np.zeros(95), np.full(5, -0.10)]                        # 5 % av nätterna −10 %
    go = bull.gap_outcomes(g, 10, bull.levels(100, 10, 0.02)["reset_move_pct"])
    assert go["n"] == 100 and go["worst_pct"] == pytest.approx(-100.0)
    assert go["p_reset"] == pytest.approx(0.05)
    go3 = bull.gap_outcomes(g, 3, bull.levels(100, 3, 0.04)["reset_move_pct"])
    assert go3["worst_pct"] == pytest.approx(-30.0) and go3["p_reset"] == 0.0


def test_max_safe_leverage_respects_loss_limit():
    rng = np.random.default_rng(1)
    g = rng.normal(0, 0.01, 5000)                                    # 1-av-100 ≈ −2,3 %
    assert bull.max_safe_leverage(g, 25.0, 0.02) == 10               # x10 ≈ −23 % ≤ 25 %, x15 ≈ −35 %
    assert bull.max_safe_leverage(g, 10.0, 0.02) == 4
    assert bull.max_safe_leverage(g[:20], 25.0, 0.02) == 1.0          # för lite data: ingen hävstång godkänns


def test_sell_by_friday_evening_is_weekend_lock():
    fri = dt.datetime(2026, 12, 11, 21, 0, tzinfo=TZ)
    sb = bull.sell_by((hours.OPEN, hours.CLOSE), fri)
    assert sb["open_now"] and sb["sell_by"] == "21:45" and sb["minutes_left"] == 45 and sb["minutes_to_close"] == 60
    assert sb["weekend"] and sb["weekend_reason"] == "helg"
    assert sb["locked_hours"] == pytest.approx(58.2, abs=0.1)        # fre 22:00 → mån 08:15
    assert sb["next_open"].startswith("2026-12-14T08:15")


def test_sell_by_swedish_window_and_christmas():
    thu = dt.datetime(2026, 12, 10, 17, 0, tzinfo=TZ)
    sb = bull.sell_by((hours.DAY_OPEN, hours.DAY_CLOSE), thu)
    assert sb["sell_by"] == "17:10" and sb["minutes_left"] == 10 and not sb["weekend"]
    xmas = bull.sell_by((hours.OPEN, hours.CLOSE), dt.datetime(2026, 12, 23, 12, 0, tzinfo=TZ))
    assert xmas["weekend"] and "Julafton" in xmas["weekend_reason"] and xmas["next_open"].startswith("2026-12-28")
    closed = bull.sell_by((hours.OPEN, hours.CLOSE), dt.datetime(2026, 12, 12, 12, 0, tzinfo=TZ))   # lördag
    assert not closed["open_now"] and closed["minutes_left"] is None


def test_best_leverage_uses_out_of_sample_growth():
    tab = {"levs": [1, 2, 3, 4, 5], "cells": {
        **{f"index|manadsskifte|{L}|3|2.0": {"growth_te": g, "n": 100} for L, g in zip([1, 2, 3, 4, 5], [0.001, 0.0018, 0.0021, 0.0019, 0.001])},
        **{f"index|manadsskifte|{L}|10|2.0": {"growth_te": -0.01, "n": 100} for L in [1, 2, 3, 4, 5]},
        "index|slump|3|3|2.0": {"growth_te": 0.0004}}}
    b = bull.best_leverage(tab, "index", "manadsskifte", 2)
    assert b["hold"] == 3 and b["best"] == 3 and b["half"] == 1 and b["positive"]
    assert b["random_growth_te"] == pytest.approx(0.0004)
    bad = bull.best_leverage(tab, "index", "manadsskifte", 10)
    assert bad["best"] == 1 and not bad["positive"]
    assert bull.best_leverage(tab, "aktier", "x", 3) is None and bull.best_leverage(None, "index", "manadsskifte", 3) is None


# ------------------------------------------------------------------ produktsidan
PAGE = """<html><head><script>var x = "Financing Level 1.0 USD";</script></head><body>
<h1>BULL GULD GSCI X4 AVA</h1><ul><li>ISIN: GB00BVZV9K78</li><li>Financing Level: 160.00 USD</li></ul>
<div>Product Rebalanced - New Values: Ratio: 2.37551, Financing Level: 162.9415 USD, Reset Level: 166.21 USD</div>
<div>BID</div><div>231.400 SEK</div><div>ASK</div><div>232.100 SEK</div>
<table><tr><td>Financing Level</td><td>160.00 USD</td></tr><tr><td>Reset Level</td><td>163.20 USD</td></tr>
<tr><td>Daily Leverage</td><td>4</td></tr><tr><td>Ratio</td><td>2.30000</td></tr><tr><td>Multiplier</td><td>0.420962</td></tr>
<tr><td>Financing Spread p.a.</td><td>1.00%</td></tr></table></body></html>"""


def test_parse_product_page_prefers_latest_rebalance():
    p = msprod.parse(PAGE)
    assert p["ok"] and p["name"] == "BULL GULD GSCI X4 AVA" and p["direction"] == 1
    assert p["financing_level"] == pytest.approx(162.9415) and p["reset_level"] == pytest.approx(166.21) and p["ratio"] == pytest.approx(2.37551)
    assert p["daily_leverage"] == 4 and p["multiplier"] == pytest.approx(0.420962) and p["financing_spread_pct"] == pytest.approx(1.0)
    assert p["bid"] == pytest.approx(231.4) and p["ask"] == pytest.approx(232.1)
    assert p["buffer_pct"] == pytest.approx(2.006, abs=0.01) and not p["called"]


def test_parse_called_product_and_thousand_separators():
    p = msprod.parse("<p>BEAR DAX X2 AVA 4</p><p>Financing Level: 12,162.7913 Pt</p><p>Product Called</p><p>BID</p><p>- SEK</p>")
    assert p["financing_level"] == pytest.approx(12162.7913) and p["direction"] == -1 and p["called"] and p["bid"] is None
    assert p["daily_leverage"] == 2
    empty = msprod.parse("<p>nothing here</p>")
    assert not empty["ok"] and empty["financing_level"] is None


def test_isin_validation_blocks_anything_else():
    assert msprod.valid_isin("GB00BVZV9K78") and msprod.valid_isin("gb00bvzv9k78")
    for bad in ("", "GB00BVZV9K7", "../../etc/passwd", "GB00BVZV9K78?x=1", "https://evil", "GB00BVZV9K7X"):
        assert not msprod.valid_isin(bad)
    with pytest.raises(ValueError):
        msprod.fetch("../x")


def test_with_underlying_distance_and_reset_flag():
    p = {"financing_level": 90.0, "reset_level": 91.8, "direction": 1}
    w = msprod.with_underlying(p, 95.0)
    assert w["effective_leverage"] == pytest.approx(19.0) and w["to_reset_pct"] == pytest.approx((91.8 / 95 - 1) * 100) and not w["reset_hit"]
    assert msprod.with_underlying(p, 91.0)["reset_hit"]


# ------------------------------------------------------------------ med databas
def _bars(aid, n=400, seed=3, gap_sd=0.01):
    rng = np.random.default_rng(seed)
    c, ts0 = 100.0, 1_600_000_000
    day = 0
    for i in range(n):
        while dt.datetime.fromtimestamp(ts0 + day * 86400, dt.timezone.utc).weekday() >= 5:
            day += 1
        o = c * (1 + rng.normal(0, gap_sd))
        c = o * (1 + rng.normal(0, 0.01))
        db.x("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v,source,fetched_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
             (aid, "1d", ts0 + day * 86400, o, max(o, c) * 1.002, min(o, c) * 0.998, c, 0, "test", 0))
        day += 1


def test_gaps_split_night_and_weekend(tdb):
    _bars("gold")
    g = bull.gaps("gold")
    assert g and g["n"] == 399 and len(g["weekend"]) > 60 and len(g["night"]) > 250
    db.x("UPDATE bars SET o=NULL WHERE asset_id='gold'")
    assert bull.gaps("gold") is None                                  # utan öppningskurser: ingen gissning


def test_brief_points_and_verdict(tdb):
    _bars("nq", gap_sd=0.03)                                          # mycket stora nattgap
    fri = dt.datetime(2026, 12, 11, 20, 0, tzinfo=TZ)
    b = bull.brief("nq", "Nasdaq", "index", "Index", "^NDX", 10, 3, u_now=97.0, u_ref=100.0, max_loss_pct=25.0, now=fri)
    assert b["intraday_only"] and b["verdict"].startswith("Sälj senast 21:45")
    assert b["max_safe_leverage"] < 10 and b["reset_estimated"]
    assert b["effective_leverage"] == pytest.approx(97 / (97 - 90.0), rel=1e-6)
    assert any("återställer produkten" in p for p in b["points"]) and any("helg" in p.lower() for p in b["points"])
    b1 = bull.brief("nq", "Nasdaq", "index", "Index", "^NDX", 1, 3, u_now=97.0, u_ref=100.0, now=fri)
    assert not b1["intraday_only"] and b1["levels"] is None


def test_brief_uses_product_reset_level_when_given(tdb):
    b = bull.brief("gold", "Gold", "råvaror", "Råvaror", "GC=F", 4, 1, u_now=210.0, u_ref=217.25, reset_level=166.21, financing_level=162.9415,
                   now=dt.datetime(2026, 12, 10, 12, 0, tzinfo=TZ))
    assert not b["reset_estimated"] and b["buffer_pct"] == pytest.approx(2.006, abs=0.01)
    assert b["levels"]["reset"] == 166.21 and b["to_reset_pct"] == pytest.approx((210 / 166.21 - 1) * 100)


def test_sizing_caps_leverage_by_overnight_gaps(tdb):
    _bars("nq", gap_sd=0.05)
    risk.save_profile({"max_loss_pct_of_stake": 25, "max_leverage": 20})
    lp = {"rows": [{"lev": L, "ok": True, "loss_at_stop_pct": 2.0 * L, "gain_t1_pct": 3.0 * L} for L in (1, 2, 3)], "recommended": 3}
    z = risk.sizing("nq", "index", lp, 5000, 100000, 1.0)
    assert z["lev"] < 3 and any("nattgap" in w for w in z["why"])


class LiveMD(FakeMD):
    def __init__(self, price, ref):
        super().__init__(price=price)
        self.ref = ref

    def quote(self, aid, force=False, cache_only=False):
        q = super().quote(aid)
        q.update(ref_price=self.ref, freshness={"state": "LIVE", "label": "LIVE", "market_open": True, "age_s": 30})
        return q


def _bull_pos(md, L=10, **k):
    return positions.register_real(md, {"side": "buy", "asset_id": "gold", "qty": 100, "price": 50.0, "instrument_name": f"BULL GULD X{L} AVA",
                                        "instrument_type": "daily_leveraged", "leverage": L, "ts": int(time.time()) - 300, **k})


def _events(kind):
    return db.q("SELECT * FROM events WHERE kind=?", (kind,))


def test_check_bull_warns_before_certificate_closes(tdb):
    _bars("gold")
    md = LiveMD(100.0, 100.0)
    _bull_pos(md)
    monitor.check_bull(md, now=dt.datetime(2026, 12, 11, 21, 40, tzinfo=TZ))        # fredag 20 min före 22:00
    ev = _events("bull_close")
    assert len(ev) == 1 and "BULL STÄNGER 22:00" in ev[0]["message"] and "helg" in ev[0]["message"] and ev[0]["severity"] == "high"
    monitor.check_bull(md, now=dt.datetime(2026, 12, 11, 21, 45, tzinfo=TZ))
    assert len(_events("bull_close")) == 1                                             # samma dag: ingen dubblett
    db.x("DELETE FROM events")
    monitor.check_bull(md, now=dt.datetime(2026, 12, 10, 18, 0, tzinfo=TZ))         # långt till stängning: tyst
    assert not _events("bull_close")


def test_check_bull_reset_proximity_escalates(tdb):
    md = LiveMD(93.5, 100.0)                                                           # X10 råvara: uppskattad reset 91,8 ⇒ 20 % av avståndet kvar
    _bull_pos(md)
    monitor.check_bull(md, now=dt.datetime(2026, 12, 10, 12, 0, tzinfo=TZ))
    ev = _events("bull_reset")
    assert len(ev) == 1 and ev[0]["severity"] == "high" and "uppskattad" in ev[0]["message"]
    md.price = 92.0                                                                    # 12 % kvar ⇒ kritiskt
    monitor.check_bull(md, now=dt.datetime(2026, 12, 10, 12, 5, tzinfo=TZ))
    ev = _events("bull_reset")
    assert len(ev) == 2 and ev[-1]["severity"] == "critical" and "NÄRA ÅTERSTÄLLNING" in ev[-1]["message"]


def test_check_bull_uses_registered_reset_level_and_ignores_paper_and_plain(tdb):
    md = LiveMD(97.0, 100.0)
    _bull_pos(md, financing_level=90.0, knockout_level=96.5)                          # produktens egen nivå ligger nära ⇒ larm trots bara −3 %
    monitor.check_bull(md, now=dt.datetime(2026, 12, 10, 12, 0, tzinfo=TZ))
    ev = _events("bull_reset")
    assert ev and "uppskattad" not in ev[0]["message"]
    db.x("DELETE FROM events")
    db.x("UPDATE instruments SET type='plain'")
    monitor.check_bull(md, now=dt.datetime(2026, 12, 11, 21, 40, tzinfo=TZ))
    assert not _events("bull_close") and not _events("bull_reset")


def test_check_bull_silent_on_stale_or_closed_quote(tdb):
    md = LiveMD(92.0, 100.0)
    md.quote = lambda aid, force=False, cache_only=False: {"asset_id": aid, "price": 92.0, "ref_price": 100.0, "ts": int(time.time()),
                                                           "freshness": {"state": "STÄNGD", "market_open": False, "age_s": 30}}
    _bull_pos(md)
    monitor.check_bull(md, now=dt.datetime(2026, 12, 10, 12, 0, tzinfo=TZ))
    assert not _events("bull_reset")


def test_api_bull_endpoints_and_auth(tmp_path, monkeypatch):
    from analyst import config
    monkeypatch.setenv("ANALYST_NO_WORKERS", "1")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "s.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    from fastapi.testclient import TestClient
    from analyst import server
    with TestClient(server.app, base_url="http://127.0.0.1:8765") as c:
        assert c.get("/api/asset/gold/bull").status_code == 401                          # kräver token som allt annat
        h, ck = {"X-Requested-With": "cc"}, {"cc_token": server.token()}
        aid = db.one("SELECT id FROM assets ORDER BY sort LIMIT 1")["id"]
        r = c.get(f"/api/asset/{aid}/bull?lev=5&hold=3", cookies=ck, headers=h)
        assert r.status_code == 200, r.text
        j = r.json()
        assert j["lev"] == 5 and j["verdict"] and j["sell_by"]["close"] in ("17:25", "22:00") and j["points"]
        assert c.get("/api/asset/finnsinte/bull", cookies=ck, headers=h).status_code == 404
        assert c.get("/api/asset/x/bull?lev=0", cookies=ck, headers=h).status_code == 422
        assert c.get("/api/bull/product/..%2Fetc", cookies=ck, headers=h).status_code in (400, 404)
        assert c.get("/api/bull/product/NOTANISIN12", cookies=ck, headers=h).status_code == 400
        monkeypatch.setattr(msprod, "fetch", lambda isin, timeout=8.0: {**msprod.parse(PAGE), "isin": isin})
        r = c.get(f"/api/bull/product/GB00BVZV9K78?asset={aid}", cookies=ck, headers=h)
        assert r.status_code == 200 and r.json()["reset_level"] == pytest.approx(166.21)


def test_chat_answers_bull_questions_from_brief(tdb):
    from analyst import chat
    ctx = {"assets_overview": [{"id": "gold", "name": "Guld"}], "selected": {"asset_id": "gold", "analysis": {"status": "AVVAKTA"},
           "bull": {"lev": 5, "verdict": "Sälj senast 21:45 idag.", "points": ["Certifikatet stänger 22:00."]}}}
    t, _ = chat.rule_based("När måste jag sälja innan den stänger?", ctx, "gold")
    assert "Sälj senast 21:45" in t and "x5" in t
    t2, _ = chat.rule_based("Vad är återställningsnivå?", {"assets_overview": []}, None)
    assert t2.startswith("Återställningsnivå (Reset Level)")
    t3, _ = chat.rule_based("vad betyder hävstång", {"assets_overview": []}, None)
    assert t3.startswith("Hävstång:")
