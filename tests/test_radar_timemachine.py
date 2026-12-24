"""Time Machine + Radar: räkningen, säkerheten i filinläsningen och att en trasig källa aldrig stoppar affärsrutan."""
import gzip
import importlib.util
import json
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from analyst import forward, radar
from analyst import timemachine as T

CFG = {"lev_spread_pct": 0.3, "spread_pct": 0.05, "slippage_pct": 0.03, "financing_rate_pct": 4.0, "product_fee_pct": 0.5}
FREE = dict.fromkeys(CFG, 0.0)
ROOT = Path(__file__).resolve().parent.parent


def _rows(n=400, sd=0.012, drift=0.0, seed=3):
    g = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(g.normal(drift, sd, n)))
    o = np.r_[100, c[:-1]] * np.exp(g.normal(0, sd / 4, n))
    h, lo = np.maximum(o, c) * np.exp(abs(g.normal(0, sd / 3, n))), np.minimum(o, c) * np.exp(-abs(g.normal(0, sd / 3, n)))
    return [{"ts": 1_700_000_000 + i * 86400, "o": float(o[i]), "h": float(h[i]), "l": float(lo[i]), "c": float(c[i])} for i in range(n)]


def test_pure_luck_has_no_built_in_gain():
    """Ren slump utan avgifter ska ge noll i snitt – annars lovar Time Machine vinst som inte finns."""
    s = T.simulate(T.pool(_rows()), 100, 1, 1e9, 5, 1, FREE, 0.0, 40000)
    assert abs(s["ret"].mean()) < 4 * s["ret"].std() / 200
    assert T.simulate(T.pool(_rows()), 100, 97, 106, 5, 5, CFG, 0.0, 20000)["ret"].mean() < 0             # med avgifter: minus


def test_simulation_matches_forward_rules_bar_for_bar():
    """Varje simulerad bana ska ge samma utfall som framåttestets _simulate på samma staplar (gap, stop före mål, hävstång)."""
    r, hold, lev = T.pool(_rows(sd=0.02)), 5, 5
    q = (r - r[:, 3].mean()) * T.vol_scale(r)
    q -= np.log(np.exp(q[:, 3]).mean())
    d = q[np.random.default_rng(11).integers(0, len(q), size=(300, hold))]
    s = T.simulate(r, 100.0, 97.0, 104.0, hold, lev, FREE, 0.0, 300, seed=11)
    seen = set()
    for k in range(300):
        prev, o, h, lo, c = 100.0, [100.0], [100.0], [100.0], [100.0]
        for x in d[k]:
            for a, j in ((o, 0), (h, 1), (lo, 2)):
                a.append(prev * np.exp(x[j]))
            prev *= np.exp(x[3])
            c.append(prev)
        c = np.array(c)
        a = {"c": c, "o": np.array(o), "h": np.array(h), "l": np.array(lo), "atr": np.ones(6), "r": np.r_[0, c[1:] / c[:-1] - 1], "ts": np.arange(6) * 86400}
        f = forward._simulate(a, 0, 3.0, 4.0, hold, FREE)
        assert f["bars"] == s["days"][k] and f["ret"][lev] == pytest.approx(s["ret"][k], abs=1e-9)
        assert f["reason"].startswith("stop") == bool(s["stop"][k]) and f["reason"].startswith("mål") == bool(s["target"][k])
        seen.add(f["reason"])
    assert len(seen) >= 3


def _trades(mean, n=200, days=100):
    g = np.random.default_rng(5)
    return [{"state": "stängd", "cls": "index", "strategy_name": "X", "signal_ts": (i % days) * 86400, "reason": "tid", "ret": {5: float(g.normal(mean, 0.03))}} for i in range(n)]


@pytest.mark.parametrize("mean,key", [(0.08, "better"), (-0.08, "worse")])
def test_verdict_follows_real_history(mean, key):
    p = {"entry": 100, "stop": 97, "target": 106, "hold": 5, "lev": 5, "cls": "index", "strategy": "X"}
    r = T.build("a", _rows(), p, 5000, CFG, _trades(mean), n=2000, edge_ok=True)
    assert r["verdict"]["key"] == key and r["history"]["days"] == 100
    assert r["luck"]["target"] + r["luck"]["stop"] + r["luck"]["time"] == pytest.approx(1)
    assert T.build("a", _rows(), p, 5000, CFG, _trades(0.08), n=500)["verdict"]["key"] == "coin"                      # obekräftad fördel får aldrig heta "bättre"
    assert T.build("a", _rows(), {**p, "strategy": None}, 5000, CFG, None, n=500)["verdict"]["key"] == "none"
    assert T.build("a", _rows(), p, 5000, CFG, _trades(mean, 20), n=500)["verdict"]["key"] == "unknown"                # för få signaler
    json.dumps(r, allow_nan=False)


def test_refuses_without_history_or_valid_plan():
    p = {"entry": 100, "stop": 97, "target": 106, "hold": 5, "lev": 5, "cls": "index", "strategy": None}
    assert not T.build("a", _rows(60), p, 5000, CFG)["available"]
    assert not T.build("a", _rows(), {**p, "stop": 101}, 5000, CFG)["available"]


