"""Trading Command Center – lokal FastAPI-server (binder ENDAST 127.0.0.1).

Skydd: Host-kontroll (DNS-rebinding), token+cookie (SameSite=Strict), X-Requested-With på alla API-anrop,
inget CORS. Ingen orderläggning finns i systemet – bara analys, bevakning och manuell registrering.
"""
from __future__ import annotations

import asyncio
import json
from typing import Literal
import os
import secrets
import sys
import time
import numpy as np
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import threading

from . import calib, intraday, montecarlo, chat, config, forward, history, lab, leverlab, playbook, scanner, strategies, today, db, engine, events_cal, journal, monitor, notify, positions, proposals, research, risk
from . import marketdata
from .marketdata import HEALTH, TF, MarketData

WEB = Path(__file__).resolve().parent / "web"
md = MarketData()
STATE = {"workers": {}, "started": time.time()}
_ACT = {"t": 0.0}                      # senaste anrop från en människa (webbläsaren) – bakgrundsjobben viker sig för det


def bg_yield(max_wait: float = 30.0) -> None:
    """Tunga bakgrundsjobb pausar medan någon laddar sidan (på en liten server är CPU:n slut annars och sidan 'laddar för evigt')."""
    if not threading.current_thread().name.startswith("bg-"):        # gäller bara bakgrundstrådarna – aldrig en användares egen förfrågan
        return
    t0 = time.time()
    while time.time() - _ACT["t"] < 2.0 and time.time() - t0 < max_wait:
        time.sleep(0.25)


forward.YIELD = bg_yield
_HEAVY = threading.Lock()              # högst ETT tungt bakgrundsjobb i taget (två CPU-slukare + sidan = sidan får en tredjedel)


class J(JSONResponse):
    def render(self, content) -> bytes:
        return db.dumps(content).encode()


def token() -> str:
    if config.access_token():
        return config.access_token()
    p = config.DATA_DIR / ".token"
    if not p.exists():
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)        # skapas som 0600 direkt (ingen tid då andra kan läsa den)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32))
    return p.read_text().strip()


def seed_assets() -> None:
    for w in config.load_config()["watchlist"]:
        db.x("INSERT OR IGNORE INTO assets(id,name,grp,yahoo,stooq,csv,sort) VALUES(?,?,?,?,?,?,?)",
             (w["id"], w["name"], w.get("group", "Övrigt"), w.get("yahoo"), w.get("stooq"), w.get("csv"), w.get("sort", 100)))


# ---------------------------------------------------------------- bakgrundsjobb
JOB_EVERY: dict = {}


def stale_jobs(now: float | None = None) -> list[str]:
    """Jobb som inte körts på 5 × intervallet (minst 10 min) eller som hänger i mer än 20 min – t.ex. blockerad databas eller hängande nätverksanrop."""
    now = now or time.time()
    out = []
    for name, every in JOB_EVERY.items():
        w = STATE["workers"].get(name)
        run = STATE.get("running", {}).get(name)
        if run and now - run > (3600 if name == "forward" else 1200):             # den tunga värmningen kan ta lång tid på en långsam värd
            out.append(name)
        elif w and now - w["at"] > max(600, 5 * every + 300):
            out.append(name)
        elif w and name == "monitor" and w.get("fails", 0) >= 6:                  # bevakningen kraschar varje varv (t.ex. full disk): jobbet "lever" men larmar inte
            out.append(name)
    return out


LOW_PRIO = {"analysis", "forward", "intraday", "calendar", "radar"}        # tunga jobb: egen tråd som pausar medan någon laddar sidan (bg_yield). Bevakning (larm) och kurser går alltid först


def _low_prio_thread(fn):
    import concurrent.futures
    fut: concurrent.futures.Future = concurrent.futures.Future()

    def run():
        try:                                                       # OBS: ingen OS-nice – en nedprioriterad tråd som håller Pythons GIL stoppar annars alla förfrågningar (prioritetsinversion). Vi viker oss i stället själva (bg_yield).
            fut.set_result(fn())
        except BaseException as e:  # noqa: BLE001
            fut.set_exception(e)
    threading.Thread(target=run, daemon=True, name="bg-" + getattr(fn, "__name__", "job")).start()
    return asyncio.wrap_future(fut)


async def _loop(name, fn, every, start_delay=0):
    JOB_EVERY[name] = every
    await asyncio.sleep(start_delay)
    while True:
        if name in ("monitor", "quotes"):                           # även bevakning/kurser väntar några sekunder medan någon laddar sidan (larm försenas aldrig mer än ~6 s)
            w0 = time.time()
            while time.time() - _ACT["t"] < 2.0 and time.time() - w0 < 6.0:
                await asyncio.sleep(0.5)
        t = time.time()
        STATE.setdefault("running", {})[name] = t
        try:
            res = await (_low_prio_thread(fn) if name in LOW_PRIO else asyncio.to_thread(fn))
            STATE["workers"][name] = {"ok": True, "at": int(time.time()), "took": round(time.time() - t, 1), "result": res}
        except Exception as e:  # noqa: BLE001 - jobb får aldrig dö
            STATE["workers"][name] = {"ok": False, "at": int(time.time()), "error": f"{type(e).__name__}: {e}", "fails": (STATE["workers"].get(name) or {}).get("fails", 0) + 1}
        STATE["running"].pop(name, None)
        await asyncio.sleep(every)


def job_quotes():
    n = 0
    for aid in scanner.priority_batch(md):
        try:
            md.quote(aid, force=True)
            n += 1
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.2)  # skonsam mot gratiskällor
        bg_yield(1.0)
    return n


def _analysis_order() -> tuple[list[str], set]:
    """Viktigast först: Nasdaq/fokus, dina positioner och bevakningar, tillgångar med strategisignal, sedan resten. Efter en omstart (tom databas) syns då det som
    betyder något direkt i stället för att vänta på alla 220 tillgångar."""
    from . import deals
    allids = [r["id"] for r in db.q("SELECT id FROM assets WHERE active=1 ORDER BY sort")]
    held = [r["asset_id"] for r in db.q("SELECT DISTINCT asset_id FROM positions WHERE state IN ('open','PENDING')")]
    t = strategies.table() or {}
    valid = [a for a, pk in (t.get("per_asset") or {}).items() if pk.get("validated")]
    core = ["nasdaq-100", "xixic", "sp500", "guld", "silver"]
    prio = list(dict.fromkeys([*deals.FOCUS, *held, *core]))
    order = [a for a in dict.fromkeys([*prio, *valid, *allids]) if a in set(allids)]
    return order, set(a for a in prio if a in set(allids))


def job_analysis():
    out, done = {}, 0
    order, prio = _analysis_order()
    for aid in order:
        if not engine.needs_refresh(aid, 3600 if aid in prio else 2 * 3600):
            continue
        bg_yield()
        try:
            with _HEAVY:
                r = engine.enrich(engine.analyze_asset(md, aid))
                proposals.sync(aid, r)
            out[aid] = r.get("status") if r.get("ok") else "ingen analys"
        except Exception as e:  # noqa: BLE001
            out[aid] = f"fel: {e}"
        done += 1
        if done % 30 == 0:
            trim_memory()
        time.sleep(0.8)
    trim_memory()
    STATE["analysis_pass"] = STATE.get("analysis_pass", 0) + 1
    return {"analyserade": done}


def job_monitor():
    out = {}
    try:
        out = monitor.run_all(md)
        notify.watchdog(HEALTH.snapshot())
    finally:                                                    # notiser skickas även om en kontroll kraschat
        out["notify"] = notify.dispatch()
    return out


def job_intraday():
    return intraday.collect()


_FWD = {"t": 0.0, "v": None, "p": None}


def forward_cached(max_age: float = 3600) -> dict:
    """Uppspelningen tar flera sekunder – cachas och värms av bakgrundsjobbet."""
    if _FWD["v"] is None or _FWD["p"] != strategies.profile_name() or time.time() - _FWD["t"] > max_age:
        _FWD["v"], _FWD["t"], _FWD["p"] = forward.report(), time.time(), strategies.profile_name()
    return _FWD["v"]


