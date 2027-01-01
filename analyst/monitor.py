"""Bakgrundsbevakning: limit-fyllning (paper), positionsvarningar, bevakade förslag. Läser/skriver bara databasen."""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timezone

from . import db, notify, positions, scanner

SEV = {"critical": "critical", "high": "high", "medium": "medium", "low": "low"}


def _day() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d")


def check_pending(md) -> int:
    n = 0
    for p in db.q("SELECT * FROM positions WHERE mode='paper' AND state='PENDING'"):
        try:
            b = md.get_bars(p["asset_id"], "5m")
            q = md.quote(p["asset_id"])
        except Exception:  # noqa: BLE001
            continue
        lim = p["limit_price"]
        since = [x for x in b["bars"] if x["ts"] >= p["opened_at"]]
        touched = [x for x in since if x["l"] <= lim]
        if touched:
            positions._fill_paper(md, p["id"], lim, touched[0]["ts"])
            db.event("paper_filled", f"Paper #{p['id']}: limit {lim:.2f} nåddes – simulerad entry", "high", p["asset_id"], p["proposal_id"], p["id"],
                     dedupe=f"fill:{p['id']}")
            n += 1
        elif time.time() - p["opened_at"] > 14 * 86400:
            db.x("UPDATE positions SET state='cancelled', closed_at=? WHERE id=?", (db.now(), p["id"]))
            db.event("paper_expired", f"Paper #{p['id']}: limit-order utgick utan fyllning", "info", p["asset_id"], None, p["id"], dedupe=f"exp:{p['id']}")
    return n


def split_suspect(price, chg_pct, stop=None, target=None) -> bool:
    """Möjlig aktiesplit/felkurs: stop/mål sparas som absoluta priser, så efter en split (historiken är justerad, dagens förändring ≈ 0 %) ligger stoppet
    långt över – eller målet långt under – gårdagens stängning. Normalt ligger stoppet under och målet över kursen."""
    if not price or chg_pct is None or chg_pct <= -99:
        return False
    prev = price / (1 + chg_pct / 100)
    if prev <= 0:
        return False
    return bool((stop and stop > prev * 1.3) or (target and target < prev * 0.7))


_DIRECT_TRY: dict = {}                                                  # senaste försök (lyckat eller ej) per larm: högst ett försök per minut så att ett hängande ntfy inte låser bevakningen
_DIRECT_SENT: dict = {}                                                 # reservutskick: samma larm högst en gång per timme (annars upprepas det varje bevakningsvarv)


FOCUS_KINDS = ("hot_new", "fast_move", "proposal_stop")      # brus om andra tillgångar. Larm om dina positioner och egna bevakningar rörs aldrig


def _outside_focus(aid: str) -> bool:
    try:
        from . import deals
        return not deals.in_focus(aid) and not db.one("SELECT 1 x FROM positions WHERE asset_id=? AND state IN ('open','PENDING')", (aid,))
    except Exception:  # noqa: BLE001 – vid tvekan skickas larmet
        return False


def _alarm(kind: str, msg: str, sev: str, asset_id=None, proposal_id=None, position_id=None, dedupe: str | None = None):
    """Skriver händelsen (som sedan pushas). Går det inte att skriva (full disk, låst/trasig databas) skickas larmet direkt – ett STOP-larm får aldrig utebli tyst."""
    if kind in FOCUS_KINDS and sev == "high" and asset_id and _outside_focus(asset_id):
        sev = "medium"                                                                         # syns i listan under Notiser men skickas inte till mobilen
    try:
        return db.event(kind, msg, sev, asset_id, proposal_id, position_id, dedupe=dedupe)
    except Exception:  # noqa: BLE001
        key = dedupe or f"{kind}:{msg[:60]}"
        if kind in ("stop_hit", "target_hit", "time_out", "stop_blind") and time.time() - _DIRECT_SENT.get(key, 0) > 3600 and time.time() - _DIRECT_TRY.get(key, 0) > 60:
            _DIRECT_TRY[key] = time.time()
            if len(_DIRECT_TRY) > 500:
                _DIRECT_TRY.clear()
            try:
                res = notify.send({"stop_hit": "STOP NÅDD", "target_hit": "MÅL NÅTT", "time_out": "TID UT"}.get(kind, kind), msg + " (larmet kunde inte sparas – databasen är inte skrivbar)", sev)
                if any(r.get("ok") for r in (res or [])):                    # spärren gäller bara lyckade utskick: misslyckas det försöker nästa varv igen
                    _DIRECT_SENT[key] = time.time()
                    if len(_DIRECT_SENT) > 500:
                        _DIRECT_SENT.clear()
            except Exception:  # noqa: BLE001
                pass
        return None


