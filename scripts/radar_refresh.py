"""Bygger analyst/static_data/radar.json.gz: skanning av USA-börsen, kongressaffärer och kvartalsrapporter.
Körs dagligen av .github/workflows/intraday.yml (och går att köra för hand: PYTHONPATH=. python scripts/radar_refresh.py [scan congress earnings]).

Räknandet görs av verktygen i .claude/skills/trader-* (day-trader-skill, MIT). Varje del står för sig: går en källa ner behålls gårdagens data för den delen och felet skrivs i filen."""
import datetime as dt
import gzip
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SK = ROOT / ".claude" / "skills"
OUT = ROOT / "analyst" / "static_data" / "radar.json.gz"
UA = "trading-command-center/1.0"                         # neutralt klientnamn: inga personuppgifter skickas till SEC
KEEP_SCAN, KEEP_ROWS, CONGRESS_DAYS, MAX_PDF = 200, 300, 45, 120


def load(skill: str, mod: str):
    sp = importlib.util.spec_from_file_location(mod, SK / skill / f"{mod}.py")
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    return m


def scan(_old):
    with tempfile.TemporaryDirectory() as d:
        uni, out = f"{d}/u.txt", f"{d}/w.json"
        tool = [sys.executable, str(SK / "trader-scanner" / "scan.py")]
        subprocess.run([*tool, "universe", "--out", uni], check=True, timeout=300)
        subprocess.run([*tool, "daily", "--universe", uni, "--min-price", "5", "--min-volume", "500000", "--out", out, "--quiet", "--show", "0"], check=False, timeout=1500)
        w = json.loads(Path(out).read_text())
        names = dict(x.rstrip("\n").split("|", 1) for x in open(uni, encoding="utf-8") if "|" in x)
    if w["scanned"] < 300 or w["failed"] > 0.3 * w["universe"]:
        raise RuntimeError(f"skanningen är ofullständig ({w['scanned']} skannade, {w['failed']} misslyckade)")
    short = lambda n: n.split(" - ")[0].replace(" Common Stock", "").strip()[:60]
    return {"as_of": (w["as_of"] or "")[:10], "universe": w["universe"], "scanned": w["scanned"], "total_hits": len(w["hits"]), "filters": w["filters"],
            "hits": [{"s": h["symbol"].replace(".", "-"), "n": short(names.get(h["symbol"], h["symbol"])), "setups": h["setups"], "price": h["price"], "rsi": h["rsi"], "vol": h["volume"]} for h in w["hits"][:KEEP_SCAN]]}


def congress(old):
    ptr = load("trader-pelosi", "ptr")
    today = dt.date.today()
    since = (today - dt.timedelta(CONGRESS_DAYS)).isoformat()
    filings = []
    for y in sorted({today.year, (today - dt.timedelta(CONGRESS_DAYS)).year}):
        try:
            filings += [(y, r) for r in ptr.select(ptr.load_index(y), kind="P", since=since)]
        except Exception:  # noqa: BLE001 – nyårsdagen: årets index finns inte än
            if y != today.year:
                raise
    known = {d: v for d, v in ((old or {}).get("docs") or {}).items()}
    rows = [r for r in (old or {}).get("rows", []) if r["filed"] >= since]
    done, unread, budget = {}, 0, MAX_PDF
    with tempfile.TemporaryDirectory() as d:
        for y, f in sorted(filings, key=lambda t: t[1]["filed"], reverse=True):
            doc = str(f["doc_id"])
            if doc in known:
                done[doc] = known[doc]
                continue
            if budget <= 0:
                continue
            budget -= 1
            time.sleep(0.4)
            try:
                _, rep = ptr._fetch_and_read(doc, y, d, filed=f["filed"])
            except Exception:  # noqa: BLE001 – en trasig fil stoppar inte resten; provas igen i morgon
                continue
            if rep is None:
                raise RuntimeError("pdftotext saknas (paketet poppler-utils)")
            done[doc] = len(rep["rows"])
            for r in rep["rows"]:
                rows.append({"doc": doc, "member": f.get("name") or rep["name"], "district": f.get("district") or rep["district"], "owner": r["owner_name"], "ticker": (r["ticker"] or "").replace(".", "-").replace("/", "-") or None,
                             "asset": r["asset"][:80], "type": r["type"][:1], "date": r["date"], "filed": f["filed"], "low": r["amount_low"], "high": r["amount_high"], "option": bool(r.get("option")),
                             "late": bool(r.get("late")), "days": r.get("days_to_disclose"), "url": ptr.PTR_URL % (y, doc)})
    unread = sum(1 for v in done.values() if not v)
    rows = [r for r in rows if r["date"] and r["date"] <= r["filed"]]
    rows.sort(key=lambda r: (r["filed"], r["date"]), reverse=True)
    return {"since": since, "docs": done, "filings": len(filings), "unread": unread, "rows": rows[:KEEP_ROWS]}