def job_forward():
    t0 = time.time()
    while not STATE.get("analysis_pass") and time.time() - t0 < 1800:          # väntar tills första analysvarvet är klart: sidan först, tunga beräkningar sedan
        time.sleep(5)
    act = strategies.profile_name()
    # Först det som sidorna behöver (aktiv profil), sedan – efter en paus – profiljämförelse och tunga bevisrapporter. På gratisservern var allt på en gång ~50 CPU-sekunder
    # direkt efter analysvarvet, precis när du öppnar appen.
    first = [lambda: forward._trades_cached(4000, act), lambda: forward_cached(0), forward.history, lambda: forward.replay(int(time.time()) - 90 * 86400)]
    later = [forward.profile_compare_bg, lambda: forward.replay(0, days=4000), forward.evidence_report]     # profiljämförelsen räknar själv de andra profilerna, en i taget
    for k, group in enumerate((first, later)):
        if k:
            for _ in range(60):                         # 5 min andrum innan de tunga extrarapporterna
                time.sleep(5)
                bg_yield()
        for st in group:
            bg_yield()
            with _HEAVY:                                # ett steg i taget: analysjobbet släpps in emellan
                st()
            trim_memory()
    return True


def job_radar():
    from . import radar
    return radar.refresh()


def job_calendar():
    r = events_cal.refresh()
    try:
        db.prune()
    except Exception as e:  # noqa: BLE001
        db.event("monitor_error", f"Städning av databasen misslyckades: {type(e).__name__}", "low", dedupe=f"prune:{int(time.time() // 86400)}")
    return r


@asynccontextmanager
async def lifespan(app):
    if config.is_public() and (not config.access_token() or len(config.access_token()) < 24):
        raise RuntimeError("Publikt läge kräver ANALYST_ACCESS_TOKEN med minst 24 tecken (slumpad). Sätt den i Render → Environment.")
    db.init()
    try:
        proposals.cleanup_orphans()
    except Exception:  # noqa: BLE001
        pass
    try:                                                    # skadad databas ska synas (annars kör appen vidare och bevakningen kastar fel varje varv)
        qc = db.one("PRAGMA quick_check") or {}
        qv = str(next(iter(qc.values()), "ok"))
        if qv != "ok":
            config.STORAGE_WARNING = ((config.STORAGE_WARNING + " ") if config.STORAGE_WARNING else "") + f"Databasen verkar skadad ({qv[:120]}). Ladda ner säkerhetskopian (Notiser → Ladda ner säkerhetskopia) och kontrollera dina affärer."
            print("VARNING:", config.STORAGE_WARNING, flush=True)
    except Exception:  # noqa: BLE001
        pass
    seed_assets()
    try:                                                    # engångsrensning av redan lagrade orimliga staplar (felaktig splitjustering, spikar, öppning = 0)
        if not db.setting("purge_insane_v1"):
            n_del = marketdata.purge_insane()
            db.set_setting("purge_insane_v1", {"deleted": n_del, "ts": int(time.time())})
    except Exception:  # noqa: BLE001
        pass
    playbook.load_static()
    token()
    tasks = [] if os.environ.get("ANALYST_NO_WORKERS") else [
        asyncio.create_task(_loop("quotes", job_quotes, 150)), asyncio.create_task(_loop("analysis", job_analysis, 300, 5)),
        asyncio.create_task(_loop("monitor", job_monitor, 30, 20)), asyncio.create_task(_loop("calendar", job_calendar, 12 * 3600, 3)), asyncio.create_task(_loop("intraday", job_intraday, 1800, 60)), asyncio.create_task(_loop("radar", job_radar, 6 * 3600, 120)), asyncio.create_task(_loop("forward", job_forward, 3300, 45))]
    yield
    for t in tasks:
        t.cancel()


# Förfrågningar gör många korta databasanrop; varje gång släpps och återtas Pythons lås (GIL). Standard är att vänta upp till 5 ms på en tung bakgrundstråd per gång – på en
# strypt gratis-CPU blev det sekunder per sida. 0,5 ms gör att sidans trådar kommer in direkt, bakgrundsjobben förlorar nästan inget.
def trim_memory() -> None:
    """Efter tunga beräkningar: släpp fri minne till systemet (glibc behåller annars fragmenterade numpy/pandas-block). Gratis-Render har 512 MB."""
    import gc
    gc.collect()
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:  # noqa: BLE001 – inte Linux/glibc: ingen skada
        pass


try:                                                        # högst 2 minnesarenor (standard: 8 × antal kärnor) – färre trådar som strör ut minne
    import ctypes as _ct
    _ct.CDLL("libc.so.6").mallopt(-8, 2)                    # M_ARENA_MAX
except Exception:  # noqa: BLE001
    pass
sys.setswitchinterval(float(os.environ.get("ANALYST_SWITCH_INTERVAL", "0.0005")))

app = FastAPI(title="Trading Command Center", lifespan=lifespan, default_response_class=J, docs_url=None, redoc_url=None, openapi_url=None)


def _local_host(h: str) -> bool:
    """Endast loopback-namn. *.localhost löses av webbläsare till 127.0.0.1 och kan inte pekas om av en främmande domän."""
    h = h.lower()
    return h in ("127.0.0.1", "localhost") or h.endswith(".localhost") or (config.is_public() and h in config.allowed_hosts())


def _same(a: str | None, b: str) -> bool:
    return a is not None and secrets.compare_digest(a.encode(), b.encode())


FAILS: dict[str, list[float]] = {}


def _client_ip(request: Request) -> str:
    """Sista värdet i X-Forwarded-For är det som proxyn (Render) själv la till – första värdet styrs av klienten och får inte användas."""
    xff = request.headers.get("x-forwarded-for") if config.is_public() else None   # lokalt (ingen proxy) styrs headern av klienten → används inte
    return (xff.split(",")[-1].strip() if xff else (request.client.host if request.client else "?"))[:64]


def _fail_count(key: str, now_: float, add: bool = False) -> int:
    FAILS[key] = [t for t in FAILS.get(key, []) if now_ - t < 600]
    if add:
        FAILS[key].append(now_)
    if len(FAILS) > 2000:                                    # minnestak: släng utgångna poster
        for k in [k for k, v in FAILS.items() if not v or now_ - v[-1] >= 600]:
            FAILS.pop(k, None)
        if len(FAILS) > 2000:
            FAILS.clear()
    return len(FAILS[key])


def _reject_const(c):
    raise ValueError(f"ogiltigt tal i JSON: {c}")


app.add_middleware(GZipMiddleware, minimum_size=800)


@app.middleware("http")
async def guard(request: Request, call_next):
    """Alla svar – även tidiga avslag – går via samma säkerhetsheaders."""
    path = request.url.path
    if path.startswith("/api/") and path != "/healthz":
        _ACT["t"] = time.time()
    resp = await _guard(request, call_next)
    resp.headers["Cache-Control"] = "no-cache" if path.startswith("/static/") else "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-src https://s.tradingview.com; frame-ancestors 'none'; form-action 'self'; base-uri 'self'"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Frame-Options"] = "DENY"
    return resp


async def _guard(request: Request, call_next):
    path = request.url.path
    if path == "/healthz":                                   # Renders hälsokontroll: avslöjar ingenting
        if time.time() - STATE["started"] > 1800 and "monitor" in stale_jobs():      # bevakningen hänger ⇒ be Render starta om (larmen är hela poängen)
            return Response("monitor stalled", status_code=503, media_type="text/plain")
        return Response("ok", media_type="text/plain")
    host = (request.headers.get("host") or "").split(":")[0]
    if not _local_host(host):
        return Response("Forbidden host", status_code=403)
    if path.startswith("/api/") or not (path == "/" or path.startswith("/static/")):      # default-deny: allt utom startsidan (egen kontroll) och statiska filer kräver inloggning
        if not _same(request.cookies.get("cc_token"), token()):
            if request.cookies.get("cc_token"):                  # felaktig cookie räknas som felförsök (global spärr)
                ck = "cookie:" + _client_ip(request)
                if _fail_count(ck, time.time()) >= 30:
                    return JSONResponse({"detail": "för många felaktiga försök – vänta 10 minuter"}, status_code=429)
                _fail_count(ck, time.time(), add=True)
            return JSONResponse({"detail": "ej inloggad – öppna adressen med ?token=… från serverloggen"}, status_code=401)
        if path.startswith("/api/") and request.method in ("POST", "PUT", "PATCH"):
            try:
                if int(request.headers.get("content-length") or 0) > (IMPORT_MAX if path == "/api/import" else 262144):
                    return JSONResponse({"detail": "för stor förfrågan"}, status_code=413)
            except ValueError:
                return JSONResponse({"detail": "ogiltig Content-Length"}, status_code=400)
            raw = await request.body()
            if len(raw) > (IMPORT_MAX if path == "/api/import" else 262144):
                return JSONResponse({"detail": "för stor förfrågan"}, status_code=413)
            if raw.strip():
                try:
                    json.loads(raw, parse_constant=_reject_const)   # NaN/Infinity ger ogiltig JSON hos webbläsaren och förstör beräkningar
                except ValueError as e:
                    return JSONResponse({"detail": f"ogiltig JSON: {e}"}, status_code=400)
        if path.startswith("/api/") and request.headers.get("x-requested-with") != "cc":
            return JSONResponse({"detail": "saknar X-Requested-With"}, status_code=403)
        origin = request.headers.get("origin")
        if origin and not _local_host(origin.split("//")[-1].split(":")[0]):
            return JSONResponse({"detail": "otillåten origin"}, status_code=403)
    return await call_next(request)


