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
    assert sent[0].startswith("STOP NÅDD")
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