def check_positions(md) -> int:
    n = 0
    for r in db.q("SELECT id,mode FROM positions WHERE state='open'"):
        try:
            v = positions.position_view(md, r["id"])
        except Exception as e:  # noqa: BLE001
            real = r["mode"] == "real"                                 # en riktig position som inte går att följa = blind för stop: det ska pushas
            _alarm("stop_blind" if real else "monitor_error", f"Position #{r['id']}: kunde inte följas ({e})" + (". Appen kan inte bevaka stop – kontrollera stop och kurs själv hos Avanza." if real else ""),
                   "high" if real else "medium", dedupe=f"err:{r['id']}:{_day()}")
            continue
        fr = (v.get("underlying") or {}).get("freshness") or {}
        trusted = fr.get("state") in ("LIVE", "FÖRSENAD", "FÖRDRÖJD", "STÄNGD")          # larma aldrig på cachad/saknad kurs
        for h in v["hints"]:
            if v["mode"] == "real" and trusted and h["text"].startswith(("Underliggande (", "Target 1 (", "Target 2 (")):
                continue                                                                          # MÅL NÅTT / STOP NÅDD skickas redan som egna larm: ingen dubbel push
            key = hashlib.md5(re.sub(r"[\d.,]+", "#", h["text"]).encode()).hexdigest()[:8]        # utan siffror: priset ändras varje tick men tipset är detsamma
            sev_h = SEV[h["sev"]] if v["mode"] == "real" else "info"                                  # övningspositioner pushar aldrig (tydlig åtskillnad mot riktiga)
            if _alarm("position_hint", f"{v['label'].split()[0]} #{v['id']} {v['asset']}: {h['text']}", sev_h, v["asset_id"],
                        v["proposal_id"], v["id"], dedupe=f"hint:{v['id']}:{key}:{_day()}"):
                n += 1
        age = fr.get("age_s") or 0
        agetxt = f" (kursen är {age // 60} min gammal)" if age > 900 and fr.get("state") != "STÄNGD" else ""
        chg = (v.get("underlying") or {}).get("change_pct")
        if chg is not None and abs(chg) > 20:                                           # en felaktig kurs ska aldrig få dig att sälja i panik: larmet går ändå (kan vara på riktigt) men med uppmaning att kontrollera
            agetxt += f" OBS: kursen har rört sig {chg:+.0f} % sedan igår, vilket är ovanligt – kontrollera kursen i din bank/Avanza innan du säljer"
        dead_feed = fr.get("state") in ("CACHAD", "NO_DATA") and 36000 < age < 14 * 86400 and time.gmtime().tm_wday < 5 and not (time.gmtime().tm_wday == 0 and time.gmtime().tm_hour < 7)          # källan har tigit i över 10 h en vardag: sessionstiderna i cachen är gamla, "marknaden stängd" kan inte längre tros
        if v["mode"] == "real" and (fr.get("market_open") is not False or dead_feed) and (not trusted or age > 1800 or not (v.get("underlying") or {}).get("price")):     # även en "pålitlig" men gammal kurs gör bevakningen blind
            _alarm("stop_blind", f"{v['label'].split()[0]} #{v['id']} {v['asset']}: appen kan inte följa stop just nu (underliggande kursen är "
                     f"{'saknad' if not (v.get('underlying') or {}).get('price') else str(age // 60) + ' min gammal'}). Kontrollera stop och kurs själv hos Avanza.", "high", v["asset_id"], v["proposal_id"], v["id"],
                     dedupe=f"blind:{v['id']}:{_day()}" + ("" if dead_feed else f":{time.gmtime().tm_hour // 6}"))
        und = v.get("underlying") or {}
        stop_p = ((v.get("plan") or {}).get("plan") or {}).get("stop")
        raw, ref_ = und.get("raw_price"), und.get("ref_price")
        scale_err = bool(raw and ref_ and any(abs(raw / ref_ / k - 1) < 0.15 for k in (0.01, 0.001, 100, 1000)))       # pence/pund-skalfel: inte en verklig rörelse
        age_ok = fr.get("market_open") is not False and (fr.get("age_s") or 0) <= 1800
        if v["mode"] == "real" and not und.get("price") and raw and stop_p and raw <= stop_p and age_ok and not scale_err:      # orimlig men färsk kurs under stop under öppen marknad: kan vara en verklig krasch – larma (kritiskt) en gång per dag med uppmaning att kontrollera
            _alarm("stop_hit", f"STOP? {v['instrument']['name']}: kursen {raw:.2f} är under stop {stop_p:.2f}, men den ser orimlig ut (datafel eller extrem rörelse). Kontrollera kursen i din bank/Avanza nu.",
                   "critical", v["asset_id"], v["proposal_id"], v["id"], dedupe=f"imp:{v['id']}:{_day()}")
        if v["mode"] == "real" and not v.get("plan"):
            _alarm("no_plan", f"Position #{v['id']} {v['asset']} har ingen plan med stop: appen kan inte larma vid stop/mål. Sätt ett eget stop hos Avanza.", "high", v["asset_id"], None, v["id"], dedupe=f"noplan:{v['id']}")
        if v["mode"] == "real" and trusted and v.get("levels") and v.get("underlying", {}).get("price"):
            L, u, nm = v["levels"], v["underlying"]["price"], v["instrument"]["name"]
            if split_suspect(u, chg, L.get("stop"), L.get("t1")):
                agetxt += " OBS: stop/mål ligger långt från gårdagens kurs – möjlig aktiesplit eller felkurs. Kontrollera i din bank/Avanza innan du agerar"
            if u >= L["t1"]:
                n += bool(_alarm("target_hit", f"MÅL NÅTT: {nm}. Kursen {u:.2f} har nått målet {L['t1']:.2f}.{agetxt} Din plan säger: ta ut vinsten (sälj).", "high", v["asset_id"], v["proposal_id"], v["id"], dedupe=f"tgt:{v['id']}"))
            elif u <= L["stop"]:
                n += bool(_alarm("stop_hit", f"STOP NÅDD: {nm}. Kursen {u:.2f} är under stop {L['stop']:.2f}{agetxt}. Din plan säger: sälj.", "critical", v["asset_id"], v["proposal_id"], v["id"], dedupe=f"stp:{v['id']}:{_day()}:{min(3, int(max(0.0, (L['stop'] - u) / L['stop'] * 100) // 3))}"))
            hold = ((v.get("plan") or {}).get("plan") or {}).get("horizon_bars")
            if hold and time.time() - v["opened_at"] > hold * 86400 * 7 / 5 + 86400:
                n += bool(_alarm("time_out", f"TID UT: {nm}. Målet nåddes inte inom {hold} dagar. Din plan säger: sälj oavsett resultat.", "high", v["asset_id"], v["proposal_id"], v["id"], dedupe=f"tmo:{v['id']}"))
        if v["mode"] == "real" and v.get("levels") and und.get("price"):                  # kursen kan ha rört stop/mål mellan två kontroller (nedtid, kallstart, hastig svängning) och sedan återhämtat sig: kolla 5-minutersstaplarna efter köpet
            try:
                L, u_ = v["levels"], und["price"]
                since = max((int(v["opened_at"]) // 300 + 1) * 300, int(time.time()) - 86400)     # först staplar som startar efter köpet (stapeln som innehåller köpet räknas inte)
                w = db.one("SELECT MIN(l) lo, MAX(h) hi FROM bars WHERE asset_id=? AND tf='5m' AND ts>=?", (v["asset_id"], since))
                nm_ = v["instrument"]["name"]
                if w and w["lo"] is not None and L.get("stop") and w["lo"] <= L["stop"] and u_ > L["stop"] and w["lo"] >= 0.85 * u_:       # orimliga stavar (mer än 15 % från nuvarande kurs) är troligen datafel och ignoreras
                    n += bool(_alarm("stop_hit", f"STOP NÅDD (intradag): {nm_}. Kursen visades som lägst {w['lo']:.2f}, under stop {L['stop']:.2f}, efter köpet (nu {u_:.2f}). Kontrollera hos Avanza om stoppet utlöstes. Din plan säger: sälj vid stop.",
                                     "critical", v["asset_id"], v["proposal_id"], v["id"], dedupe=f"wkstp:{v['id']}:{_day()}"))
                elif w and w["hi"] is not None and L.get("t1") and w["hi"] >= L["t1"] and u_ < L["t1"] and w["hi"] <= 1.15 * u_:
                    n += bool(_alarm("target_hit", f"MÅL NÅTT (intradag): {nm_}. Kursen visades som högst {w['hi']:.2f}, över målet {L['t1']:.2f}, efter köpet (nu {u_:.2f}). Kontrollera hos Avanza. Din plan säger: ta ut vinsten (sälj).",
                                     "high", v["asset_id"], v["proposal_id"], v["id"], dedupe=f"wktgt:{v['id']}:{_day()}"))
            except Exception:  # noqa: BLE001 – extrakontrollen får aldrig stoppa bevakningen
                pass
        if v["mode"] == "real" and v.get("price", {}).get("status") in ("SAKNAS", "GAMMAL"):
            _alarm("price_missing", f"Verklig position #{v['id']} {v['instrument']['name']}: produktkurs {v['price']['status'].lower()} – ingen avkastning kan visas",
                     "medium", v["asset_id"], None, v["id"], dedupe=f"pm:{v['id']}:{_day()}")
    return n


def check_watched(md) -> int:
    n = 0
    for p in db.q("SELECT * FROM proposals WHERE engine_state='AKTIV' AND user_state IN ('NY','BEVAKAS')"):
        v = db.one("SELECT plan_json FROM plan_versions WHERE proposal_id=? ORDER BY version DESC LIMIT 1", (p["id"],))
        if not v:
            continue
        s = json.loads(v["plan_json"])
        try:
            q = md.quote(p["asset_id"], cache_only=True)
        except Exception:  # noqa: BLE001
            continue
        if q["price"] is None:
            continue
        e, st = s["plan"]["entries"][0]["price"], s["plan"]["stop"]
        if q["price"] <= st:
            nm = (db.one("SELECT name FROM assets WHERE id=?", (p["asset_id"],)) or {}).get("name") or p["asset_id"]
            _alarm("proposal_stop", f"{nm}: kursen {q['price']:.2f} är under stop {st:.2f} – planen är ogiltig, köp inte." + (" OBS: stop/mål ligger långt från gårdagens kurs – möjlig aktiesplit eller felkurs. Kontrollera i din bank/Avanza innan du agerar" if split_suspect(q["price"], q.get("change_pct"), st) else ""), "high", p["asset_id"], p["id"],
                     dedupe=f"pstop:{p['id']}:{_day()}")
        elif p["user_state"] == "BEVAKAS" and abs(q["price"] - e) <= 0.5 * s["atr"]:
            if _alarm("entry_near", f"Bevakning: kursen {q['price']:.2f} är nära entry {e:.2f} (förslag {p['id']}). Invänta bekräftelse.", "high",
                        p["asset_id"], p["id"], dedupe=f"near:{p['id']}:{_day()}"):
                n += 1
    return n


def check_fast_moves(md) -> int:
    n = 0
    held = {r["asset_id"] for r in db.q("SELECT DISTINCT asset_id FROM positions WHERE state='open'")}
    for a in db.q("SELECT id,name FROM assets WHERE active=1"):
        try:
            q = md.quote(a["id"], cache_only=True)
            an = db.one("SELECT json FROM analysis_latest WHERE asset_id=?", (a["id"],))
        except Exception:  # noqa: BLE001
            continue
        if not an or q["price"] is None or q.get("change_pct") is None:
            continue
        j = json.loads(an["json"])
        thr = 1.5 * j["atr"] / j["close"] * 100
        if abs(q["change_pct"]) >= thr:
            hour = datetime.now(timezone.utc).strftime("%Y%m%d%H")
            sev = "high" if a["id"] in held else "medium"
            if _alarm("fast_move", f"{a['name']}: snabb rörelse {q['change_pct']:+.1f}% idag (>{thr:.1f}% = 1,5 ATR)" + (" – du har en position här" if a["id"] in held else ""),
                        sev, a["id"], dedupe=f"fast:{a['id']}:{hour}"):
                n += 1
    return n


def check_hot(md) -> int:
    """Varna när ett bolag NYTT hamnar bland de hetaste (en gång per bolag och dag). Första körningen bara sparar läget (ingen översvämning)."""
    items = scanner.rank(md, force=True)["items"]
    hot = {i["id"]: i for i in items if i["tier"] == "hot"}
    prev = db.setting("hot_prev", None)
    db.set_setting("hot_prev", sorted(hot))
    if prev is None:
        return 0
    n = 0
    for aid in sorted(set(hot) - set(prev))[:5]:
        i = hot[aid]
        sev = "high" if i["status"] == "MÖJLIG ENTRY" else "medium"
        if _alarm("hot_new", f" {i['name']} är ny bland de hetaste (hetta {i['heat']:.0f}): {i['reasons'][0]}", sev, aid, dedupe=f"hot:{aid}:{_day()}"):
            n += 1
    return n


def check_strategy_signals(md) -> int:
    """Köpsignal från tillgångens egen strategi => notis med hävstångsprodukt, insats, stop och mål (dedupe per stapel).
    Bara de lägen som klarar dina riskregler skickas, i prioritetsordning (mest volatila först: ger bäst riskjusterat utfall i alla delar av historiken) och med ackumulerad risk –
    annars kunde 10 korrelerade aktier ge 10 köpnotiser samma dag."""
    from . import config, db, deals, events_cal, forward, hours, memory, playbook, radar, risk, strategies
    n = 0
    t = strategies.table()
    if not t:
        return 0
    prof = risk.profile()
    if events_cal.blackout(prof):
        return 0
    cap_, rpct_ = risk.sizing_inputs()
    cands, _waiting = deals.candidates(md)                                                      # samma urval som skärmen 'Dagens bästa affärer'
    sv = lambda x: f"{x:,.2f}".replace(",", " ").replace(".", ",")
    kr = lambda x: f"{x:,.0f}".replace(",", " ")
    for c in _waiting:                                                                             # loggbok: signalen finns även om marknaden är stängd
        memory.log_signal(c["asset_id"], c["pk"]["name"], c["sf"], c["lev"], c["z"]["stake"], "väntar på öppning")
    for c in cands:                                                                                # fortsätt lära av alla tillgångar, men pusha bara det du fokuserar på
        if not deals.in_focus(c["asset_id"]):
            memory.log_signal(c["asset_id"], c["pk"]["name"], c["sf"], c["lev"], c["z"]["stake"], "utanför Nasdaq-fokus")
    picked = risk.pick_buys([c for c in cands if deals.in_focus(c["asset_id"])])
    for c in picked:
        if not c["allowed"]:
            memory.log_signal(c["asset_id"], c["pk"]["name"], c["sf"], c["lev"], c["z"]["stake"], "blockerad av riskregel: " + (c["blocks"][0] if c["blocks"] else ""))
    for c in picked:
        if not c["allowed"]:
            continue
        pk, sf, z, row, L = c["pk"], c["sf"], c["z"], c["row"], c["lev"]
        prod = f"BULL {pk['name'].upper()} X{L}" if L > 1 else f"{pk['name']} (utan hävstång)"
        gain, loss = z["stake"] * row["gain_t1_pct"] / 100, z["stake"] * row["loss_at_stop_pct"] / 100
        tm = forward.time_to_target(playbook.asset_class(c["grp"]), sf["name"], compute=False)
        tt = f"Målet nås i ca {tm['hit_share'] * 100:.0f} % av fallen. " if tm else ""
        edge = forward.edge_for(playbook.asset_class(c["grp"]), sf.get("strategy"), sf["name"], c["asset_id"])
        en = (" Obs: ingen bevisad fördel mot slumpköp (vinsten är mest marknadens uppgång) – ett litet spel, inte ett säkert köp." if edge and not edge["confirmed"]
              else " Obs: fördelen mot slumpköp är inte kontrollerad än – inget är bekräftat." if not edge else "")
        rep = radar.report_risk(c["asset_id"], sf["hold"])
        rn = f"OBS: {rep['text']} " if rep else ""
        msg = (f"KÖPLÄGE enligt din plan: {pk['name']}. Köp {prod} för ca {kr(z['stake'])} kr. Ingång {sv(sf['entry'])}, mål {sv(sf['target'])} (+{kr(gain)} kr), "
               f"stop {sv(sf['stop'])} (−{kr(loss)} kr). {rn}{tt}Sälj senast efter {sf['hold']} dagar. Registrera köpet i appen.{en}")
        if _alarm("buy_signal", msg, "high", asset_id=c["asset_id"], dedupe=f"strat:{c['asset_id']}:{(sf['bar_ts'] + 14400) // 86400}"):
            n += 1
            memory.log_signal(c["asset_id"], pk["name"], sf, L, z["stake"], "pushad")
            memory.mark(c["asset_id"], sf["bar_ts"], sf["strategy"], strategies.profile_name(), venue_checked=True)
    return n


def check_month_turn(md, now=None) -> int:
    """Månadsskiftet: på USA:s sista handelsdag i månaden, ca 20–30 min före stängning (15:30–15:55 New York-tid), skickas köpnotisen så att du kan
    köpa SAMMA dag nära signalpriset i stället för nästa dags öppning (som historiskt kostat ca 0,3 % per affär). Samma dedupe-nyckel som
    efterhandssignalen => ingen dubbelnotis. Ingen automatik: du handlar själv, och inget skickas om certifikaten är stängda (t.ex. svensk helgdag)."""
    import datetime as dt
    from zoneinfo import ZoneInfo
    from . import deals, events_cal, forward, hours, memory, playbook, risk, strategies
    ny = (now or dt.datetime.now(dt.timezone.utc)).astimezone(ZoneInfo("America/New_York"))
    if ny.date() != deals.us_last_trading_day(ny.year, ny.month) or not (dt.time(15, 30) <= ny.time() < dt.time(15, 55)):
        return 0
    t = strategies.table()
    if not t:
        return 0
    prof = risk.profile()
    if events_cal.blackout(prof):
        return 0
    cap_, rpct_ = risk.sizing_inputs()
    open_bar = ny.replace(hour=9, minute=30, second=0, microsecond=0).timestamp()
    bar_ts = int((db.one("SELECT MAX(ts) t FROM bars WHERE tf='1d' AND ts>=? AND ts<? ", (open_bar - 7200, open_bar + 7200)) or {}).get("t") or open_bar)   # dagens stapel om den finns, annars öppningstiden
    cands, closed = [], []
    for aid in (a for a in deals.FOCUS + tuple(k for k in t["per_asset"] if k not in deals.FOCUS) if a in t["per_asset"]):
        pk = t["per_asset"][aid]
        if not deals.in_focus(aid) or not pk.get("validated") or not any(x["strategy"] == "manadsskifte" for x in strategies._alts(pk)):
            continue
        if (db.one("SELECT yahoo FROM assets WHERE id=?", (aid,)) or {}).get("yahoo") not in hours.US_INDEX:
            continue
        if db.one("SELECT 1 x FROM positions WHERE mode='real' AND asset_id=? AND state IN ('open','PENDING')", (aid,)):
            continue
        try:
            q = md.quote(aid)
            sf = strategies.plan_now(aid, "manadsskifte", q.get("price"))
        except Exception:  # noqa: BLE001
            continue
        if not sf:
            continue
        sf["bar_ts"] = bar_ts
        c = deals.make_cand(md, aid, pk, sf, prof, cap_, rpct_)
        (cands if c["venue"]["ok"] else closed).append(c)
    for c in closed:                                                                             # inget köp möjligt: logga som väntande, pusha inte
        memory.log_signal(c["asset_id"], c["pk"]["name"], c["sf"], c["lev"], c["z"]["stake"], "väntar på öppning")
    n = 0
    sv = lambda x: f"{x:,.2f}".replace(",", " ").replace(".", ",")
    kr = lambda x: f"{x:,.0f}".replace(",", " ")
    for c in risk.pick_buys(cands):
        if not c["allowed"]:
            memory.log_signal(c["asset_id"], c["pk"]["name"], c["sf"], c["lev"], c["z"]["stake"], "blockerad av riskregel: " + (c["blocks"][0] if c["blocks"] else ""))
            continue
        pk, sf, z, row, L = c["pk"], c["sf"], c["z"], c["row"], c["lev"]
        prod = f"BULL {pk['name'].upper()} X{L}" if L > 1 else f"{pk['name']} (utan hävstång)"
        gain, loss = z["stake"] * row["gain_t1_pct"] / 100, z["stake"] * row["loss_at_stop_pct"] / 100
        msg = (f"MÅNADSSKIFTE – köp före stängning: {pk['name']}. USA stänger kl 22:00 svensk tid. Köp {prod} för ca {kr(z['stake'])} kr. "
               f"Nu ca {sv(sf['entry'])}, mål {sv(sf['target'])} (+{kr(gain)} kr), stop {sv(sf['stop'])} (−{kr(loss)} kr). Sälj senast efter {sf['hold']} dagar. "
               f"Köper du före stängning får du ungefär signalpriset (väntar du till nästa öppning har det kostat ca 0,3 %). Registrera köpet i appen. "
               f"Obs: ingen säker fördel mot slump, och spreaden kan vara bred nära stängning.")
        if _alarm("buy_signal", msg, "high", asset_id=c["asset_id"], dedupe=f"strat:{c['asset_id']}:{(bar_ts + 14400) // 86400}"):
            n += 1
            memory.log_signal(c["asset_id"], pk["name"], sf, L, z["stake"], "pushad")
            memory.mark(c["asset_id"], bar_ts, "manadsskifte", strategies.profile_name(), venue_checked=True, pre_close=True)
    return n


def check_memory(md) -> int:
    """Avgör öppna rekommendationer i minnet mot dagsstaplarna (ingen push, bara lärdomar)."""
    from . import memory
    return memory.resolve_open()


def check_forward_done() -> int:
    """När framåttestet är slut: en notis (en gång) om att utvärderingen är klar."""
    from . import db, forward
    w = forward.window()
    if not w["finished"]:
        return 0
    r = forward.report()
    t5 = r["total"]["5"]
    dom = f" Dom: {r['verdict']['code']}. {r['verdict']['text']}" if r.get("verdict") else ""
    msg = (f" Framåttestet är slut ({w['start']} + {w['days']} dagar): {t5['signals']} signaler, {t5['closed']} avslutade affärer"
           + (f", vinst i {t5['win'] * 100:.0f} % (x5)" if t5["win"] is not None else "") + "." + dom + " Öppna fliken Framåttest för utvärderingen.")
    return 1 if _alarm("forward_report", msg, "high", dedupe=f"forward:{w['start']}") else 0


def check_bull(md, now=None) -> int:
    """BULL-specifika larm för öppna RIKTIGA hävstångspositioner (övning pushar inte):
    1) Certifikatet stänger snart – efter stängning kan du inte sälja, men underliggande rör sig ändå (natt/helg-gap går rakt in × hävstång).
       Larm ca 30 min före stängning; högre allvar inför helg/helgdag eller när natten är för riskabel för din gräns med den här hävstången.
    2) Underliggande närmar sig återställningsnivån (Reset Level): når den den under dagen ombalanseras produkten och förlusten låses.
       Produktens egen nivå används om den är registrerad (fältet knockout_level på instrumentet), annars en uppskattning från gårdagens stängning."""
    from . import bull, hours, playbook, risk
    n = 0
    prof = risk.profile()
    for r in db.q("SELECT id FROM positions WHERE state='open' AND mode='real'"):
        try:
            v = positions.position_view(md, r["id"], with_analysis=False)
        except Exception:  # noqa: BLE001 – check_positions larmar redan om en position inte går att följa
            continue
        ins = v.get("instrument") or {}
        L = float(ins.get("leverage") or 1)
        if ins.get("type") != "daily_leveraged" or L <= 1:
            continue
        a = db.one("SELECT name,grp,yahoo FROM assets WHERE id=?", (v["asset_id"],)) or {}
        win = hours.window_for(a.get("grp"), a.get("yahoo"))
        sb = bull.sell_by(win, now)
        nm = ins.get("name") or v.get("asset")
        if sb["open_now"] and sb["minutes_to_close"] is not None and 0 < sb["minutes_to_close"] <= 30:
            cls = playbook.asset_class(a.get("grp") or "")
            gp = bull.gaps(v["asset_id"])
            buf = bull.DEFAULT_BUFFER.get(cls, 0.04)
            if ins.get("knockout_level") and ins.get("financing_level"):
                buf = max(0.0, float(ins["knockout_level"]) / float(ins["financing_level"]) - 1)
            go = bull.gap_outcomes(gp["weekend" if sb["weekend"] and len(gp["weekend"]) >= 30 else "night"], L, bull.levels(100.0, L, buf)["reset_move_pct"]) if gp else None
            risky = bool(go and go.get("n") and (-go["p1_pct"] > prof["max_loss_pct_of_stake"] or go["p_reset"] >= 0.005))
            when = f"inför {sb['weekend_reason']} ({sb['locked_hours']:.0f} h)" if sb["weekend"] else f"över natten ({sb['locked_hours']:.0f} h)"
            risk_txt = (f" Historiskt gav 1 av 100 {'helger' if sb['weekend'] else 'nätter'} −{-go['p1_pct']:.0f} % eller värre i produkten (x{L:g})." if go and go.get("n") else "")
            plan_txt = (" Det är mer än din gräns – din plan säger: sälj före stängning eller sänk hävstången." if risky else " Stop skyddar inte mot gap vid öppning.")
            if _alarm("bull_close", f"BULL STÄNGER {sb['close']}: {nm}. Efter det kan du inte sälja {when}.{risk_txt}{plan_txt}",
                      "high" if (risky or sb["weekend"]) else "medium", v["asset_id"], v.get("proposal_id"), v["id"], dedupe=f"bclose:{v['id']}:{_day()}"):
                n += 1
        und = v.get("underlying") or {}
        u, ref = und.get("price"), und.get("ref_price")
        fr = und.get("freshness") or {}
        if not (u and ref and fr.get("market_open") and (fr.get("age_s") or 0) <= 1800):
            continue                                                                  # bara på färsk kurs under öppen marknad (annars falsklarm)
        est = not ins.get("knockout_level")
        if est:
            cls = playbook.asset_class(a.get("grp") or "")
            lv = bull.levels(float(ref), L, bull.DEFAULT_BUFFER.get(cls, 0.04))
            R = lv["reset"]
        else:
            R = float(ins["knockout_level"])
        span = float(ref) - R
        if span <= 0:
            continue
        left = (float(u) - R) / span                                                  # 1 = vid referenskursen, 0 = på återställningsnivån
        tag = " (uppskattad nivå – registrera produktens Reset Level för exakt larm)" if est else ""
        if left <= 0:
            msg, sev, step = f"ÅTERSTÄLLD? {nm}: underliggande {u:.2f} är på/under återställningsnivån {R:.2f}{tag}. Produkten har troligen ombalanserats och förlusten är låst. Kontrollera hos Avanza.", "critical", 3
        elif left <= 0.15:
            msg, sev, step = f"NÄRA ÅTERSTÄLLNING: {nm}. Underliggande {u:.2f}, återställningsnivå {R:.2f}{tag} ({(u / R - 1) * 100:.1f} % kvar). Når den nivån låses större delen av förlusten. Din plan säger: sälj vid stop – ligger stop under den här nivån skyddar den inte.", "critical", 2
        elif left <= 0.35:
            msg, sev, step = f"Varning {nm}: underliggande har gått en bra bit mot återställningsnivån {R:.2f}{tag} ({(u / R - 1) * 100:.1f} % kvar). Effektiv hävstång nu ca x{bull.effective_leverage(float(u), float(ref) * (1 - 1 / L)):.0f}.", "high", 1
        else:
            continue
        if _alarm("bull_reset", msg, sev, v["asset_id"], v.get("proposal_id"), v["id"], dedupe=f"breset:{v['id']}:{_day()}:{step}"):
            n += 1
    return n


def run_all(md) -> dict:
    """Varje kontroll körs isolerat: kraschar en (dålig data, trasig post) ska övriga – särskilt STOP/MÅL-larmen – ändå köras och skickas."""
    out = {}
    for name, fn in (("filled", check_pending), ("position_events", check_positions), ("watch_events", check_watched), ("fast", check_fast_moves),
                     ("hot", check_hot), ("strategy", check_strategy_signals), ("month_turn", check_month_turn), ("bull", check_bull), ("memory", check_memory), ("forward", lambda m: check_forward_done())):
        try:
            out[name] = fn(md)
        except Exception as e:  # noqa: BLE001
            out[name] = f"fel: {type(e).__name__}"
            _alarm("monitor_error", f"Kontrollen '{name}' kraschade: {type(e).__name__}: {e}", "medium", dedupe=f"mon:{name}:{_day()}")
    return out