@app.get("/")
def index(request: Request, t: str | None = None, token_q: str | None = None):
    tk = request.query_params.get("token")
    if tk:
        ip, now_ = _client_ip(request), time.time()
        if not _same(tk, token()):                                       # rätt token släpps alltid in – spärren gäller bara felaktiga försök (annars kan en främling låsa ut ägaren)
            if _fail_count(ip, now_) >= 8 or _fail_count("*", now_) >= 40:      # per IP och totalt (skydd mot roterande IP)
                raise HTTPException(429, "för många felaktiga försök – vänta 10 minuter")
            _fail_count(ip, now_, add=True)
            _fail_count("*", now_, add=True)
            raise HTTPException(403, "fel token")
        r = RedirectResponse("/", status_code=303)
        r.set_cookie("cc_token", tk, httponly=True, samesite="strict", secure=config.is_public(), max_age=86400 * 30)
        return r
    if not _same(request.cookies.get("cc_token"), token()):
        return Response("Öppna adressen med ?token=… (se serverns startutskrift eller data/.token).", status_code=401, media_type="text/plain; charset=utf-8")
    return FileResponse(WEB / "index.html")


app.mount("/static", StaticFiles(directory=WEB), name="static")


# ------------------------------------------------------------------------- API
@app.get("/api/overview")
def overview():
    items = []
    for a in db.q("SELECT * FROM assets WHERE active=1 ORDER BY sort"):
        q = md.quote(a["id"], cache_only=True)
        an = db.one("SELECT json FROM analysis_latest WHERE asset_id=?", (a["id"],))
        j = json.loads(an["json"]) if an else None
        prop = db.one("SELECT id,user_state,status FROM proposals WHERE asset_id=? AND engine_state='AKTIV' ORDER BY created_at DESC LIMIT 1", (a["id"],))
        items.append({"id": a["id"], "name": a["name"], "group": a["grp"], "price": q["price"], "change_pct": q.get("change_pct"), "currency": q.get("currency"),
                      "freshness": q["freshness"], "status": j["status"] if j and j.get("ok") else None, "score": j["score"] if j and j.get("ok") else None,
                      "proposal": prop})
    ev = db.one("SELECT COUNT(*) n FROM events WHERE ack=0 AND severity IN ('critical','high')")["n"]
    rs = research.latest()
    return {"evidence": {"verdict": rs["verdict"], "text": rs["verdict_text"], "ts": rs["ts"]} if rs else None, "assets": items, "providers": HEALTH.snapshot(), "workers": STATE["workers"], "stale_jobs": stale_jobs(), "now": int(time.time()), "version": (os.environ.get("RENDER_GIT_COMMIT") or "lokal")[:7], "alerts_unack": ev, "storage_warning": config.STORAGE_WARNING,
            "ai_mode": "LLM" if config.env("ANTHROPIC_API_KEY") else "regelbaserad"}


@app.get("/api/scanner")
def get_scanner(force: bool = False):
    return scanner.rank(md, force=force)


@app.get("/api/today")
def get_today():
    return today.build(md)


@app.get("/api/assets")
def assets():
    return db.q("SELECT id,name,grp,yahoo,stooq,csv,active FROM assets ORDER BY sort")


class AssetIn(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9\-]{2,32}$")
    name: str = Field(min_length=1, max_length=80)
    group: str = Field("Övrigt", max_length=40)
    yahoo: str | None = Field(None, max_length=40, pattern=r"^[A-Za-z0-9.\-=^_/]+$")
    stooq: str | None = Field(None, max_length=40, pattern=r"^[A-Za-z0-9.\-=^_/]+$")


@app.post("/api/assets")
def add_asset(a: AssetIn):
    if db.one("SELECT 1 FROM assets WHERE id=?", (a.id,)):
        raise HTTPException(409, "id finns redan")
    if not (a.yahoo or a.stooq):
        raise HTTPException(400, "ange yahoo- eller stooq-symbol")
    if db.one("SELECT COUNT(*) n FROM assets")["n"] >= 400:
        raise HTTPException(400, "för många tillgångar (max 400)")
    db.x("INSERT INTO assets(id,name,grp,yahoo,stooq,sort) VALUES(?,?,?,?,?,?)", (a.id, a.name, a.group, a.yahoo, a.stooq, 500))
    try:
        r = md.get_bars(a.id, "1d", force=True)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"symbolen gav ingen data: {e}")
    if r["freshness"]["state"] == "NO_DATA":
        db.x("DELETE FROM assets WHERE id=?", (a.id,))
        raise HTTPException(502, f"symbolen gav ingen data: {r['freshness'].get('errors')}")
    return {"ok": True, "id": a.id}


@app.get("/api/asset/{aid}/bars")
def bars(aid: str, tf: str = "1d", force: bool = False, limit: int | None = None):
    if tf not in TF:
        raise HTTPException(400, "okänt tf")
    lim = min(limit, 5000) if limit else {"1d": 1500, "1wk": 800}.get(tf)
    try:
        if not force and db.one("SELECT 1 AS x FROM feed_meta WHERE asset_id=? AND tf=?", (aid, tf)):
            _refresh_bg(aid, tf)                                     # visa sparad data direkt, hämta ny i bakgrunden
            return md.get_bars(aid, tf, cache_only=True, limit=lim)
        return md.get_bars(aid, tf, force=force, limit=lim)
    except KeyError:
        raise HTTPException(404, "okänd tillgång")


_BG: set = set()


def _refresh_bg(aid: str, tf: str) -> None:
    """Uppdaterar kurshistoriken i en egen tråd (om den är gammal) så att klick aldrig väntar på leverantören."""
    import threading
    key = (aid, tf)
    if key in _BG:
        return
    _BG.add(key)

    def run():
        try:
            md.get_bars(aid, tf, limit=1)
        except Exception:  # noqa: BLE001
            pass
        finally:
            _BG.discard(key)
    threading.Thread(target=run, daemon=True).start()


@app.get("/api/asset/{aid}/quote")
def quote(aid: str):
    try:
        return md.quote(aid)
    except KeyError:
        raise HTTPException(404, "okänd tillgång")


PENDING: set[str] = set()


def spawn_analysis(aid: str, force: bool = False) -> None:
    """Räknar analysen i bakgrunden (aldrig i request-vägen). En beräkning per tillgång åt gången."""
    if aid in PENDING:
        return
    PENDING.add(aid)

    def work():
        try:
            r = engine.enrich(engine.analyze_asset(md, aid, force=force))
            proposals.sync(aid, r)
        except Exception:  # noqa: BLE001
            pass
        finally:
            PENDING.discard(aid)
    threading.Thread(target=work, daemon=True).start()


@app.get("/api/asset/{aid}/analysis")
def analysis(aid: str, refresh: bool = False):
    if not md.asset(aid):
        raise HTTPException(404, "okänd tillgång")
    st = engine.stored(md, aid)
    if st is None:                                     # inget sparat än: räkna i bakgrunden och be klienten fråga igen
        spawn_analysis(aid)
        return {"ok": False, "pending": True, "asset_id": aid, "error": "Analysen beräknas i bakgrunden – visas om en liten stund."}
    if refresh:
        spawn_analysis(aid, force=True)
    r = engine.enrich(st)
    prop = proposals.sync(aid, r) if r.get("ok") else None
    r = dict(r)
    pid = prop["id"] if prop else (db.one("SELECT id FROM proposals WHERE asset_id=? AND engine_state='AKTIV' ORDER BY created_at DESC LIMIT 1", (aid,)) or {}).get("id")
    r["proposal"] = proposals.full(pid) if pid else None
    r["history"] = [proposals.full(x["id"]) for x in db.q("SELECT id FROM proposals WHERE asset_id=? ORDER BY created_at DESC LIMIT 20", (aid,))]
    r["positions"] = [positions.position_view(md, x["id"]) for x in db.q("SELECT id FROM positions WHERE asset_id=? AND state IN ('open','PENDING')", (aid,))]
    return r