def report_dates(sub: dict) -> list[str]:
    """Rapportdagar: senaste pressmeddelandet med resultat (8-K punkt 2.02) före varje 10-Q/10-K."""
    r = sub["filings"]["recent"]
    f = [(a, dt.date.fromisoformat(b), c) for a, b, c in zip(r["form"], r["filingDate"], r["items"])]
    res, out = sorted(b for a, b, c in f if a == "8-K" and "2.02" in c), set()
    for x in (b for a, b, _ in f if a in ("10-Q", "10-K")):
        p = [y for y in res if dt.timedelta(-1) <= x - y <= dt.timedelta(45)]
        out.add(max(p) if p else x)
    if out:                                              # resultatet är släppt men 10-Q dröjer: räkna in det om det ligger nära väntat datum (inte t.ex. leveranssiffror)
        last = max(out)
        exp = [x + dt.timedelta(364) for x in out if 30 <= (x + dt.timedelta(364) - last).days <= 150]
        new = [y for y in res if y > last and exp and abs((y - min(exp)).days) <= 14]
        out.update(new[:1])
    return [x.isoformat() for x in sorted(out)]


def accuracy(all_dates: list[list[str]]) -> dict:
    """Hur ofta hade uppskattningen (samma kvartal i fjol + 364 dagar) träffat inom ±7 dagar?"""
    n = ok = 0
    for ds in all_dates:
        v = [dt.date.fromisoformat(x) for x in ds]
        for i in range(4, len(v)):
            c = [x + dt.timedelta(364) for x in v[:i] if 30 <= (x + dt.timedelta(364) - v[i - 1]).days <= 150]
            if c and (min(c) - v[i - 1]).days >= 60:     # samma regel som radar.next_estimate
                n, ok = n + 1, ok + (abs((v[i] - min(c)).days) <= 7)
    return {"n": n, "within7": ok / n if n else None}


def earnings(old):
    F = load("trader-analyst", "facts")
    ft, out, bad = F.Fetcher(ua=UA, pause=0.2), dict(old or {}), []
    for t, cik in json.loads((ROOT / "scripts" / "sec_cik.json").read_text()).items():
        try:
            ds = report_dates(ft.json(F.SUBMISSIONS_URL % f"{cik:010d}", ""))
            prev = out.get(t) or {}
            q = prev.get("quarter")
            if not q or prev.get("dates", [None])[-1:] != ds[-1:] or q.get("checked", 0) < time.time() - 7 * 86400:         # siffrorna är tunga: bara vid ny rapport eller en gång i veckan
                try:
                    r = F.analyse(ft.json(F.FACTS_URL % f"{cik:010d}", ""), quarters=1)["rows"][0]
                    q = {k: r[k] for k in ("end", "revenue", "net_income", "eps_diluted", "gross_margin", "operating_margin", "revenue_yoy", "net_income_yoy", "eps_yoy", "filed", "form")}
                    q["checked"] = int(time.time())
                except (F.FactsError, IndexError, KeyError):
                    pass
            out[t] = {"dates": ds[-24:], "quarter": q}
        except Exception as e:  # noqa: BLE001
            bad.append(t)
            if len(bad) > 15:
                raise RuntimeError(f"SEC svarar inte: {e}") from e
    return out


def main(parts):
    try:
        d = json.loads(gzip.decompress(OUT.read_bytes()))
    except (OSError, ValueError):
        d = {}
    errs, ok = [], 0
    for name, fn in (("scan", scan), ("congress", congress), ("earnings", earnings)):
        if name not in parts:
            continue
        t = time.time()
        try:
            d[name] = fn(d.get(name))
            d.setdefault("updated", {})[name] = int(time.time())
            ok += 1
            print(name, "klar på", round(time.time() - t), "s", flush=True)
        except Exception as e:  # noqa: BLE001
            errs.append(name)
            print(name, "MISSLYCKADES:", type(e).__name__, e, flush=True)
    if not ok:
        return 1
    if d.get("earnings"):
        d["est_accuracy"] = accuracy([v["dates"] for v in d["earnings"].values()])
    d["errors"], d["generated"] = errs, int(time.time())
    tmp = OUT.with_suffix(".tmp")
    tmp.write_bytes(gzip.compress(json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode(), mtime=0))
    os.replace(tmp, OUT)
    print("skrev", OUT.stat().st_size, "byte")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["scan", "congress", "earnings"]))
