"""Mobilnotiser via ntfy och/eller Telegram. Konfigureras i .env (NTFY_TOPIC, TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID).
Köpnotiser innehåller produkt, nivåer och ungefärlig insats i kr (inga kontouppgifter). ntfy.sh-kanalnamnet är den enda hemligheten: använd ett långt slumpat namn (appen genererar ett) och dela det inte.
Skyddar mot spam: max N per timme, tysta timmar (bara kritiska), dedupe via händelsernas nyckel."""
from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

from . import db
from .config import env

SE = ZoneInfo("Europe/Stockholm")
NOTIFY_SEVERITY = ("high", "critical")
MAX_PER_HOUR = 12
QUIET = (22, 7)   # tysta timmar: bara 'critical'


def ntfy_topic() -> str | None:
    """Topic från miljövariabel eller från appens egna inställning (så att du slipper ändra Render)."""
    return env("NTFY_TOPIC") or db.setting("ntfy_topic", None)


def set_topic(topic: str | None) -> str | None:
    import re
    if topic and not re.fullmatch(r"[A-Za-z0-9_-]{20,64}", topic):
        raise ValueError("Topic ska vara 20–64 tecken (a–z, A–Z, 0–9, _ och -). Använd gärna den slumpade.")
    db.set_setting("ntfy_topic", topic or None)
    return topic or None


def generate_topic() -> str:
    import secrets
    return set_topic("cc-" + secrets.token_urlsafe(18).replace("=", ""))


def channels() -> list[str]:
    out = []
    if ntfy_topic():
        out.append("ntfy")
    if env("TELEGRAM_BOT_TOKEN") and env("TELEGRAM_CHAT_ID"):
        out.append("telegram")
    return out


def _post(url: str, data: bytes, headers: dict) -> None:
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    urllib.request.urlopen(req, timeout=6).read()


def send(title: str, message: str, severity: str = "high", transport=None) -> list[dict]:
    transport = transport or _post
    res = []
    prio = {"critical": "urgent", "high": "high"}.get(severity, "default")
    if "ntfy" in channels():
        try:
            transport(f"{env('NTFY_SERVER', 'https://ntfy.sh').rstrip('/')}/{ntfy_topic()}", message.encode("utf-8"),
                      {"Title": title.encode("utf-8").decode("latin-1", "ignore"), "Priority": prio, "Tags": "chart_with_upwards_trend"})
            res.append({"channel": "ntfy", "ok": True})
        except Exception as e:  # noqa: BLE001
            res.append({"channel": "ntfy", "ok": False, "info": f"{type(e).__name__}: {e}"})
    if "telegram" in channels():
        try:
            transport(f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}/sendMessage",
                      json.dumps({"chat_id": env("TELEGRAM_CHAT_ID"), "text": f"{title}\n{message}"}).encode(), {"Content-Type": "application/json"})
            res.append({"channel": "telegram", "ok": True})
        except Exception as e:  # noqa: BLE001
            res.append({"channel": "telegram", "ok": False, "info": f"{type(e).__name__}: {e}"})
    return res


TITLES = {"proposal_stop": "FÖRSLAG OGILTIGT", "entry_near": "NÄRA INGÅNG", "fast_move": "SNABB RÖRELSE", "forward_report": "FRAMÅTTEST", "hot_new": "NYTT LÄGE",
          "monitor_error": "FEL I BEVAKNINGEN", "price_missing": "KURS SAKNAS"}


def strip_title(title: str, msg: str) -> str:
    """Rubriken står redan överst: ta bort den ur början av texten ('KÖPLÄGE enligt din plan: Gilead…' => 'Gilead…'), så att den inte står två gånger."""
    import re
    m = re.match(r"^\W*" + re.escape(title) + r"(?:\s+enligt din plan)?\s*[:–-]?\s*", msg, re.I)
    return msg[m.end():].strip() if m and m.end() < len(msg) else msg