@app.get("/api/proposals")
def list_proposals(active: bool = True):
    ps = proposals.listing()
    return [p for p in ps if (p["engine_state"] == "AKTIV") or not active]


@app.get("/api/proposals/{pid}")
def get_proposal(pid: str):
    p = proposals.full(pid)
    if not p:
        raise HTTPException(404)
    p["versions_full"] = proposals.versions(pid)
    return p


class ActIn(BaseModel):
    action: str


@app.post("/api/proposals/{pid}/action")
def act(pid: str, a: ActIn):
    try:
        return proposals.act(pid, a.action)
    except KeyError:
        raise HTTPException(404)
    except ValueError as e:
        raise HTTPException(400, str(e))


class InstrumentIn(BaseModel):
    name: str | None = Field(None, max_length=120)
    type: str = Field("plain", max_length=30)
    leverage: float = 1
    direction: int = 1
    financing_level: float | None = None
    knockout_level: float | None = None
    ratio: float = 1


class PaperIn(BaseModel):
    asset_id: str
    stake: float
    proposal_id: str | None = None
    instrument: InstrumentIn | None = None
    order_type: str = Field("market", max_length=10)
    limit_price: float | None = None
    note: str = Field("", max_length=500)
    override: bool = False


def _wrap(fn, *a, **k):
    try:
        return fn(*a, **k)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise HTTPException(400, "ogiltig inmatning: " + str(e)[:200])


@app.post("/api/paper/positions")
def paper_open(p: PaperIn):
    return _wrap(positions.open_paper, md, p.asset_id, p.stake, p.instrument.model_dump(exclude_none=True) if p.instrument else None,
                 p.proposal_id, p.order_type, p.limit_price, p.note, p.override)


class CapIn(BaseModel):
    capital: float


@app.get("/api/paper/account")
def paper_acct():
    return positions.paper_account()


@app.post("/api/paper/account")
def paper_cap(c: CapIn):
    return _wrap(positions.set_paper_capital, c.capital)


class CloseIn(BaseModel):
    qty: float | None = None


@app.post("/api/paper/positions/{pid}/close")
def paper_close(pid: int, c: CloseIn):
    return _wrap(positions.close_paper, md, pid, c.qty)


class RealIn(BaseModel):
    side: str
    asset_id: str
    qty: float
    price: float
    fees: float = 0
    ts: int | None = None
    broker: str = Field("Avanza", max_length=40)
    instrument_id: int | None = None
    instrument_name: str | None = Field(None, max_length=120)
    ticker: str | None = Field(None, max_length=40)
    isin: str | None = Field(None, max_length=20)
    instrument_type: str = Field("plain", max_length=30)
    direction: int = 1
    leverage: float = 1
    financing_level: float | None = None
    knockout_level: float | None = None
    ratio: float = 1
    price_symbol: str | None = Field(None, max_length=40)
    proposal_id: str | None = Field(None, max_length=60)
    underlying_price: float | None = None
    note: str = Field("", max_length=500)
    plan: dict | None = None            # från KÖPLÄGE-kortet: {entry, stop, t1, t2, hold_days}
    allow_duplicate: bool = False
    strategy: str | None = Field(None, max_length=80)


@app.post("/api/real/trades")
def real_trade(r: RealIn):
    d = r.model_dump()
    if not d["instrument_id"] and not d["instrument_name"]:
        raise HTTPException(400, "ange instrumentets namn")
    return _wrap(positions.register_real, md, d)


@app.delete("/api/real/trades/{tid}")
def real_trade_delete(tid: int):
    return _wrap(positions.delete_real_trade, md, tid)


@app.get("/api/positions")
def list_positions(mode: str, state: str | None = None):
    if mode not in ("paper", "real"):
        raise HTTPException(400, "mode")
    rows = db.q("SELECT id FROM positions WHERE mode=? ORDER BY opened_at DESC", (mode,))
    out = [positions.position_view(md, r["id"]) for r in rows]
    return [p for p in out if not state or p["state"] == state]


@app.post("/api/positions/{pid}/accept-plan")
def accept_plan(pid: int):
    return _wrap(positions.accept_pending_plan, md, pid)


@app.post("/api/positions/{pid}/dismiss-plan")
def dismiss_plan(pid: int):
    positions.dismiss_pending_plan(pid)
    return {"ok": True}


class QuoteIn(BaseModel):
    price: float
    ts: int | None = None


@app.post("/api/instruments/{iid}/quote")
def manual_quote(iid: int, q: QuoteIn):
    return _wrap(lambda: (positions.add_manual_quote(iid, q.price, q.ts), {"ok": True})[1])


@app.get("/api/stats")
def get_stats(mode: str):
    return _wrap(positions.stats, md, mode)


@app.get("/api/events")
def events(limit: int = Query(60, ge=1, le=300)):
    return db.q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (min(limit, 300),))


@app.post("/api/events/ack")
def ack():
    db.x("UPDATE events SET ack=1 WHERE ack=0")
    return {"ok": True}


class ChatIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    asset_id: str | None = None


CHAT_TIMES: list[float] = []


@app.post("/api/chat")
def chat_ep(c: ChatIn):
    """Max 20 frågor per minut (ett anrop kan gå till en betald LLM-tjänst)."""
    now_ = time.time()
    CHAT_TIMES[:] = [t for t in CHAT_TIMES if now_ - t < 60]
    if len(CHAT_TIMES) >= 20:
        raise HTTPException(429, "För många frågor på kort tid – vänta en minut.")
    CHAT_TIMES.append(now_)
    return chat.answer(md, c.question, c.asset_id)


@app.get("/api/glossary")
def glossary():
    return {"terms": {k: {"title": v[0], "text": v[1]} for k, v in chat.GLOSSARY.items()}, "aliases": chat.ALIASES,
            "status": {k: {"icon": v[0], "head": v[1], "text": v[2]} for k, v in chat.STATUS_PLAIN.items()}}


@app.get("/api/chat/history")
def chat_hist(asset_id: str | None = None):
    rows = db.q("SELECT ts,asset_id,role,content,refs,mode FROM chat ORDER BY id DESC LIMIT 60")
    return rows[::-1]


@app.post("/api/logout")
def logout():
    """Rensar inloggningskakan i den här webbläsaren (token byts genom att ändra ANALYST_ACCESS_TOKEN i Render)."""
    r = Response(status_code=204)
    r.delete_cookie("cc_token", path="/", httponly=True, samesite="strict", secure=config.is_public())
    return r


BACKUP_TABLES = ("positions", "trades", "instruments", "paper_account", "proposals", "plan_versions", "settings", "journal", "events", "decisions", "lessons", "bull_products")
IMPORT_MAX = 8 * 1024 * 1024


@app.post("/api/import")
async def import_backup(request: Request):
    """Läser in en säkerhetskopia (från /api/export) efter en omstart. Fyller bara på: befintliga rader skrivs aldrig över (samma id/nyckel hoppas över),
    utom inställningar som ersätts av kopians värden. Händelserna tas med så att redan skickade notiser inte skickas igen. Kolumner och tabeller valideras mot den egna databasen."""
    raw = await request.body()
    try:
        data = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "Filen är inte en giltig säkerhetskopia (JSON).")
    if not isinstance(data, dict) or data.get("app") != "trading-command-center" or not isinstance(data.get("tables"), dict):
        raise HTTPException(400, "Det här är inte en säkerhetskopia från Command Center.")
    res = {}
    with db.tx() as c:
        for t in BACKUP_TABLES:
            rows = data["tables"].get(t)
            if not isinstance(rows, list):
                continue
            cols = {r["name"] for r in c.execute(f"PRAGMA table_info({t})").fetchall()}
            n = 0
            for r in rows:
                if not isinstance(r, dict):
                    continue
                r = {k: v for k, v in r.items() if k in cols and (v is None or isinstance(v, (int, float, str)))}
                if not r:
                    continue
                if t == "settings" and r.get("key") in ("ntfy_topic",):
                    continue
                verb = "INSERT OR REPLACE" if t == "settings" else "INSERT OR IGNORE"
                cur = c.execute(f"{verb} INTO {t}({','.join(r)}) VALUES({','.join('?' * len(r))})", tuple(r.values()))
                n += max(cur.rowcount, 0)
            res[t] = n
    return {"ok": True, "inserted": res, "exported_at": data.get("exported_at")}


