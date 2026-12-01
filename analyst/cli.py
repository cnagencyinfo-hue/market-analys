"""CLI: scan | analyze | follow | review | watch"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from . import tracker
from .analysis import ENTRY, WATCH, analyze
from .data import DataError, get_prices
from .report import render

CONFIG = Path(__file__).resolve().parent.parent / "config.json"


def load_cfg(path=None) -> dict:
    return json.loads(Path(path or CONFIG).read_text())


def _risk(cfg, args) -> dict:
    r = dict(cfg.get("risk", {}))
    if getattr(args, "capital", None) is not None:
        r["capital"] = args.capital
    if getattr(args, "risk_pct", None) is not None:
        r["risk_pct"] = args.risk_pct
    return r


def run_one(item, risk, use_cache=True, with_bt=True):
    """Returnerar (analys|None, källa, felmeddelande|None). Färskhetskontroll sker här."""
    try:
        df, src = get_prices(item, use_cache)
    except DataError as e:
        return None, "", f"Ingen verifierad data: {e}"
    age = (pd.Timestamp.now(tz="UTC") - df.index[-1]).days
    if age > risk.get("max_age_days", 5):
        return None, src, f"Senaste bar är {age} dagar gammal ({df.index[-1]:%Y-%m-%d}) – för gammal för analys."
    try:
        return analyze(df, risk, with_bt), src, None
    except ValueError as e:
        return None, src, str(e)


def cmd_scan(args, cfg):
    risk, results, failed = _risk(cfg, args), [], []
    for item in cfg["watchlist"]:
        a, src, err = run_one(item, risk, not args.fresh)
        (failed if err else results).append((item, a, src, err))
    results.sort(key=lambda x: -x[1]["score"] if x[1] else 0)
    good = [r for r in results if r[1]["status"] in (ENTRY, WATCH)][: args.top]
    print(f"=== Skanning {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC · {len(results)} analyserade, {len(failed)} utan data ===\n")
    if not good:
        print("Avvakta – inget attraktivt läge i bevakningslistan just nu.\n")
    for item, a, src, _ in good:
        print(render(item["name"], a, src, risk), "\n")
        if args.save:
            p = tracker.add_proposal(item, a, src)
            if p:
                print(f"  → sparat för uppföljning ({p['id']})\n")
    rest = [r for r in results if r not in good]
    if rest:
        print("Övriga: " + "; ".join(f"{i['name']}: {a['status']} ({a['score']:.0f})" for i, a, _, _ in rest))
    for item, _, _, err in failed:
        print(f"⚠ {item['name']}: {err}")
    return 0 if results else 2


def cmd_analyze(args, cfg):
    risk = _risk(cfg, args)
    item = next((i for i in cfg["watchlist"] if i["name"].lower() == args.name.lower()), None)
    if args.csv:
        item = {"name": args.name, "csv": args.csv}
    if not item:
        print(f"Okänd tillgång '{args.name}'. Finns: " + ", ".join(i["name"] for i in cfg["watchlist"]))
        return 1
    a, src, err = run_one(item, risk, not args.fresh)
    if err:
        print(f"⚠ {item['name']}: {err}\nIngen analys görs utan verifierad, färsk data.")
        return 2
    print(render(item["name"], a, src, risk))
    if args.save and a["status"] in (ENTRY, WATCH):
        p = tracker.add_proposal(item, a, src)
        print(f"\n→ sparat för uppföljning ({p['id']})" if p else "\n→ det finns redan ett pågående förslag")
    return 0


def cmd_follow(args, cfg):
    items = tracker.load()
    risk, msgs = _risk(cfg, args), []
    for p in items:
        if p["state"] in tracker.CLOSED:
            continue
        try:
            df, _ = get_prices(p["item"], use_cache=not args.fresh)
            from .analysis import prepare, evaluate
            d = prepare(df)
            now = evaluate(d, len(d) - 1, risk.get("cost_pct", 0.1))
        except DataError as e:
            msgs.append(f"⚠ {p['name']}: ingen data för uppföljning ({e})")
            continue
        msgs += tracker.update(p, df, now)
    tracker.save(items)
    print("\n".join(msgs) if msgs else "Inga nya händelser.")
    print("\nPågående:", ", ".join(f"{p['name']} [{p['state']}]" for p in items if p["state"] not in tracker.CLOSED) or "–")
    return 0


def cmd_review(args, cfg):
    print(tracker.review(tracker.load()))
    return 0


def cmd_watch(args, cfg):
    while True:
        cmd_follow(args, cfg)
        args.save = True
        cmd_scan(args, cfg)
        print(f"\n(nästa körning om {args.interval} s)\n", flush=True)
        time.sleep(args.interval)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="analyst", description="AI-driven marknadsanalys (data-först, inga påhittade kurser)")
    ap.add_argument("--config")
    ap.add_argument("--fresh", action="store_true", help="ignorera cache")
    ap.add_argument("--capital", type=float)
    ap.add_argument("--risk-pct", type=float, help="risk per affär i %% av kapital (default 1)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", help="skanna bevakningslistan"); s.add_argument("--top", type=int, default=3); s.add_argument("--save", action="store_true")
    a = sub.add_parser("analyze", help="analysera en tillgång"); a.add_argument("name"); a.add_argument("--csv"); a.add_argument("--save", action="store_true")
    sub.add_parser("follow", help="uppdatera sparade förslag")
    sub.add_parser("review", help="utvärdera tidigare förslag")
    w = sub.add_parser("watch", help="kör uppföljning + skanning löpande"); w.add_argument("--interval", type=int, default=3600); w.add_argument("--top", type=int, default=3)
    args = ap.parse_args(argv)
    cfg = load_cfg(args.config)
    return {"scan": cmd_scan, "analyze": cmd_analyze, "follow": cmd_follow, "review": cmd_review, "watch": cmd_watch}[args.cmd](args, cfg)


if __name__ == "__main__":
    sys.exit(main())
