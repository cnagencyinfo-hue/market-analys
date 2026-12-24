"""Radar: nyheter, kvartalsrapporter, kongressledamöters affärer och en skanning av hela USA-börsen.

Tunga hämtningar görs EN gång per dygn i GitHub (scripts/radar_refresh.py, med verktygen i .claude/skills/trader-*) och sparas i static_data/radar.json.gz – gratisservern orkar
inte läsa 5 900 grafer. Appen läser filen och hämtar själv den senaste versionen från det publika repot. Nyhetsrubriker hämtas direkt när du öppnar en tillgång.
Inget här är en köpsignal. Saknas data sägs det – inget fylls i."""
from __future__ import annotations

import gzip
import io
import json
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from . import config, db

STATIC = config.ROOT / "analyst" / "static_data" / "radar.json.gz"
REMOTE = "https://raw.githubusercontent.com/cnagencyinfo-hue/market-analys/main/analyst/static_data/radar.json.gz"
UA = {"User-Agent": "Mozilla/5.0 (compatible; trading-command-center/1.0)"}
MAX_GZ, MAX_RAW = 2_000_000, 20_000_000
# Skannerns mönster testade på 119 amerikanska storbolag, 1970–2026 (tools/setup_study.py): kursen 5 handelsdagar senare minus snittaktien samma dag.
# excess = hela perioden, excess2012 = sedan 2012. Dagens storbolag i efterhand (överlevnadsbias) => snarast för snällt.
SETUP_EVIDENCE = {
    "breakout_20d": {"n": 162509, "excess": -0.0017, "excess2012": -0.0005, "text": "Ingen fördel: utbrott har gått något sämre än snittet."},
    "bull_flag": {"n": 38040, "excess": 0.0003, "excess2012": 0.0007, "text": "Så litet att spreaden äter upp det."},
    "reclaim_ma20": {"n": 70689, "excess": -0.0002, "excess2012": -0.0003, "text": "Ingen fördel."},
    "oversold": {"n": 36748, "excess": 0.0044, "excess2012": 0.0005, "text": "Fungerade förr, men fördelen är i stort sett borta."},
    "oversold_bounce": {"n": 18718, "excess": 0.0015, "excess2012": -0.0011, "text": "Fungerade förr, men inte sedan 2012."},
}
EST_WINDOW = 7                              # ± dagar kring uppskattat rapportdatum (träffsäkerheten mäts i radar_refresh)
_D: dict = {"v": None}
_NEWS: dict = {}
_LOCK = threading.Lock()


# ------------------------------------------------------------------ dagsfilen
def _parse(raw: bytes) -> dict:
    if len(raw) > MAX_GZ:
        raise ValueError("radarfilen är orimligt stor")
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as f:
        body = f.read(MAX_RAW + 1)
    if len(body) > MAX_RAW:
        raise ValueError("radarfilen är orimligt stor")
    d = json.loads(body)
    if not isinstance(d, dict) or not isinstance(d.get("generated"), int):
        raise ValueError("radarfilen har fel format")
    return d


def data() -> dict:
    if _D["v"] is None:
        best = {}
        for p in (STATIC, config.DATA_DIR / "radar.json.gz"):
            try:
                d = _parse(p.read_bytes())
                if d["generated"] > best.get("generated", 0):
                    best = d
            except (OSError, ValueError, EOFError):
                continue
        _D["v"] = best
    return _D["v"]


def refresh() -> dict:
    """Hämta dagens fil från det publika repot. Misslyckas det behålls den gamla (åldern visas i appen)."""
    raw = urllib.request.urlopen(urllib.request.Request(REMOTE, headers=UA), timeout=20).read(MAX_GZ + 1)
    new = _parse(raw)
    if new["generated"] <= data().get("generated", 0):
        return {"new": False}
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        (config.DATA_DIR / "radar.json.gz").write_bytes(raw)
    except OSError:
        pass                                # full/skrivskyddad disk: använd den i minnet ändå
    _D["v"] = new
    return {"new": True}


# ------------------------------------------------------------------ rapporter
def next_estimate(dates: list[str], today: date | None = None) -> date | None:
    """Uppskattat nästa rapportdatum: samma kvartal förra året + 364 dagar. None om underlaget är för gammalt eller saknas."""
    ds = sorted(date.fromisoformat(x) for x in dates)
    if len(ds) < 4:
        return None
    today = today or date.today()
    c = [x + timedelta(364) for x in ds if 30 <= (x + timedelta(364) - ds[-1]).days <= 150]
    if not c or (min(c) - ds[-1]).days < 60:            # kortare än ett kvartal sedan förra: bolaget har bytt räkenskapsår (t.ex. FedEx 2026) och mönstret gäller inte
        return None
    return min(c) if (today - min(c)).days <= EST_WINDOW else None


def _ticker(aid: str) -> str:
    return ((db.one("SELECT yahoo FROM assets WHERE id=?", (aid,)) or {}).get("yahoo") or "").upper()