@app.get("/api/export")
def export_backup():
    """Säkerhetskopia av ALLT du själv skapat (affärer, positioner, förslag, inställningar, journal). Marknadsdata ingår inte (hämtas om).
    Gratis Render glömmer filer vid omstart – spara en kopia efter varje registrerad affär."""
    out = {"app": "trading-command-center", "exported_at": int(time.time()), "storage_warning": config.STORAGE_WARNING, "tables": {}}
    for t in BACKUP_TABLES:
        where = " WHERE profile NOT LIKE 'hist:%'" if t == "decisions" else ""            # historikraderna (~30 000) räknas om med 'backfill' och ingår inte
        rows = db.q(f"SELECT * FROM {t}{where}" + (" ORDER BY id DESC LIMIT 2000" if t == "events" else ""))
        out["tables"][t] = rows
    return J(out, headers={"Content-Disposition": f'attachment; filename="command-center-backup-{time.strftime("%Y%m%d-%H%M", time.gmtime())}.json"'})


@app.get("/api/tv/{asset_id}")
def tv_chart(asset_id: str, interval: str = "15"):
    """Adress till det gratis inbäddade TradingView-diagrammet för tillgången (bara visning – analys och larm använder egna datakällor)."""
    from . import tv
    a = db.one("SELECT yahoo FROM assets WHERE id=?", (asset_id,))
    sym = tv.symbol(a["yahoo"]) if a else None
    if not sym:
        raise HTTPException(404, "TradingView har inget gratisdiagram för den här tillgången")
    return {"symbol": sym, "embed": tv.embed_url(sym, interval), "page": tv.page_url(sym)}


@app.get("/api/memory")
def memory_view(limit: int = Query(50, ge=1, le=200)):
    """Beständigt minne: rekommendationer (med marknadsläge vid beslutet), utfall och lärdomar + sammanfattning med osäkerhet."""
    from . import memory
    return {**memory.recent(limit), "summary": memory.summary()}


@app.get("/api/memory/log")
def memory_log(asset_id: str = Query("nasdaq-100", max_length=60), limit: int = Query(30, ge=1, le=200)):
    """Loggbok: varje signal (automatiskt loggad), status, utfall och dina egna affärer."""
    from . import memory
    return memory.focus_log(asset_id, limit)


@app.get("/api/memory/search")
def memory_search(q: str = Query("", max_length=100)):
    from . import memory
    return memory.search(q)


@app.get("/api/memory/analyze")
def memory_analyze(strategy: str | None = Query(None, max_length=40)):
    """Vad skiljer vinnare från förlorare i historiken? (per strategi, korrigerat för många tester; se 'note')."""
    from . import memory
    return {**memory.analyze(strategy), "history_trades": memory.hist_count()}


@app.get("/api/memory/similar/{asset_id}")
def memory_similar(asset_id: str):
    from . import memory
    return memory.similar(asset_id) or {"n": 0, "note": "För lite historik för tillgången."}


_backfill = {"running": False, "last": None}


@app.post("/api/memory/backfill")
def memory_backfill(body: dict | None = None):
    """Fyll minnet med strategiernas historiska affärer. Tar en halv till flera minuter på liten server, därför i bakgrundstråd med låg prioritet; en körning åt gången."""
    import threading
    from . import memory
    if _backfill["running"]:
        return {"started": False, "running": True, "last": _backfill["last"]}

    def job():
        try:
            os.nice(10)
        except Exception:  # noqa: BLE001
            pass
        try:
            _backfill["last"] = {**memory.backfill(), "done": int(time.time())}
        except Exception as e:  # noqa: BLE001
            _backfill["last"] = {"error": type(e).__name__}
        finally:
            _backfill["running"] = False
    _backfill["running"] = True
    threading.Thread(target=job, daemon=True, name="memory-backfill").start()
    return {"started": True, "running": True}


@app.get("/api/memory/backfill")
def memory_backfill_status():
    from . import memory
    return {"running": _backfill["running"], "last": _backfill["last"], "history_trades": memory.hist_count()}


@app.post("/api/memory/lesson")
def memory_lesson(body: dict):
    from . import memory
    return _wrap(lambda b: {"id": memory.add_lesson(str(b.get("text", "")), b.get("asset_id") if isinstance(b.get("asset_id"), str) else None)}, body)


@app.get("/api/venue")
def venue():
    """Är certifikatens handelsplats öppen just nu? (svensk tid + svenska helgdagar; ingen orderfunktion)"""
    from . import hours
    return hours.status()


@app.get("/api/health")
def health():
    return {"providers": HEALTH.snapshot(), "workers": STATE["workers"], "stale_jobs": stale_jobs(), "uptime_s": int(time.time() - STATE["started"]),
            "db": config.DB_PATH.name, "trading": "ingen orderläggning finns – bara analys, bevakning och manuell registrering"}


# ----------------------------------------------------------- risk / storlek
@app.get("/api/risk")
def get_risk():
    return {"profile": risk.profile(), "defaults": risk.DEFAULTS, "real": risk.limits_status("real"), "paper": risk.limits_status("paper")}


@app.post("/api/risk")
def set_risk(body: dict):
    return _wrap(risk.save_profile, body)


@app.post("/api/capital")
def set_capital(body: dict):
    try:
        prof = risk.set_capital(body.get("capital"))
    except (ValueError, TypeError):
        raise HTTPException(400, "ogiltigt kapital – ange ett tal mellan 1 000 och 1 000 000 000 kr")
    strategies._SIG_CACHE.clear()
    return prof


@app.get("/api/risk/gate")
def risk_gate(mode: Literal["paper", "real"], asset_id: str, stake: float | None = Query(None, gt=0, le=1e9, allow_inf_nan=False), lev: float = Query(1, ge=1, le=50, allow_inf_nan=False), loss_pct: float | None = Query(None, ge=0, le=100, allow_inf_nan=False)):
    return risk.gate(mode, asset_id, stake, lev, loss_pct)


@app.get("/api/asset/{aid}/history")
def asset_history(aid: str):
    if not md.asset(aid):
        raise HTTPException(404, "okänd tillgång")
    return history.build(aid)


STRATEGY_TEXT = {"Utbrott": "Köp när priset stänger över motståndet. Stop strax under utbrottsnivån.",
                 "Stödåterhämtning": "Köp vid återtest av stödet. Stop strax under stödet.",
                 "Trend-pullback": "Köp efter en liten nedgång i en upptrend. Stop under senaste botten.",
                 "Trendvändning": "Köp när fallet bromsar (RSI vänder upp). Mindre insats – lägre träffsäkerhet.",
                 "Övrigt": "Följ planens nivåer. Stop och mål gäller oavsett vad du tror."}


_TTL: dict = {}


def _ttl(seconds: float):
    """Kort cache för tunga, per-läge-beräknade svar (samma argument + samma riskprofil => samma svar). Fel cachas aldrig. Hindrar att samma plan räknas om flera gånger per minut."""
    import functools

    def deco(fn):
        @functools.wraps(fn)
        def wrap(*a, **k):
            try:
                key = (fn.__name__, repr(a), repr(sorted(k.items())), strategies.profile_name(), json.dumps(risk.profile(), sort_keys=True, default=str))
            except Exception:  # noqa: BLE001
                return fn(*a, **k)
            hit = _TTL.get(key)
            if hit and time.time() - hit[0] < seconds:
                return hit[1]
            res = fn(*a, **k)
            if len(_TTL) > 300:
                _TTL.clear()
            _TTL[key] = (time.time(), res)
            return res
        return wrap
    return deco