# ---------------------------------------------------------------- radar
DATES = ["2025-01-28", "2025-04-22", "2025-07-23", "2025-10-22", "2026-01-28", "2026-04-22", "2026-07-22", "2026-10-21"]


def test_next_report_estimate_and_expiry():
    assert radar.next_estimate(DATES, date(2026, 12, 24)) == date(2027, 1, 27)
    assert radar.next_estimate(DATES, date(2027, 2, 10)) is None                 # datumet passerat utan ny data => säg inget
    assert radar.next_estimate([*DATES[:-1], "2026-12-05"], date(2026, 12, 24)) is None      # bytt räkenskapsår => okänt, ingen gissning
    assert radar.next_estimate(DATES[:3], date(2026, 12, 24)) is None


def test_report_risk_only_when_it_can_hit_the_trade(monkeypatch):
    monkeypatch.setattr(radar, "_ticker", lambda a: "TSLA")
    monkeypatch.setitem(radar._D, "v", {"generated": 1, "earnings": {"TSLA": {"dates": DATES}}})
    assert radar.report_risk("t", 5, date(2026, 12, 24)) is None
    assert radar.report_risk("t", 5, date(2027, 1, 15))["level"] == "möjlig"
    assert radar.report_risk("t", 5, date(2027, 1, 22))["level"] == "trolig"
    monkeypatch.setitem(radar._D, "v", {"generated": 1, "earnings": {"TSLA": {"dates": ["skräp"] * 5}}})
    assert radar.report_risk("t", 5) is None                                     # trasig data får aldrig stoppa affärsrutan/notisen


def test_stale_quarter_is_hidden(monkeypatch):
    monkeypatch.setattr(radar, "_ticker", lambda a: "C")
    for end, shown in (("2026-09-30", True), ("2025-12-31", False)):
        monkeypatch.setitem(radar._D, "v", {"generated": 1, "earnings": {"C": {"dates": DATES, "quarter": {"end": end}}}})
        assert bool(radar.earnings("c", date(2026, 12, 24))["quarter"]) == shown


def test_rss_drops_bad_links_and_entities():
    item = "<item><title>{}</title><link>{}</link><pubDate>Thu, 24 Dec 2026 12:00:00 +0000</pubDate></item>"
    raw = "<rss><channel>" + item.format("Bra", "https://a.se/x") + item.format("Ond", "javascript:alert(1)") + item.format("Bra", "https://b.se") + "</channel></rss>"
    assert [x["title"] for x in radar._parse_rss(raw.encode())] == ["Bra"]
    with pytest.raises(ValueError):
        radar._parse_rss(b'<!DOCTYPE x [<!ENTITY a "b">]><rss/>')


def test_radar_file_is_validated(monkeypatch):
    with pytest.raises(ValueError):
        radar._parse(gzip.compress(b"[]"))
    monkeypatch.setattr(radar, "MAX_RAW", 1000)
    with pytest.raises(ValueError):
        radar._parse(gzip.compress(b" " * 5000))


def test_news_source_down_is_reported_not_raised(monkeypatch):
    monkeypatch.setattr(radar, "_ticker", lambda a: "ZZZ")
    monkeypatch.setattr(radar.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError("nere")))
    r = radar.news("z")
    assert r["items"] == [] and "kunde inte hämtas" in r["error"]


def test_shipped_radar_file_is_complete():
    d = radar._parse(radar.STATIC.read_bytes())
    assert d["scan"]["scanned"] > 300 and len(d["earnings"]) > 100 and d["congress"]["rows"]
    assert d["est_accuracy"]["within7"] > 0.9 and not d["errors"]


def test_report_dates_skip_delivery_numbers():
    """Teslas leveranssiffror kommer också som 8-K 2.02 – bara den sista före kvartalsrapporten räknas."""
    sp = importlib.util.spec_from_file_location("rr", ROOT / "scripts" / "radar_refresh.py")
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    f = {"form": ["10-Q", "8-K", "8-K"], "filingDate": ["2026-10-22", "2026-10-21", "2026-10-02"], "items": ["", "2.02,9.01", "2.02,9.01"]}
    assert m.report_dates({"filings": {"recent": f}}) == ["2026-10-21"]
    q = ["2026-10-22", "2026-07-22", "2026-04-22", "2026-01-28"]
    for day, counted in (("2027-01-02", False), ("2027-01-27", True)):            # leveranssiffror i januari nej, bokslutet ja – fast årsrapporten inte är inlämnad än
        f = {"form": ["8-K"] + ["10-Q"] * 4, "filingDate": [day, *q], "items": ["2.02", "", "", "", ""]}
        assert (day in m.report_dates({"filings": {"recent": f}})) == counted


def test_skills_are_installed_with_license():
    s = sorted((ROOT / ".claude" / "skills").glob("trader-*"))
    assert len(s) == 11 and all((x / "SKILL.md").exists() and (x / "LICENSE").exists() for x in s)
