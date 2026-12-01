"""Löpande uppföljning av handelsförslag + utvärdering av tidigare analyser."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

STORE = Path(__file__).resolve().parent.parent / "proposals.json"
PENDING, OPEN, T1_HIT, STOPPED, INVALIDATED, EXPIRED = "VÄNTAR", "ÖPPEN", "MÅL1_NÅTT", "STOPPAD", "OGILTIG", "UTGÅNGEN"
CLOSED = {T1_HIT, STOPPED, INVALIDATED, EXPIRED}
PENDING_MAX_BARS = 15


def load(path: Path = STORE) -> list[dict]:
    return json.loads(path.read_text()) if path.exists() else []


def save(items: list[dict], path: Path = STORE) -> None:
    path.write_text(json.dumps(items, indent=2, ensure_ascii=False, default=str))


def add_proposal(item: dict, a: dict, source: str, path: Path = STORE) -> dict | None:
    """Spara förslag (endast BEVAKA/MÖJLIG ENTRY). Dubblett av pågående förslag ignoreras."""
    items = load(path)
    if any(p["name"] == item["name"] and p["state"] not in CLOSED for p in items):
        return None
    p = {
        "id": f"{item['name']}-{a['last_bar']:%Y%m%d}", "name": item["name"], "item": item, "source": source,
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "last_bar": a["last_bar"].isoformat(), "price": a["close"], "status_at_creation": a["status"],
        "score": a["score"], "atr": a["atr"], "plan": a["plan"], "state": PENDING, "events": [], "R": None,
    }
    items.append(p)
    save(items, path)
    return p


def update(p: dict, df: pd.DataFrame, now_eval: dict | None = None) -> list[str]:
    """Spela upp barer efter förslagets skapande. Returnerar nya händelser/varningar."""
    msgs: list[str] = []
    if p["state"] in CLOSED:
        return msgs
    pl = p["plan"]
    entry, stop, t1 = pl["entries"][0]["price"], pl["stop"], pl["t1"]
    risk = entry - stop
    cost_r = entry * pl["cost_pct"] / 100 / risk
    since = pd.Timestamp(p["last_bar"])
    new = df[df.index > since]
    seen = p.setdefault("bars_seen", 0)
    done = set(p.get("done_bars", []))
    for ts, b in new.iterrows():
        key = ts.isoformat()
        if key in done:
            continue
        done.add(key)
        p["bars_seen"] += 1
        if p["state"] == PENDING:
            if b["low"] <= entry:
                p["state"] = OPEN
                p["entry_bar"] = key
                p["bars_seen"] = 0
                msgs.append(f"{p['name']}: entry-nivå {entry:.2f} nåddes {ts:%Y-%m-%d}.")
                # samma bar kan även stoppa/nå mål -> konservativt stop först
                if b["low"] <= stop:
                    _close(p, STOPPED, -1.0 - cost_r, msgs, ts)
                elif b["high"] >= t1:
                    _close(p, T1_HIT, pl["rr_net"], msgs, ts)
            elif b["close"] < stop:
                _close(p, INVALIDATED, None, msgs, ts, f"stängde under stop ({stop:.2f}) innan entry – analysen håller inte.")
            elif p["bars_seen"] >= PENDING_MAX_BARS:
                _close(p, EXPIRED, None, msgs, ts, "entry nåddes aldrig inom tidsramen.")
        elif p["state"] == OPEN:
            if b["low"] <= stop:
                _close(p, STOPPED, -1.0 - cost_r, msgs, ts, f"stop {stop:.2f} nåddes – stäng positionen.")
            elif b["high"] >= t1:
                _close(p, T1_HIT, pl["rr_net"], msgs, ts, f"första vinstmålet {t1:.2f} nåddes.")
            elif p["bars_seen"] >= pl["horizon_bars"] * 2:
                R = (b["close"] - entry) / risk - cost_r
                _close(p, EXPIRED, R, msgs, ts, f"tidshorisonten passerad (R≈{R:.2f}).")
    p["done_bars"] = sorted(done)

    if p["state"] in CLOSED or df.empty:
        return msgs
    last = df.iloc[-1]
    if p["state"] == OPEN and last["close"] >= entry + 0.75 * (t1 - entry):
        msgs.append(f"{p['name']}: närmar sig första vinstmålet {t1:.2f} (kurs {last['close']:.2f}) – överväg vinsthemtagning/trailing stop.")
    if p["state"] == PENDING and 0 <= last["low"] - entry <= 0.5 * (p.get("atr") or risk):
        msgs.append(f"{p['name']}: kursen är nära entry {entry:.2f}.")
    if now_eval and now_eval["status"] in ("KÖP INTE",) and p["state"] == PENDING:
        msgs.append(f"{p['name']}: marknadsläget har försämrats ({now_eval['status']}) – analysens förutsättningar håller sannolikt inte längre.")
    if now_eval and p["state"] == OPEN and now_eval["downtrend"]:
        msgs.append(f"{p['name']}: trenden har blivit negativ (pris och SMA50 under SMA200) – omvärdera.")
    return msgs


def _close(p, state, R, msgs, ts, note=""):
    p["state"], p["R"], p["closed_bar"] = state, R, ts.isoformat()
    p["events"].append(f"{ts:%Y-%m-%d} {state}")
    msgs.append(f"{p['name']}: {state}" + (f" – {note}" if note else ""))


def review(items: list[dict]) -> str:
    done = [p for p in items if p["state"] in (T1_HIT, STOPPED) or (p["state"] == EXPIRED and p.get("R") is not None)]
    if not items:
        return "Inga sparade förslag ännu."
    lines = [f"Förslag totalt: {len(items)}  (pågående: {sum(p['state'] in (PENDING, OPEN) for p in items)})"]
    for st in (T1_HIT, STOPPED, INVALIDATED, EXPIRED):
        lines.append(f"  {st}: {sum(p['state'] == st for p in items)}")
    if done:
        R = [p["R"] for p in done]
        wins = sum(r > 0 for r in R)
        lines.append(f"Avslutade affärer: {len(done)}, vinstandel {wins / len(done):.0%}, snitt-R {sum(R) / len(R):+.2f} (efter avgifter)")
        if len(done) < 20:
            lines.append("  OBS: för få affärer för slutsatser – utfallet kan vara slump.")
        by = {}
        for p in done:
            by.setdefault(p["status_at_creation"], []).append(p["R"])
        for k, v in by.items():
            lines.append(f"  vid skapande {k}: n={len(v)}, snitt-R {sum(v) / len(v):+.2f}")
    else:
        lines.append("Inga avslutade affärer att utvärdera ännu.")
    return "\n".join(lines)