@app.get("/api/asset/{aid}/playbook")
@_ttl(45)
def asset_playbook(aid: str, lev: int | None = Query(None, ge=1, le=50), stake: float = Query(5000, gt=0, le=1e9, allow_inf_nan=False), goal: float | None = Query(None, gt=0, le=1e9, allow_inf_nan=False)):
    """Konkret plan i produktens termer + vad liknande affärer historiskt gett (spelboken). Tillgångens egen strategi går före motorns plan."""
    a = md and engine.stored(md, aid)
    if not a or not a.get("ok"):
        raise HTTPException(400, "ingen analys än")
    a = engine.enrich(a)
    sf = strategies.signal_for(aid)
    sfire = bool(sf and sf.get("fires"))
    prof = risk.profile()
    if sfire:
        pl = strategies.plan_of(sf)
        lp = risk.product_table(aid, pl, sf["atr"], sf["hold"], prof)
        atr, hold, e = sf["atr"], sf["hold"], sf["entry"]
        blocked = bool(a.get("new_blocked"))
    else:
        lp = a.get("leverage_plan")
        blocked = bool(a.get("new_blocked"))
        if not lp:
            raise HTTPException(400, "ingen aktiv plan just nu")
        pl, atr = a["plan"], a["atr"]
        hold, e = pl.get("horizon_bars", 10), pl["entries"][0]["price"]
    if blocked:
        raise HTTPException(400, "ingen aktiv plan just nu")
    grp0 = (db.one("SELECT grp FROM assets WHERE id=?", (aid,)) or {"grp": ""})["grp"]
    cap_, rpct_ = risk.sizing_inputs()
    szg = risk.sizing(aid, playbook.asset_class(grp0), lp, stake, cap_, rpct_)
    L = lev or szg["lev"]
    row = next((r for r in lp["rows"] if r["lev"] == L), None)
    if not row:
        raise HTTPException(400, "okänd hävstång")
    grp = (db.one("SELECT grp FROM assets WHERE id=?", (aid,)) or {"grp": ""})["grp"]
    cls, regime = playbook.asset_class(grp), ("upptrend" if a.get("uptrend") else "alla")
    pbk = playbook.latest()
    plan_stat = playbook.lookup(pbk, cls, regime, L, (e - pl["stop"]) / atr, (pl["t1"] - e) / atr, hold)
    pk = strategies.for_asset(aid)
    strat_name = sf["name"] if sf else (a.get("strategy") or "Övrigt")
    strat_text = (sf["rule"] if sf else STRATEGY_TEXT.get(a.get("strategy") or "Övrigt", STRATEGY_TEXT["Övrigt"]))
    out = {"asset_id": aid, "lev": L, "recommended": lp["recommended"], "stake": stake, "entry": e, "stop": pl["stop"], "t1": pl["t1"], "t2": pl["t2"], "hold_days": hold,
           "stop_product_pct": row["loss_at_stop_pct"], "t1_product_pct": row["gain_t1_pct"], "ok_rules": row["ok"], "reasons": row["reasons"], "levs": lp["rows"], "sizing": szg,
           "loss_kr": stake * row["loss_at_stop_pct"] / 100, "gain_kr": stake * row["gain_t1_pct"] / 100,
           "strategy": strat_name, "strategy_text": strat_text, "strategy_fires": sfire, "regime": (sf or {}).get("regime"), "strategy_blocked": (sf or {}).get("blocked"), "strategy_health": ((sf or {}).get("health") if sfire else None), "strategy_evidence": strategies.evidence_text(pk, sf["strategy"], aid) if (pk and sfire) else None,
           "expectation": strategies.expectation(cls, sf["strategy"], L) if sfire else None,
           "timing": forward.time_to_target(cls, strat_name),
           "track": forward.track_record(cls, strat_name, L) if sfire else None,
           "history": plan_stat, "cls": cls, "regime": regime, "playbook_available": bool(pbk)}
    try:
        out["bull"] = _bull_brief(aid, L, hold, (sf or {}).get("strategy") if sfire else None)
    except Exception:  # noqa: BLE001 – expertrutan får aldrig ta ned planen
        out["bull"] = None
    if goal and goal > 0:
        need_prod = goal / stake * 100                              # % som krävs i produkten
        need_und = need_prod / L                                    # % i underliggande
        out["goal"] = {"kr": goal, "need_product_pct": need_prod, "need_underlying_pct": need_und, "need_atr": (e * need_und / 100) / atr,
                       "vs_plan_t1": need_und / max(1e-9, abs(pl["t1"] / e - 1) * 100),
                       "history": playbook.lookup(pbk, cls, regime, L, (e - pl["stop"]) / atr, (e * need_und / 100) / atr, hold)}
    return out


@app.get("/api/asset/{aid}/timemachine")
@_ttl(45)
def asset_timemachine(aid: str, lev: int | None = Query(None, ge=1, le=50), stake: float | None = Query(None, gt=0, le=1e9, allow_inf_nan=False)):
    """Spela upp den aktuella planen 10 000 gånger (simulering) och jämför med strategins riktiga signaler. Lägger ingen order."""
    from . import timemachine
    p = asset_playbook(aid, lev=lev, stake=stake or 5000.0, goal=None)
    rows = db.q("SELECT ts,o,h,l,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts DESC LIMIT 2600", (aid,))[::-1]
    rows, _ = marketdata.consistent_suffix(rows, "1d")
    tr = forward._trades_cached(1095, compute=False) if p["strategy_fires"] else None
    ed = forward.edge_for(p["cls"], (strategies.signal_for(aid) or {}).get("strategy"), p["strategy"], aid) if p["strategy_fires"] else None
    plan = {"entry": p["entry"], "stop": p["stop"], "target": p["t1"], "hold": p["hold_days"], "lev": p["lev"], "cls": p["cls"], "strategy": p["strategy"] if p["strategy_fires"] else None}
    out = timemachine.build(aid, rows, plan, float(stake or p["sizing"]["stake"]), config.load_config()["paper"], tr, edge_ok=bool(ed and ed["confirmed"]))
    return {**out, "asset_id": aid, "strategy": p["strategy"], "signal": p["strategy_fires"], "history_pending": bool(p["strategy_fires"] and tr is None)}


@app.get("/api/asset/{aid}/news")
def asset_news(aid: str):
    """Rubriker, rapporter och kongressaffärer för en tillgång."""
    from . import radar
    if not db.one("SELECT 1 x FROM assets WHERE id=?", (aid,)):
        raise HTTPException(404, "okänd tillgång")
    return radar.for_asset(aid)


@app.get("/api/radar")
def radar_view():
    from . import radar
    return radar.view()


class BullIn(BaseModel):
    asset_id: str = Field(max_length=60)
    name: str = Field(max_length=80)
    leverage: float = Field(gt=1, le=50, allow_inf_nan=False)
    bid: float | None = Field(None, gt=0, le=1e9, allow_inf_nan=False)
    ask: float | None = Field(None, gt=0, le=1e9, allow_inf_nan=False)
    spread_pct: float | None = Field(None, ge=0, lt=100, allow_inf_nan=False)
    isin: str | None = Field(None, max_length=12)
    note: str | None = Field(None, max_length=200)


@app.get("/api/bulls/{asset_id}")
def bulls_rank(asset_id: str):
    """Vilken BULL är bäst för dagens plan? Rankar produkter du själv lagt in (inget hämtas från Avanza)."""
    from . import bullrank
    return bullrank.rank(asset_id)


@app.post("/api/bulls")
def bulls_add(b: BullIn):
    from . import bullrank
    _wrap(lambda: bullrank.add(b.asset_id, b.name, b.leverage, b.bid, b.ask, b.spread_pct, b.isin, b.note))
    return bullrank.rank(b.asset_id)


@app.delete("/api/bulls/{pid}")
def bulls_del(pid: int):
    from . import bullrank
    aid = (db.one("SELECT asset_id FROM bull_products WHERE id=?", (pid,)) or {}).get("asset_id")
    bullrank.remove(pid)
    return bullrank.rank(aid) if aid else {"ok": True}


@app.get("/api/focus")
def focus_view():
    """Nasdaq i fokus: status nu, nästa kända signaldag och historik (in-sample)."""
    from . import deals
    return deals.focus(md)


class FocusIn(BaseModel):
    mode: str = Field(pattern="^(nasdaq|alla)$")


@app.post("/api/focus/mode")
def focus_mode_set(f: FocusIn):
    from . import deals
    db.set_setting("focus_mode", f.mode)
    return {"mode": deals.focus_mode()}


@app.get("/api/nasdaq/day")
def nasdaq_day():
    """Nasdaq-dagen: 10 000 uppspelningar av resten av dagen på sparade 5-minutersstaplar, med facit. Ingen köpsignal."""
    from . import nasdaqday
    return nasdaqday.view()


class OverrideIn(BaseModel):
    asset_id: str = Field(max_length=60)
    name: str = Field(max_length=80)
    leverage: float = Field(gt=1, le=50, allow_inf_nan=False)
    reasons: list[str] = Field(default_factory=list, max_length=10)