def earnings(aid: str, today: date | None = None) -> dict | None:
    e = (data().get("earnings") or {}).get(_ticker(aid))
    if not e:
        return None
    today = today or date.today()
    est = next_estimate(e.get("dates") or [], today)
    q, last = e.get("quarter"), (e.get("dates") or [None])[-1]
    if q and last and (date.fromisoformat(last) - date.fromisoformat(q["end"])).days > 100:       # SEC:s strukturerade siffror släpar: visa inte ett gammalt kvartal som det senaste
        q = None
    return {"last": (e.get("dates") or [None])[-1], "next_est": est.isoformat() if est else None, "days_to": (est - today).days if est else None, "window": EST_WINDOW,
            "quarter": q, "accuracy": data().get("est_accuracy")}


def report_risk(aid: str, hold_days: int, today: date | None = None) -> dict | None:
    """Kan bolaget rapportera medan du sitter i affären? hold_days är handelsdagar."""
    try:
        e = earnings(aid, today)
    except Exception:  # noqa: BLE001 – ett varningstillägg får aldrig stoppa affärsrutan eller notisen
        return None
    if not e or e["days_to"] is None:
        return None
    span, d = -(-hold_days * 7 // 5), e["days_to"]
    if d - EST_WINDOW > span:
        return None
    likely = d <= span
    return {"level": "trolig" if likely else "möjlig", "date": e["next_est"], "days_to": d,
            "text": f"Kvartalsrapport väntas runt {e['next_est']} (uppskattat, ±{EST_WINDOW} dagar). Kursen kan hoppa förbi ditt stop."}


# ------------------------------------------------------------------ nyheter
NEWS_SYMBOL = {"^IXIC": "QQQ", "^OMX": "EWD"}      # index utan egna rubriker: närmaste fond som har det
NEWS_TTL = 900


def _parse_rss(raw: bytes) -> list[dict]:
    if b"<!DOCTYPE" in raw[:2000] or b"<!ENTITY" in raw:                   # inga entiteter från en främmande källa
        raise ValueError("oväntat XML-format")
    out, seen = [], set()
    for it in ET.fromstring(raw).iter("item"):
        title, link = (it.findtext("title") or "").strip()[:240], (it.findtext("link") or "").strip()
        if not title or title.lower() in seen or urllib.parse.urlsplit(link).scheme not in ("http", "https"):
            continue
        try:
            ts = int(parsedate_to_datetime(it.findtext("pubDate") or "").timestamp())
        except (TypeError, ValueError):
            continue
        seen.add(title.lower())
        out.append({"title": title, "link": link[:600], "source": urllib.parse.urlsplit(link).hostname or "", "ts": ts})
    return sorted(out, key=lambda x: -x["ts"])


def news(aid: str, limit: int = 12) -> dict:
    sym = _ticker(aid)
    if not sym:
        return {"items": [], "error": "ingen nyhetskälla för tillgången"}
    sym = NEWS_SYMBOL.get(sym, sym)
    hit = _NEWS.get(sym)
    if not hit or time.time() - hit["at"] > NEWS_TTL:
        with _LOCK:
            hit = _NEWS.get(sym)
            if not hit or time.time() - hit["at"] > NEWS_TTL:
                try:
                    url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={urllib.parse.quote(sym)}&region=US&lang=en-US"
                    raw = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=10).read(1_500_000)
                    hit = {"at": time.time(), "items": _parse_rss(raw), "error": None}
                except Exception as e:  # noqa: BLE001 – källa nere: visa senast kända och säg det
                    hit = {"at": time.time() - NEWS_TTL + 120, "items": (hit or {}).get("items", []), "error": f"nyheter kunde inte hämtas ({type(e).__name__})"}
                if len(_NEWS) > 60:
                    _NEWS.clear()
                _NEWS[sym] = hit
    now = time.time()
    return {"symbol": sym, "items": [{**x, "age_s": max(0, int(now - x["ts"]))} for x in hit["items"][:limit]], "error": hit["error"]}


# ------------------------------------------------------------------ sidorna
def _own() -> dict:
    return {r["yahoo"].upper(): r["id"] for r in db.q("SELECT id,yahoo FROM assets WHERE active=1 AND yahoo IS NOT NULL")}


def for_asset(aid: str) -> dict:
    t = _ticker(aid)
    return {"news": news(aid), "earnings": earnings(aid), "congress": [x for x in (data().get("congress") or {}).get("rows", []) if t and x.get("ticker") == t][:8]}


def view() -> dict:
    d, own = data(), _own()
    if not d:
        return {"available": False}
    names = {r["id"]: r["name"] for r in db.q("SELECT id,name FROM assets")}
    rep = []
    for t, aid in own.items():
        if t in (d.get("earnings") or {}):
            e = earnings(aid)
            if e and e["days_to"] is not None and e["days_to"] <= 21:
                rep.append({"asset_id": aid, "name": names.get(aid, t), "date": e["next_est"], "days_to": e["days_to"]})
    scan, cg = dict(d.get("scan") or {}), dict(d.get("congress") or {})
    scan["evidence"] = SETUP_EVIDENCE
    scan["hits"] = [{**h, "asset_id": own.get(h["s"])} for h in scan.get("hits", [])]
    cg["rows"] = [{**r, "asset_id": own.get(r.get("ticker") or "")} for r in cg.get("rows", [])]
    return {"available": True, "generated": d["generated"], "age_h": (time.time() - d["generated"]) / 3600, "reports": sorted(rep, key=lambda x: x["days_to"]), "window": EST_WINDOW,
            "est_accuracy": d.get("est_accuracy"), "scan": scan, "congress": cg, "errors": d.get("errors") or []}
