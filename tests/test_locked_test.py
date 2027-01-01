"""Låst framåttest, rättvis bevisning och avstängd studs på Nasdaq."""
import json

import numpy as np

from analyst import db, fair, forward, strategies
from analyst.config import load_config
from tests.test_forward import tdb  # noqa: F401

CFG = load_config()["paper"]


def _real_table():
    strategies._CACHE["v"] = None
    forward._LOCK.update(v=None, now=None)
    return strategies.table()


def _walk(seed, n=5000, drift=0.0003):
    r = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(r.normal(drift, 0.012, n)))
    o = np.r_[c[0], c[:-1]] * np.exp(r.normal(0, 0.003, n))
    d = np.arange(int(n * 1.5))
    d = d[(d + 4) % 7 < 5][:n]
    return strategies.arrays([{"ts": int(315619200 + k * 86400), "o": a, "h": max(a, b) * 1.004, "l": min(a, b) * 0.996, "c": b} for k, a, b in zip(d, o, c)])


def test_rules_are_locked():
    """RÖTT HÄR = en regel, kostnad, tillgång eller räkneregel har ändrats under testet (4 januari–6 april 2027). Ändra inte låset – ångra ändringen."""
    _real_table()
    lk = forward.lock()
    assert lk and lk["ok"], forward.rules_fingerprint()


def test_changed_rule_invalidates_the_test(monkeypatch):
    _real_table()
    monkeypatch.setitem(strategies.PROFILES, "vecka", {"bb_studs": (2.0, 4.0, 7)})
    lk = forward.lock()
    assert lk["ok"] is False
    assert forward.verdict([], lk, {"finished": True})["code"] == "OGILTIGT"
    forward._LOCK.update(v=None, now=None)


def test_bounce_is_off_for_nasdaq_only():
    t = _real_table()["per_asset"]
    for aid in ("nasdaq-100", "xixic"):
        assert [x["strategy"] for x in t[aid]["alts"]] == ["manadsskifte"] and t[aid]["strategy"] == "manadsskifte" and t[aid]["validated"]
    assert any(x["strategy"] == "bb_studs" for x in t["sp500"]["alts"])
    only = {"per_asset": {"xixic": {"validated": True, "alts": [{"strategy": "bb_studs", "stop_atr": 2, "target_atr": 3, "hold": 7}]}}}
    assert strategies.apply_off(only)["per_asset"]["xixic"]["validated"] is False


def test_verdict_follows_the_limit_and_never_says_proven():
    lk = {"ok": True, "pass": {"stop_below": -0.01, "lev": 3, "stake": 5000}}
    mk = lambda r, ts=1801180800, aid="nasdaq-100": {"cls": "index", "strategy": "manadsskifte", "state": "stängd", "signal_ts": ts, "asset_id": aid, "ret": {1: r, 3: 3 * r}}
    done, going = {"finished": True}, {"finished": False}
    assert forward.verdict([], lk, going)["code"] == "VÄNTAR"
    assert forward.verdict([mk(0.02)], lk, going)["code"] == "PÅGÅR"
    assert forward.verdict([mk(-0.02)], lk, done)["code"] == "STOPPA"
    v = forward.verdict([mk(0.02), mk(-0.01, 1801180800 + 28 * 86400, "sp500")], lk, done)
    assert v["code"] == "FORTSÄTT" and "inget bevis" in v["text"] and v["turns"] == 2 and v["nasdaq"] == {"n": 1, "kr": 300.0, "lev": 3, "stake": 5000}
    other = {**mk(-0.5), "strategy": "bb_studs"}
    assert forward.verdict([other], lk, done)["code"] == "VÄNTAR"


def test_nasdaq_hold_starts_from_last_close_before_start(tdb):  # noqa: F811
    assert forward.nasdaq_hold(0) is None
    db.x("INSERT INTO assets(id,name,grp,sort) VALUES('nasdaq-100','Nasdaq 100','Index',1)")
    for d, c in ((1, 100.0), (2, 110.0), (3, 88.0), (4, 121.0)):
        db.x("INSERT INTO bars(asset_id,tf,ts,o,h,l,c,v) VALUES('nasdaq-100','1d',?,?,?,?,?,0)", (d * 86400, c, c, c, c))
    h = forward.nasdaq_hold(2 * 86400, None, 1000)
    assert abs(h["ret"] - 0.21) < 1e-9 and abs(h["pnl"] - 210) < 1e-6 and abs(h["max_drawdown"] + 220) < 1e-6


def test_fair_measure_gives_zero_on_random_prices_and_finds_a_planted_edge():
    alt = {"strategy": "manadsskifte", "stop_atr": 2.0, "target_atr": 3.0, "hold": 3}
    W = [_walk(k) for k in range(12)]
    x = np.concatenate([fair.excess(a, alt, CFG) for a in W])
    assert abs(fair.measure(x[:, 2], x[:, 0])["t"]) < 3
    P = []
    for a in W:
        tom = np.where(strategies._cal(a)["tom"])[0]
        up = np.zeros(len(a["c"]))
        up[tom[tom + 1 < len(up)] + 1] = 0.01
        f = np.exp(np.cumsum(up))
        rows = [{"ts": int(a["ts"][i]), "o": a["o"][i] * f[i], "h": a["h"][i] * f[i] * 1.0001, "l": a["l"][i] * f[i], "c": a["c"][i] * f[i]} for i in range(len(f))]
        P.append(fair.excess(strategies.arrays(rows), alt, CFG))
    x = np.concatenate(P)
    m = fair.measure(x[:, 2], x[:, 0])
    assert m["ci"][0] > 0.004


def test_shipped_fair_numbers_and_confirmed_rule():
    g = json.loads(fair.FILE.read_text())["groups"]
    assert {"index|manadsskifte", "index|bb_studs", "aktier|bb_studs", "råvaror|djup_dipp", "nasdaq-100|manadsskifte"} <= set(g)
    assert all(v["lie_detector"]["ci"][0] <= 0 <= v["lie_detector"]["ci"][1] for v in g.values() if "lie_detector" in v)
    assert fair.confirmed(g["nasdaq-100|manadsskifte"]) is False and "Sedan 2013" in fair.text("index", "manadsskifte", "nasdaq-100", "Nasdaq 100")
    assert forward.edge_for("index", "manadsskifte", "Månadsskifte", "nasdaq-100")["confirmed"] is False