@app.post("/api/bulls/override")
def bulls_override(o: OverrideIn):
    """Du väljer en produkt som bryter mot dina regler. Det loggas (händelse + lärdom) så att utfallet kan jämföras med de som följde reglerna. Inget köps."""
    from . import memory
    why = "; ".join(r[:120] for r in o.reasons) or "okänd"
    msg = f"Regelavvikelse vald av dig: {o.name} (x{o.leverage:g}) – {why}"
    db.event("override", msg, "low", asset_id=o.asset_id)
    return {"ok": True, "lesson_id": _wrap(memory.add_lesson, msg, o.asset_id, "avvikelse")}


@app.get("/api/deals")
def deals_today():
    """Dagens bästa affärer: samma urval som köpnotiserna (en lista, en sanning)."""
    from . import deals
    return deals.build(md)


@app.get("/api/buy/queue")
@_ttl(20)
def buy_queue(ids: str):
    """Vilka av köplägena får du köpa nu enligt dina riskregler (ackumulerat, mest volatila först)? Samma urval som köpnotiserna."""
    from . import hours
    cands, closed = [], []
    for aid in [x for x in ids.split(",") if x][:12]:
        try:
            p = asset_playbook(aid, lev=None, stake=5000.0, goal=None)
        except HTTPException:
            continue
        sf = strategies.signal_for(aid) or {}
        prio = sf["atr"] / sf["entry"] * 100 if sf.get("fires") else 0.0
        tr = hours.tradable(md, aid, live=False)
        if not tr["ok"]:                                                                             # stängd marknad tar inte plats i kön och räknas inte in i risken
            closed.append({"asset_id": aid, "allowed": False, "blocks": tr["reasons"]})
            continue
        cands.append({"asset_id": aid, "stake": p["sizing"]["stake"], "lev": p["lev"], "loss_pct": p["stop_product_pct"], "risk_kr": p["sizing"]["risk_kr"], "prio": prio})
    cands.sort(key=lambda c: -c["prio"])
    return [{"asset_id": c["asset_id"], "allowed": c["allowed"], "blocks": c["blocks"]} for c in risk.pick_buys(cands)] + closed


@app.get("/api/profile")
def get_profile():
    return forward.profile_compare_bg()


@app.post("/api/profile")
def set_profile(body: dict):
    name = body.get("profile")
    if not isinstance(name, str) or name not in strategies.PROFILES:
        raise HTTPException(400, "okänd profil")
    db.set_setting("trade_profile", name)
    strategies._SIG_CACHE.clear()
    return forward.profile_compare_bg()


@app.get("/api/stats/evidence")
def stats_evidence():
    return forward.evidence_report()


_RCACHE: dict = {}


@app.get("/api/forward/replay")
def forward_replay(since: str = "start"):
    """Alla köplägen sedan teststart (eller N dagar bakåt) uppspelade i kronor på ditt kapital."""
    w = forward.window()
    if since == "all":
        ts, days = 0, 4000
    else:
        if since != "start":
            try:
                n_days = int(max(7, min(int(since), 1100)))
            except (TypeError, ValueError):
                raise HTTPException(400, "since måste vara 'start', 'all' eller antal dagar")
        ts, days = (w["start_ts"] if since == "start" else int(time.time()) - n_days * 86400), 1095
    from . import risk as _risk
    key = (ts if ts == 0 else ts // 3600, days, _risk.sizing_inputs(), json.dumps(_risk.profile(), sort_keys=True, default=str), strategies.profile_name(), int(time.time() // 900))
    out = _RCACHE.get(key)
    if out is None:                                       # tung (24 kontrollkörningar): spara 15 min
        if len(_RCACHE) > 8:
            _RCACHE.clear()
        out = _RCACHE[key] = forward.replay(ts, days=days)
    out = dict(out)
    out["before_start"] = ts < w["start_ts"]
    out["start"] = w["start"]
    return out


@app.get("/api/forward")
def get_forward():
    """Framåttest: signaler uppspelade sedan startdatumet, utvärderade per klass/strategi/hävstång."""
    r = dict(forward_cached())
    r["trades"] = [{k: v for k, v in x.items() if k in ("name", "cls", "strategy_name", "signal_ts", "state", "reason", "bars", "ret", "entry", "stop", "target", "hold", "asset_id")} for x in r["trades"][-80:]]
    return r


_EXEC_LOCK = threading.Lock()


@app.get("/api/execlab")
def exec_lab():
    """Utförandelabbet: samma signal, 400 sätt att köpa/gå ur, hela historiken, walk-forward. Single-flight och cachat per timme (några sekunder att räkna)."""
    from . import execlab
    with _EXEC_LOCK:
        return execlab.report()


@app.get("/api/forward/autopsy")
def forward_autopsy():
    """Varje köpläge i testfönstret: samma signal med olika köp (ingång/utgång) och en faktabaserad beskrivning av vad charten gjorde."""
    from . import autopsy
    r = dict(forward_cached())
    return {"window": r["window"], **autopsy.window_report(r["trades"])}


@app.get("/api/intraday")
def api_intraday():
    return {"pilot": intraday.table(), "collect": intraday.status(), "stored": intraday.evaluate_stored("NQ=F")}


@app.get("/api/montecarlo")
def api_montecarlo(key: str = "aktier|bb_studs", lev: int = Query(3, ge=1, le=50), frac: float = Query(0.2, gt=0, le=1, allow_inf_nan=False), n: int = Query(30, ge=1, le=500)):
    t = montecarlo.table()
    if not t:
        raise HTTPException(404, "Monte Carlo-underlaget är inte beräknat än")
    d = (t.get("samples") or {}).get(f"{key}|{lev}")
    if not d:
        raise HTTPException(400, "okänd kombination")
    frac = min(max(frac, 0.01), 1.0); n = min(max(int(n), 5), 200)
    r, m = np.array(d["r"]), np.array(d["m"])
    return {"key": key, "lev": lev, "trades_in_sample": len(r), "iid": montecarlo.simulate(r, frac, n, 10000),
            "block": montecarlo.simulate(r, frac, n, 4000, months=m), "note": t.get("note"),
            "options": montecarlo.options()}


@app.get("/api/calib")
def api_calib():
    t = calib.table()
    if not t:
        raise HTTPException(404, "Kalibreringen är inte beräknad än")
    return t


@app.get("/api/leverlab")
def api_lab():
    t = leverlab.table()
    if not t:
        raise HTTPException(404, "Lärlabbet är inte beräknat än")
    return t


@app.get("/api/history")
def get_history(days: int = Query(365, ge=1, le=4000), lev: int = Query(5, ge=1, le=50), stake: float = Query(5000, gt=0, le=1e9, allow_inf_nan=False), max_open: int = Query(5, ge=1, le=50)):
    """Historik: uppspelade köplägen med vinster/förluster i kronor (in-sample, se note)."""
    return forward.history(days, lev, max(100.0, stake), max(1, min(int(max_open), 50)))


@app.get("/api/strategies")
def get_strategies():
    t = strategies.table()
    if not t:
        return {"ok": False}
    return {"ok": True, **{k: t[k] for k in ("ts", "assets", "validated", "trades", "strategies", "selection_test", "by_strategy", "note")}}


@app.get("/api/playbook")
def get_playbook():
    pbk = playbook.latest()
    if not pbk:
        return {"ok": False}
    return {"ok": True, "ts": pbk["ts"], "scenarios": pbk["scenarios"], "assets": pbk["assets"], "note": pbk["note"], "levs": pbk["levs"],
            "classes": {c: {"assets": v["assets"], "from": v["from"], "to": v["to"], "regimes": {r: {"split": g["split"], "best": g["best"]} for r, g in v["regimes"].items()}} for c, v in pbk["classes"].items()}}


@app.get("/api/asset/{aid}/leverage")
def leverage(aid: str, max_loss: float | None = Query(None, gt=0, le=1e9, allow_inf_nan=False), lev: float | None = Query(None, ge=1, le=50, allow_inf_nan=False)):
    a = engine.enrich(engine.analyze_asset(md, aid))
    if not a.get("ok") or "leverage_plan" not in a:
        raise HTTPException(400, "ingen aktiv plan att räkna hävstång på")
    out = {"table": a["leverage_plan"], "asset_id": aid}
    if max_loss:
        row = next((r for r in a["leverage_plan"]["rows"] if r["lev"] == (lev or a["leverage_plan"]["recommended"])), None)
        acct = positions.paper_account()
        free = acct["capital"] + positions._realized_total("paper") - positions._open_cost("paper")
        out["sizing"] = {**risk.size_from_max_loss(max_loss, row["loss_at_stop_pct"], free, risk.profile(), row["lev"]), "lev": row["lev"], "loss_at_stop_pct": row["loss_at_stop_pct"]}
    return out


def _bull_brief(aid: str, L: float, hold: int, skey: str | None = None, reset_level: float | None = None, financing_level: float | None = None) -> dict:
    """BULL-expertens bedömning för en tillgång och hävstång (se bull.py). Kursen tas ur cachen – ingen nätverksväntan i förfrågan."""
    from . import bull
    a = db.one("SELECT name,grp,yahoo FROM assets WHERE id=?", (aid,))
    if not a:
        raise HTTPException(404, "okänd tillgång")
    u = ref = None
    try:
        q = md.quote(aid, cache_only=True) if md else {}
        u, ref = q.get("price"), q.get("ref_price") or q.get("price")
    except Exception:  # noqa: BLE001 – utan kurs blir det en bedömning utan nivåer, aldrig ett fel
        pass
    return bull.brief(aid, a["name"], playbook.asset_class(a["grp"]), a["grp"], a["yahoo"], float(L), int(hold), u_now=u, u_ref=ref,
                      max_loss_pct=float(risk.profile()["max_loss_pct_of_stake"]), reset_level=reset_level, financing_level=financing_level, strategy_key=skey)


@app.get("/api/asset/{aid}/bull")
def asset_bull(aid: str, lev: float = Query(3, ge=1, le=50, allow_inf_nan=False), hold: int = Query(1, ge=0, le=60),
               reset_level: float | None = Query(None, gt=0, le=1e9, allow_inf_nan=False), financing_level: float | None = Query(None, gt=0, le=1e9, allow_inf_nan=False)):
    """Hävstångsexperten: sälj-senast-tid före certifikatets stängning, natt-/helgrisk, återställningsnivå, nötning och historiskt bästa hävstång."""
    sf = strategies.signal_for(aid) or {}
    return _bull_brief(aid, lev, hold, sf.get("strategy"), reset_level, financing_level)


@app.get("/api/bull/product/{isin}")
def bull_product(isin: str, asset: str | None = None):
    """Produktens egna nyckeltal från Morgan Stanleys produktsida (Financing/Reset Level, ratio, köp/sälj, uppsagd?) + avstånd med aktuell kurs."""
    from . import msprod
    if not msprod.valid_isin(isin):
        raise HTTPException(400, "ogiltigt ISIN (12 tecken, t.ex. GB00BVZV9K78)")
    try:
        p = msprod.fetch(isin)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"kunde inte läsa produktsidan just nu ({type(e).__name__}) – öppna produkten hos Avanza") from e
    if not p.get("ok"):
        return {**p, "note": "Sidan gick att hämta men nyckeltalen kunde inte läsas – kontrollera produkten hos Avanza."}
    u = None
    if asset:
        try:
            u = (md.quote(asset, cache_only=True) or {}).get("price") if md else None
        except Exception:  # noqa: BLE001
            u = None
    out = msprod.with_underlying(p, u)
    out["note"] = "Nivåerna är i underliggande tillgångens valuta. Kontrollera att appens kurs gäller samma underliggande (terminer kan skilja från spot)."
    return out