def dispatch(transport=None, now: float | None = None) -> dict:
    now = now or time.time()
    if not channels():
        return {"sent": 0, "skipped": "ingen kanal konfigurerad"}
    sent_h = db.one("SELECT COUNT(*) n FROM notify_log WHERE ts>? AND ok=1 AND event_id IN (SELECT id FROM events WHERE severity<>'critical')", (now - 3600,))["n"]
    hour = datetime.fromtimestamp(now, SE).hour
    quiet = hour >= QUIET[0] or hour < QUIET[1]
    # larm som förbrukar sin enda chans (stop/mål/tid ut) ges aldrig upp efter 12 h – de skickas när kanalen kommer tillbaka (upp till 3 dygn); övrigt: 12 h
    pend = db.q("SELECT * FROM events WHERE notified=0 AND severity IN ('high','critical') AND (ts>? OR (ts>? AND (severity='critical' OR kind IN ('target_hit','time_out')))) "
                "ORDER BY CASE severity WHEN 'critical' THEN 0 ELSE 1 END, id", (now - 12 * 3600, now - 3 * 86400))
    latest: dict = {}
    for e in pend:                                           # av flera försenade stop-/målalarm för samma position skickas bara det senaste (annars en hög gamla larm på en gång)
        if e["kind"] in ("stop_hit", "target_hit", "time_out") and e["position_id"]:
            latest[(e["position_id"], e["kind"])] = max(latest.get((e["position_id"], e["kind"]), 0), e["id"])
    sent = counted = failed = 0
    for e in pend:
        if e["kind"] in ("stop_hit", "target_hit", "time_out") and e["position_id"] and latest.get((e["position_id"], e["kind"])) != e["id"]:
            db.x("UPDATE events SET notified=1 WHERE id=?", (e["id"],))
            continue
        if quiet and e["severity"] != "critical":
            continue                                         # väntar tills tysta timmar slutat (inom 12 h-fönstret)
        if e["severity"] != "critical" and sent_h + counted >= MAX_PER_HOUR:
            continue                                         # taket gäller inte kritiska larm (STOP NÅDD) och de skickas först
        if e["kind"] in ("stop_hit", "target_hit", "time_out") and e["position_id"] and now - e["ts"] > 3600:
            op = db.one("SELECT state FROM positions WHERE id=?", (e["position_id"],))
            if not op or op["state"] != "open":                  # försenat larm för en position som redan är stängd/borttagen: skicka inte (vilseledande), markera som hanterat
                db.x("UPDATE events SET notified=1 WHERE id=?", (e["id"],))
                continue
        fl = db.one("SELECT COUNT(DISTINCT ts) n, MAX(ts) last FROM notify_log WHERE event_id=? AND ok=0", (e["id"],))     # antal misslyckade försökstillfällen (inte kanalrader)
        if fl["n"] and 0 <= now - (fl["last"] or 0) < min(600, 20 * 2 ** min(fl["n"], 5)):
            continue                                         # inga larm ges upp inom 12 h-fönstret (MÅL NÅTT/TID UT skapas bara en gång): växande paus mellan försök, max 10 min
        title = {"buy_signal": "KÖPLÄGE", "target_hit": "MÅL NÅTT", "stop_hit": "STOP NÅDD", "time_out": "TID UT", "stop_blind": "KAN INTE FÖLJA STOP", "position_hint": "OBS position", "no_plan": "SAKNAR STOP", "bull_close": "BULL STÄNGER SNART", "bull_reset": "ÅTERSTÄLLNINGSNIVÅ"}.get(e["kind"]) or TITLES.get(e["kind"]) or (e["kind"] or "händelse")
        msg = strip_title(title, e["message"])
        if now - e["ts"] > 900:                              # försenat larm: säg det, så att ingen tror att kursen är aktuell
            msg += f" [larm från {datetime.fromtimestamp(e['ts'], SE):%d/%m %H:%M} – kontrollera nuvarande kurs]"
        res = send(title, msg, e["severity"], transport)
        for r in res:
            db.x("INSERT INTO notify_log(ts,event_id,channel,ok,info) VALUES(?,?,?,?,?)", (int(now), e["id"], r["channel"], 1 if r["ok"] else 0, r.get("info")))
        if not any(r["ok"] for r in res):
            failed += 1
            if failed >= 2:                                  # kanalen verkar nere: fler försök i samma varv bara blockerar bevakningen (kritiska larm har redan gått först)
                break
        if any(r["ok"] for r in res):
            db.x("UPDATE events SET notified=1 WHERE id=?", (e["id"],))
            sent += 1
            if e["severity"] != "critical":
                counted += 1
    return {"sent": sent, "pending": len(pend), "quiet": quiet}


def watchdog(health: dict, now: float | None = None) -> None:
    """Datafel-varning om ingen källa lyckats på 20 min trots försök."""
    now = now or time.time()
    if not health:
        return
    last_ok = max((h["ok_at"] or 0) for h in health.values())
    last_err = max((h["err_at"] or 0) for h in health.values())
    if last_err and now - last_ok > 1200 and now - last_err < 900:
        db.event("data_error", "Alla datakällor har misslyckats i >20 min – analyser och bevakning kan vara inaktuella.", "high",
                 dedupe=f"datafail:{int(now // 3600)}")