# ------------------------------------------------------------------ kalender
@app.get("/api/calendar")
def get_calendar(days: int = 30):
    return events_cal.upcoming(24 * days)


class CalIn(BaseModel):
    ts: int
    name: str
    impact: str = "high"


@app.post("/api/calendar")
def add_cal(c: CalIn):
    events_cal._add(c.ts, c.name, "manuell", c.impact, "användare", 1)
    return {"ok": True}


@app.post("/api/calendar/refresh")
def cal_refresh():
    return events_cal.refresh()


@app.post("/api/calendar/{cid}/verify")
def cal_verify(cid: int):
    db.x("UPDATE calendar SET verified=1, source='bekräftad av användare' WHERE id=?", (cid,))
    return {"ok": True}


@app.delete("/api/calendar/{cid}")
def cal_del(cid: int):
    db.x("DELETE FROM calendar WHERE id=?", (cid,))
    return {"ok": True}


# ------------------------------------------------------------------- journal
@app.get("/api/journal")
def get_journal():
    return {"entries": journal.listing(), "summary": journal.summary(), "emotions": journal.EMOTIONS}


@app.post("/api/journal")
def add_journal(body: dict):
    return _wrap(journal.add, body)


# ------------------------------------------------------------------- notiser
@app.get("/api/notify")
def notify_status():
    return {"channels": notify.channels(), "public": config.is_public(), "env_topic": bool(os.environ.get("NTFY_TOPIC")), "topic": notify.ntfy_topic(), "server": config.env("NTFY_SERVER", "https://ntfy.sh"), "recent": db.q("SELECT * FROM notify_log ORDER BY id DESC LIMIT 10"),
            "help": "Sätt NTFY_TOPIC (slumpad, hemlig) och/eller TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID i .env och starta om."}


class TopicIn(BaseModel):
    topic: str | None = None


@app.post("/api/notify/topic")
def notify_topic(t: TopicIn):
    return {"topic": _wrap(notify.set_topic, t.topic)}


@app.post("/api/notify/generate")
def notify_generate():
    return {"topic": notify.generate_topic()}


@app.post("/api/notify/test")
def notify_test():
    if not notify.channels():
        raise HTTPException(400, "ingen kanal konfigurerad (.env)")
    return notify.send("Testnotis", "Command Center: notiser fungerar.", "high")


# --------------------------------------------------------------------- bevis
RS = {"thread": None}


@app.get("/api/research")
def get_research():
    return {"latest": research.latest(), "state": research.STATE, "readiness": research.readiness(md, forward_cached())}


@app.post("/api/research/run")
def run_research():
    if research.STATE["running"]:
        raise HTTPException(409, "körs redan")

    def work():
        research.STATE.update(running=True, error=None, progress="startar")
        try:
            research.run(md)
        except Exception as e:  # noqa: BLE001
            research.STATE["error"] = f"{type(e).__name__}: {e}"
        finally:
            research.STATE.update(running=False, progress="klar")
    RS["thread"] = threading.Thread(target=work, daemon=True)
    RS["thread"].start()
    return {"started": True}


# -------------------------------------------------------------- strategilabb
LB = {"running": False, "error": None}


@app.get("/api/lab")
def get_lab():
    return {"latest": lab.latest(), "state": LB}


@app.post("/api/lab/run")
def run_lab(deep: bool = False):
    if LB["running"]:
        raise HTTPException(409, "körs redan")

    def work():
        LB.update(running=True, error=None)
        try:
            lab.run(md, [i for i in ('guld', 'silver', 'nasdaq-100', 'sp500') if md.asset(i)] if deep else None, deep=deep)
        except Exception as e:  # noqa: BLE001
            LB["error"] = f"{type(e).__name__}: {e}"
        finally:
            LB["running"] = False
    threading.Thread(target=work, daemon=True).start()
    return {"started": True}


def main():
    import uvicorn
    db.init()
    seed_assets()
    pub = config.is_public()
    if pub and (not config.access_token() or len(config.access_token()) < 24):
        raise SystemExit("Publikt läge kräver ANALYST_ACCESS_TOKEN med minst 24 tecken. Sätt den som miljövariabel.")
    tk = token()
    port = int(os.environ.get("PORT") or config.PORT)
    if pub:
        print(f"\n  Trading Command Center (publikt läge, port {port}). Öppna https://<ditt-värdnamn>/?token=<din ANALYST_ACCESS_TOKEN>\n", flush=True)
    else:
        url = f"http://{config.FRIENDLY_HOST}:{port}"
        print(f"\n  Trading Command Center\n  Första gången: {url}/?token={tk}\n  Sedan räcker:  {url}   (lägg som bokmärke)\n  (endast din dator; token ligger i {config.DATA_DIR / '.token'})\n")
        if not os.environ.get("ANALYST_NO_BROWSER"):
            import webbrowser
            threading.Timer(2.5, lambda: webbrowser.open(f"{url}/?token={tk}")).start()
    uvicorn.run(app, host="0.0.0.0" if pub else config.HOST, port=port, log_level="warning", proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
