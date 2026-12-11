"""Positioner: pappershandel + manuellt registrerade verkliga affärer. ALDRIG orderläggning.

Principer
- 'paper' och 'real' är helt separata (mode-kolumn) och summeras aldrig ihop.
- Hävstångsprodukter modelleras INTE som underliggande*hävstång: dagligen ombalanserade produkter
  kedjas dag för dag, mini-futures räknas mot finansieringsnivå med knock-out. Verkliga produkter
  följs via deras egen kurs (Yahoo-symbol eller manuell kurs). Saknas kurs visas ingen avkastning.
- Pappershandel är en MODELL med uppskattade kostnader (spread, slippage, courtage, finansiering).
"""
from __future__ import annotations

import json
import math
import time
from datetime import datetime, timezone

from . import db
from .config import load_config

# --------------------------------------------------------------------- konto
def paper_account() -> dict:
    a = db.one("SELECT * FROM paper_account WHERE id=1")
    if not a:
        cap = load_config()["paper"]["default_capital"]
        db.x("INSERT INTO paper_account(id,capital,currency,created_at) VALUES(1,?,?,?)", (cap, "SEK", db.now()))
        a = db.one("SELECT * FROM paper_account WHERE id=1")
    return a


def set_paper_capital(capital: float) -> dict:
    if not math.isfinite(capital) or capital <= 0 or capital > 1e12:
        raise ValueError("kapital måste vara ett ändligt tal > 0")
    paper_account()
    db.x("UPDATE paper_account SET capital=? WHERE id=1", (capital,))
    return paper_account()


# ---------------------------------------------------------------- instrument
def find_instrument(d: dict):
    row = None
    if d.get("isin"):
        row = db.one("SELECT id FROM instruments WHERE isin=?", (d["isin"],))
    if not row and d.get("ticker"):
        row = db.one("SELECT id FROM instruments WHERE ticker=? AND name=?", (d["ticker"], d["name"]))
    if not row:
        row = db.one("SELECT id FROM instruments WHERE name=? AND COALESCE(isin,'')=COALESCE(?,'')", (d["name"], d.get("isin")))
    return row


def get_or_create_instrument(d: dict) -> int:
    row = find_instrument(d)
    if row:
        return row["id"]
    typ = d.get("type", "plain")
    if typ not in ("plain", "daily_leveraged", "mini"):
        raise ValueError("instrumenttyp måste vara plain, daily_leveraged eller mini")
    return db.x("INSERT INTO instruments(name,ticker,isin,underlying_asset_id,type,direction,leverage,financing_level,knockout_level,ratio,price_symbol,currency,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (d["name"], d.get("ticker"), d.get("isin"), d.get("underlying_asset_id"), typ, int(d.get("direction", 1)),
                 float(d.get("leverage", 1)), d.get("financing_level"), d.get("knockout_level"), float(d.get("ratio", 1) or 1),
                 d.get("price_symbol"), d.get("currency", "SEK"), db.now()))


def add_manual_quote(instrument_id: int, price: float, ts: int | None = None) -> None:
    if not (price > 0 and math.isfinite(price)):
        raise ValueError("pris måste vara ett ändligt tal > 0")
    if ts is not None and ts > db.now() + 300:
        raise ValueError("tidpunkten ligger i framtiden")
    db.x("INSERT INTO instrument_quotes(instrument_id,price,ts,source) VALUES(?,?,?,'manuell')", (instrument_id, price, ts or db.now()))


_SYMQ: dict[str, tuple[float, dict | None]] = {}


def instrument_price(ins: dict, md) -> dict:
    """Instrumentets EGNA kurs. status: OK | MANUELL | GAMMAL | SAKNAS. Fabricerar aldrig något."""
    if ins.get("price_symbol"):
        s = ins["price_symbol"]
        t, v = _SYMQ.get(s, (0, None))
        if time.time() - t > 30:
            v = md.symbol_quote(s)
            _SYMQ[s] = (time.time(), v)
        if v:
            age = time.time() - v["ts"]
            return {"price": v["price"], "ts": v["ts"], "source": v["source"], "status": "OK" if age < 3 * 86400 else "GAMMAL"}
    q = db.one("SELECT * FROM instrument_quotes WHERE instrument_id=? ORDER BY ts DESC LIMIT 1", (ins["id"],))
    if q:
        age = time.time() - q["ts"]
        return {"price": q["price"], "ts": q["ts"], "source": "manuell", "status": "MANUELL" if age < 12 * 3600 else "GAMMAL"}
    return {"price": None, "ts": None, "source": None, "status": "SAKNAS"}


# ------------------------------------------------------------------ modeller
def _dt(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).date()


def fair_value(model: dict, p_now: float, now_ts: float, daily: list[dict], partial_last: bool) -> dict:
    """Modellerat verkligt värde per enhet för pappersprodukter. daily = dagsbarer (dict ts,h,l,c)."""
    typ = model["type"]
    if typ == "plain":
        return {"fair": p_now, "ko": False}
    entry_ts, p0 = model["entry_ts"], model["p0"]
    since = [b for b in daily if _dt(b["ts"]) >= _dt(entry_ts)]
    if typ == "daily_leveraged":
        lev, dr = model["lev"], model["dir"]
        cost = ((lev - 1) * model["fin_rate"] + model["prod_fee"]) / 100 / 365
        idx, prev, prev_ts = 100.0, p0, entry_ts
        done = since[:-1] if (partial_last and since) else since
        for b in done:
            idx *= max(0.0, 1 + dr * lev * (b["c"] / prev - 1))
            idx *= 1 - cost * max(0, (b["ts"] - prev_ts) / 86400)
            prev, prev_ts = b["c"], max(b["ts"], prev_ts)
        idx *= max(0.0, 1 + dr * lev * (p_now / prev - 1))
        idx *= 1 - cost * max(0, (now_ts - prev_ts) / 86400)
        return {"fair": idx, "ko": idx <= 0}
    if typ == "mini":
        dr = model["dir"]
        days = max(0, (now_ts - entry_ts) / 86400)
        fl = model["fin_level0"] * (1 + dr * model["fin_rate"] / 100 * days / 365)
        ko_lvl = model.get("ko_level")
        knocked = False
        if ko_lvl:
            lows = [b["l"] for b in since] + [p_now]
            highs = [b["h"] for b in since] + [p_now]
            knocked = (dr == 1 and min(lows) <= ko_lvl) or (dr == -1 and max(highs) >= ko_lvl)
        fair = 0.0 if knocked else max(0.0, dr * (p_now - fl)) * model["ratio"]
        return {"fair": fair, "ko": knocked, "financing_level": fl}
    raise ValueError(typ)


def _model_from(ins: dict, p0: float, cfg: dict, entry_ts: int) -> dict:
    pc = cfg["paper"]
    typ = ins["type"]
    hs = (pc["spread_pct"] if typ == "plain" else pc["lev_spread_pct"]) / 2
    return {"type": typ, "lev": ins["leverage"], "dir": ins["direction"], "fin_level0": ins["financing_level"],
            "ko_level": ins["knockout_level"], "ratio": ins["ratio"] or 1.0, "p0": p0, "entry_ts": entry_ts,
            "fin_rate": pc["financing_rate_pct"], "prod_fee": pc["product_fee_pct"],
            "half_spread_pct": hs, "slip_pct": pc["slippage_pct"], "fee_pct": pc["fee_pct"], "min_fee": pc["min_fee"]}


def _fee(m: dict, amount: float) -> float:
    return max(m["min_fee"], amount * m["fee_pct"] / 100)


def _daily(md, asset_id):
    d = md.get_bars(asset_id, "1d")
    return d["bars"], d["partial_last"]


# --------------------------------------------------------------- paper öppna
def open_paper(md, asset_id: str, stake: float, instrument: dict | None = None, proposal_id: str | None = None,
               order_type: str = "market", limit_price: float | None = None, note: str = "", override: bool = False) -> dict:
    cfg = load_config()
    acct = paper_account()
    if not isinstance(stake, (int, float)) or isinstance(stake, bool) or not math.isfinite(stake) or stake <= 0 or stake > 1e9:
        raise ValueError("insats måste vara ett tal > 0")
    if limit_price is not None and (not isinstance(limit_price, (int, float)) or not math.isfinite(limit_price) or limit_price <= 0):
        raise ValueError("limit-pris måste vara ett tal > 0")
    free = acct["capital"] + _realized_total("paper") - _open_cost("paper")
    if stake > free + 1e-9:
        raise ValueError(f"insatsen {stake:,.0f} överstiger ledigt virtuellt kapital {free:,.0f}")
    ins_d = dict(instrument or {})
    ins_d.setdefault("type", "plain")
    ins_d.setdefault("name", f"{md.asset(asset_id)['name']} (paper)" if ins_d["type"] == "plain" else f"Paper {ins_d['type']} x{ins_d.get('leverage', 1)}")
    ins_d["underlying_asset_id"] = asset_id
    for k_ in ("leverage", "financing_level"):
        v_ = ins_d.get(k_)
        if v_ is not None and (isinstance(v_, bool) or not isinstance(v_, (int, float)) or not math.isfinite(v_) or v_ <= 0 or v_ > 1e9):
            raise ValueError(f"{k_} måste vara ett tal > 0")
    if ins_d["type"] == "mini" and not ins_d.get("financing_level"):
        raise ValueError("mini-future kräver financing_level")
    if ins_d["type"] != "plain" and ins_d.get("leverage", 1) < 1:
        raise ValueError("hävstång måste vara ≥ 1")
    if ins_d.get("leverage", 1) > 50:
        raise ValueError("hävstång över 50 stöds inte")
    ins_id = get_or_create_instrument({**ins_d, "name": ins_d["name"] + ("" if "simulerad" in ins_d["name"] or ins_d["type"] == "plain" else " (simulerad)")})
    ins = db.one("SELECT * FROM instruments WHERE id=?", (ins_id,))
    snap = None
    strategy = None
    if proposal_id:
        from . import proposals
        snap = proposals.latest_snap(proposal_id)
        pv = db.one("SELECT current_version, strategy FROM proposals WHERE id=?", (proposal_id,))
        strategy, ver = pv["strategy"], pv["current_version"]
    else:
        ver = None
    from . import risk
    loss_pct = None
    if snap:
        e0 = snap["plan"]["entries"][0]["price"]
        sd = (e0 - snap["plan"]["stop"]) / e0
        lev = ins["leverage"] if ins["type"] != "plain" else 1
        loss_pct = min(100.0, lev * sd * 100 + (cfg["paper"]["lev_spread_pct"] if lev > 1 else cfg["paper"]["spread_pct"]) + 2 * cfg["paper"]["slippage_pct"])
    lev_g = ins["leverage"] if ins["type"] != "plain" else 1
    if ins["type"] == "mini" and ins["financing_level"]:                      # mini-future: faktisk hävstång följer av finansieringsnivån
        try:
            pu = md.quote(asset_id)["price"]
            dist = ins["direction"] * (pu - ins["financing_level"])
            if pu and dist > 0:
                lev_g = max(lev_g, pu / dist)
        except Exception:  # noqa: BLE001
            pass
    gt = risk.gate("paper", asset_id, stake, lev_g, loss_pct)
    if not gt["allowed"]:
        if not override:
            raise ValueError("Regelbrott: " + " | ".join(gt["blocks"]))
        db.event("rule_override", "Paper-affär genomförd trots regelbrott: " + " | ".join(gt["blocks"]), "high", asset_id, proposal_id, dedupe=f"ovr:{asset_id}:{db.now()}")
    q = md.quote(asset_id, force=True)
    if q["price"] is None:
        raise ValueError("Ingen verifierad kurs – kan inte registrera simulerad entry.")
    st = q["freshness"]["state"]
    state, fill_price_u = "open", None
    if order_type == "market":
        if st in ("NO_DATA", "CACHAD", "FÖRSENAD"):
            raise ValueError(f"Kursen är inte aktuell ({q['freshness']['label']}). Använd limit-order eller vänta på färsk data.")
        fill_price_u = q["price"]
    elif order_type == "limit":
        lp = limit_price or (snap["plan"]["entries"][0]["price"] if snap else None)
        if not lp:
            raise ValueError("limit-pris saknas")
        limit_price = lp
        if q["price"] <= lp and st not in ("NO_DATA", "CACHAD", "FÖRSENAD"):
            fill_price_u = min(q["price"], lp)
        else:
            state = "PENDING"
    else:
        raise ValueError("order_type måste vara market eller limit")
    pid = db.x("INSERT INTO positions(mode,proposal_id,asset_id,instrument_id,state,opened_at,plan_json,plan_version,order_type,limit_price,stake,note,strategy,underlying_entry) "
               "VALUES('paper',?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (proposal_id, asset_id, ins_id, state, db.now(), db.dumps(snap) if snap else None, ver, order_type, limit_price, stake, note, strategy, fill_price_u))
    if proposal_id:
        db.x("UPDATE proposals SET user_state='PAPER' WHERE id=? AND user_state IN ('NY','BEVAKAS')", (proposal_id,))
    db.event("paper_open" if state == "open" else "paper_pending", f"Paper #{pid}: {'öppnad' if state == 'open' else 'limit-order väntar'} på {ins['name']}",
             "info", asset_id, proposal_id, pid)
    if state == "open":
        _fill_paper(md, pid, fill_price_u, int(q.get("ts") or time.time()))
    return position_view(md, pid)


def _fill_paper(md, pid: int, p_u: float, ts: int) -> None:
    cfg = load_config()
    pos = db.one("SELECT * FROM positions WHERE id=?", (pid,))
    ins = db.one("SELECT * FROM instruments WHERE id=?", (pos["instrument_id"],))
    m = _model_from(ins, p_u, cfg, ts)
    fair0 = p_u if ins["type"] == "plain" else (100.0 if ins["type"] == "daily_leveraged" else max(1e-9, ins["direction"] * (p_u - ins["financing_level"]) * (ins["ratio"] or 1)))
    buy = fair0 * (1 + (m["half_spread_pct"] + m["slip_pct"]) / 100)
    fee = _fee(m, pos["stake"])
    qty = (pos["stake"] - fee) / buy
    m["fair0"] = fair0
    with db.tx() as c:
        c.execute("UPDATE positions SET state='open', underlying_entry=?, model_json=?, opened_at=? WHERE id=?", (p_u, json.dumps(m), ts, pid))
        c.execute("INSERT INTO trades(position_id,side,qty,price,fees,ts,underlying_price,note) VALUES(?,?,?,?,?,?,?,?)",
                  (pid, "buy", qty, buy, fee, ts, p_u, "simulerad fyllning (spread+slippage+courtage ingår)"))


def close_paper(md, pid: int, qty: float | None = None) -> dict:
    pos = db.one("SELECT * FROM positions WHERE id=? AND mode='paper'", (pid,))
    if not pos or pos["state"] not in ("open", "PENDING"):
        raise ValueError("ingen öppen pappersposition")
    if pos["state"] == "PENDING":
        db.x("UPDATE positions SET state='cancelled', closed_at=? WHERE id=?", (db.now(), pid))
        return position_view(md, pid)
    v = position_view(md, pid)
    q = md.quote(pos["asset_id"], force=True)
    if q["price"] is None or q["freshness"]["state"] in ("NO_DATA", "CACHAD", "FÖRSENAD"):
        raise ValueError(f"Ingen aktuell kurs att stänga mot ({q['freshness']['label']}).")
    m = json.loads(pos["model_json"])
    daily, partial = _daily(md, pos["asset_id"])
    fv = fair_value(m, q["price"], q.get("ts") or time.time(), daily, partial)
    sell = fv["fair"] * (1 - (m["half_spread_pct"] + m["slip_pct"]) / 100)
    open_qty = v["qty"]
    if qty is not None and (not math.isfinite(float(qty)) or float(qty) <= 0):
        raise ValueError("antal måste vara ett ändligt tal > 0")
    qty = min(qty or open_qty, open_qty)
    fee = _fee(m, qty * sell)
    with db.tx() as c:
        c.execute("INSERT INTO trades(position_id,side,qty,price,fees,ts,underlying_price,note) VALUES(?,?,?,?,?,?,?,?)",
                  (pid, "sell", qty, sell, fee, int(time.time()), q["price"], "simulerad stängning" + (" (KNOCK-OUT)" if fv["ko"] else "")))
        if abs(qty - open_qty) < 1e-9:
            c.execute("UPDATE positions SET state='closed', closed_at=? WHERE id=?", (int(time.time()), pid))
    db.event("paper_close", f"Paper #{pid} stängd", "info", pos["asset_id"], pos["proposal_id"], pid)
    return position_view(md, pid)


# -------------------------------------------------------------- verklig affär
def _register_real_tx(md, d, side, qty, price, fees, ts, up):
    """Position + första affär skapas i en och samma transaktion: ett fel lämnar aldrig en halv position kvar."""
    ins_id = d.get("instrument_id") or get_or_create_instrument({
        "name": d["instrument_name"], "ticker": d.get("ticker"), "isin": d.get("isin"), "underlying_asset_id": d["asset_id"],
        "type": d.get("instrument_type", "plain"), "direction": d.get("direction", 1), "leverage": d.get("leverage", 1),
        "financing_level": d.get("financing_level"), "knockout_level": d.get("knockout_level"), "ratio": d.get("ratio", 1),
        "price_symbol": d.get("price_symbol"), "currency": d.get("currency", "SEK")})
    if d.get("instrument_id") and not db.one("SELECT 1 x FROM instruments WHERE id=?", (d["instrument_id"],)):
        raise ValueError("okänt instrument (instrument_id)")
    pos = db.one("SELECT * FROM positions WHERE mode='real' AND instrument_id=? AND state='open'", (ins_id,))
    if side == "buy":
        if not pos:
            snap, ver, strat = None, None, None
            if d.get("proposal_id"):
                from . import proposals
                snap = proposals.latest_snap(d["proposal_id"])
                pv = db.one("SELECT current_version,strategy FROM proposals WHERE id=?", (d["proposal_id"],))
                if not pv:
                    raise ValueError("okänt förslag (proposal_id)")
                ver, strat = pv["current_version"], pv["strategy"]
            elif d.get("plan"):                                   # plan från KÖPLÄGE-kortet (strategisignal)
                pp = d["plan"]
                e0, st0, t10 = float(pp["entry"]), float(pp["stop"]), float(pp["t1"])
                if not (st0 < e0 < t10):
                    raise ValueError("planen måste ha stop < entry < mål")
                t20 = float(pp.get("t2") or t10)
                hold = int(pp["hold_days"]) if pp.get("hold_days") is not None else 20
                if not (all(math.isfinite(v) for v in (e0, st0, t10, t20)) and t20 >= t10):
                    raise ValueError("planens nivåer måste vara ändliga tal och mål 2 minst lika högt som mål 1")
                if not 1 <= hold <= 400:
                    raise ValueError("planens hålltid måste vara 1–400 dagar")
                snap = {"plan": {"entries": [{"price": e0}], "stop": st0, "t1": t10, "t2": t20, "horizon_bars": hold}}
                ver, strat = 1, d.get("strategy")
            pid = db.x("INSERT INTO positions(mode,proposal_id,asset_id,instrument_id,broker,state,opened_at,plan_json,plan_version,note,underlying_entry,strategy) "
                       "VALUES('real',?,?,?,?,'open',?,?,?,?,?,?)",
                       (d.get("proposal_id"), d["asset_id"], ins_id, d.get("broker", "Avanza"), ts, db.dumps(snap) if snap else None, ver,
                        d.get("note", ""), up, strat))
            if d.get("proposal_id"):
                db.x("UPDATE proposals SET user_state='VERKLIG' WHERE id=? AND user_state IN ('NY','BEVAKAS','PAPER')", (d["proposal_id"],))
        else:
            pid = pos["id"]
    else:
        if not pos:
            raise ValueError("ingen öppen position att sälja i detta instrument")
        pid = pos["id"]
        if qty > _calc(pid)["open_qty"] + 1e-9:
            raise ValueError("du säljer fler än du äger enligt registrerade affärer")
    if side == "sell" and not _timeline_ok(pid, {"side": "sell", "qty": qty, "ts": ts, "id": 10**12}):
        raise ValueError("försäljningen ligger före köpet i tid (eller säljer mer än du ägde då) – kontrollera tidpunkten")
    if not d.get("allow_duplicate") and db.one("SELECT 1 x FROM trades WHERE position_id=? AND side=? AND qty=? AND price=? AND ABS(ts-?)<90", (pid, side, qty, price, ts)):
        raise ValueError("Exakt samma affär (samma antal, kurs och tid) är redan registrerad – troligen dubbeltryck. Har du verkligen gjort två lika affärer (t.ex. två delfyllningar), bekräfta när appen frågar.")
    c = db.conn()
    c.execute("INSERT INTO trades(position_id,side,qty,price,fees,ts,underlying_price,note) VALUES(?,?,?,?,?,?,?,?)",
              (pid, side, qty, price, fees, ts, up, d.get("note", "")))
    if side == "sell" and abs(_calc(pid)["open_qty"]) < 1e-9:
        c.execute("UPDATE positions SET state='closed', closed_at=? WHERE id=?", (ts, pid))
    return pid, ins_id


def _touch_limits() -> None:
    try:
        from . import risk
        risk.limits_status("real")
    except Exception:  # noqa: BLE001 – får aldrig stoppa registreringen
        pass


def register_real(md, d: dict) -> dict:
    """Registrera en affär som användaren själv gjort hos mäklaren. Ingen order skickas någonstans."""
    side = d["side"]
    if side not in ("buy", "sell"):
        raise ValueError("side måste vara buy eller sell")
    qty, price = float(d["qty"]), float(d["price"])
    fees = float(d.get("fees", 0) or 0)
    if not all(math.isfinite(v) for v in (qty, price, fees)) or qty <= 0 or price <= 0 or fees < 0 or qty > 1e9 or price > 1e9 or fees > 1e9:
        raise ValueError("antal och pris måste vara ändliga tal > 0, avgifter ≥ 0")
    for k in ("leverage", "ratio", "financing_level", "knockout_level", "underlying_price"):
        v = d.get(k)
        if v is not None and (not math.isfinite(float(v)) or abs(float(v)) > 1e9):
            raise ValueError(f"{k} måste vara ett ändligt tal")
    if d.get("leverage") is not None and not (0 < float(d["leverage"]) <= 100):
        raise ValueError("hävstången måste vara mellan 0 och 100 (t.ex. 3 för X3)")
    ts = int(d.get("ts") or time.time())
    if ts > time.time() + 300:
        raise ValueError("tidpunkten ligger i framtiden")
    if ts < 946684800:
        raise ValueError("tidpunkten är orimligt gammal")
    if d.get("direction", 1) not in (1, -1):
        raise ValueError("direction måste vara 1 (BULL/lång) eller -1 (BEAR/kort)")
    dir_ = d.get("direction", 1)
    irow = db.one("SELECT direction FROM instruments WHERE id=?", (d["instrument_id"],)) if d.get("instrument_id") else None
    if not irow and d.get("instrument_name"):                                    # befintlig produkt (samma ISIN/ticker/namn): riktningen följer av produkten, inte av ett fält som lätt lämnas på 1
        found = find_instrument({"name": d["instrument_name"], "ticker": d.get("ticker"), "isin": d.get("isin")})
        irow = db.one("SELECT direction FROM instruments WHERE id=?", (found["id"],)) if found else None
    if irow and irow["direction"] == -1:
        dir_ = -1                                                                # BEAR om antingen anropet eller den redan registrerade produkten säger det
    if dir_ == -1 and (d.get("plan") or d.get("proposal_id")) and side == "buy":
        raise ValueError("planerna i appen är för köp (BULL). En BEAR-produkt kan inte följa en köpplan – registrera den utan plan.")
    if d.get("plan"):
        pp = d["plan"]
        try:
            e0, st0, t10 = float(pp["entry"]), float(pp["stop"]), float(pp["t1"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("planen saknar entry/stop/mål")
        if not all(math.isfinite(v) for v in (e0, st0, t10)) or not (0 < st0 < e0 < t10):
            raise ValueError("planen måste ha 0 < stop < entry < mål")
    if not d.get("asset_id") or not md.asset(d["asset_id"]):
        raise ValueError("välj underliggande tillgång (asset_id)")
    up = d.get("underlying_price")
    if up is None:
        try:  # underliggande pris vid registreringen, endast om tidpunkten är 'nu' (±10 min)
            if abs(ts - time.time()) < 600:
                up = md.quote(d["asset_id"])["price"]
        except Exception:  # noqa: BLE001
            up = None
    if d.get("instrument_type") == "mini" and d.get("financing_level") and up and not d.get("instrument_id"):
        fin, dr = float(d["financing_level"]), d.get("direction", 1)             # mini-future: hävstången följer av finansieringsnivån, inte av ett fält som lätt lämnas på 1
        dist = (up - fin) if dr == 1 else (fin - up)
        if dist > 0:
            d = {**d, "leverage": min(100.0, max(float(d.get("leverage") or 1), round(up / dist, 1)))}
    with db.tx():
        pid, ins_id = _register_real_tx(md, d, side, qty, price, fees, ts, up)
    _touch_limits()                                                              # förlustspärren sparas direkt (annars kan en raderad förlustaffär hinna försvinna innan någon läst gränserna)
    rule_warn = []
    if side == "buy":
        from . import risk
        pl = db.one("SELECT plan_json FROM positions WHERE id=?", (pid,))["plan_json"]
        ins_row = db.one("SELECT leverage,type FROM instruments WHERE id=?", (ins_id,))
        lv = ins_row["leverage"] if ins_row["type"] != "plain" else 1
        lp = None
        if pl:
            pp = json.loads(pl)["plan"]
            e_eff = up or pp["entries"][0]["price"]                                   # faktisk ingång, inte planens
            lp = min(100.0, lv * max(0.0, e_eff - pp["stop"]) / e_eff * 100)
        g = risk.gate("real", d["asset_id"], qty * price, lv, lp)
        # position finns redan i räkningen; ta bort 'max positioner' och öppen risk-dubbelräkning vid efterregistrering
        rule_warn = [b for b in g["blocks"] if "Max antal samtidiga" not in b and "öppen risk skulle" not in b and "exponering skulle" not in b and "redan en öppen position" not in b]
        try:                                                                       # tilläggsköp: gränserna gäller hela positionen och alla positioner, inte bara den här affären
            nb = db.one("SELECT COUNT(*) n FROM trades WHERE position_id=? AND side='buy'", (pid,))["n"]
            if nb > 1:
                if d.get("plan") or d.get("proposal_id"):
                    old_stop = (json.loads(pl)["plan"]["stop"]) if pl else None
                    rule_warn.append("Tilläggsköp: positionens ursprungliga plan gäller fortfarande" + (f" (stop {old_stop:g})" if old_stop else "") + " – en ny plan i det här köpet ändrar den inte.")
                ls = risk.limits_status("real")
                prof = ls["profile"]
                if prof.get("max_leveraged_exposure") and ls["exposure"] > prof["max_leveraged_exposure"] + 1e-9:
                    rule_warn.append(f"Total hävstångsexponering {ls['exposure']:,.0f} kr > din gräns {prof['max_leveraged_exposure']:,.0f} kr.".replace(",", " "))
                if prof.get("max_open_risk") and ls["open_risk"] > prof["max_open_risk"] + 1e-9:
                    rule_warn.append(f"Total öppen risk {ls['open_risk']:,.0f} kr > din gräns {prof['max_open_risk']:,.0f} kr.".replace(",", " "))
                cc = _calc(pid)
                pos_risk = cc["open_cost"] * (min(1.0, lp / 100) if lp is not None else 1.0)
                if lp is not None and prof.get("max_loss_per_trade") and pos_risk > prof["max_loss_per_trade"] + 1e-9:
                    rule_warn.append(f"Hela positionens förlust vid stop ≈ {pos_risk:,.0f} kr > din gräns per affär {prof['max_loss_per_trade']:,.0f} kr.".replace(",", " "))
        except Exception:  # noqa: BLE001 – extrakontrollen får aldrig förhindra att affären loggas
            pass
        if rule_warn:
            db.event("rule_breach", f"Registrerad affär bryter mot dina regler: {' | '.join(rule_warn)}", "high", d["asset_id"], d.get("proposal_id"), pid, dedupe=f"rb:{pid}:{ts}")
    db.event("real_trade", f"Verklig affär registrerad: {side} {qty:g} @ {price:g} (position #{pid}) – manuellt gjord hos mäklare", "info",
             d["asset_id"], d.get("proposal_id"), pid)
    v = position_view(md, pid)
    v["rule_warnings"] = rule_warn
    return v




def _timeline_ok(pid: int, extra: dict | None = None, skip_id: int | None = None) -> bool:
    """Håller antalet sig ≥ 0 i varje ögonblick om man spelar upp alla affärer i tidsordning (med ev. extra affär)? Hindrar fantomvinster av efterregistrerade säljar."""
    tr = [t for t in db.q("SELECT id,side,qty,ts FROM trades WHERE position_id=?", (pid,)) if t["id"] != skip_id]
    if extra:
        tr.append(extra)
    q = 0.0
    for t in sorted(tr, key=lambda t: (t["ts"], 0 if t["side"] == "buy" else 1, t["id"])):
        q += t["qty"] if t["side"] == "buy" else -t["qty"]
        if q < -1e-9:
            return False
    return True


def delete_real_trade(md, trade_id: int) -> dict:
    """Ta bort en felregistrerad VERKLIG affär (ångra misstag). Positionen räknas om; är det positionens enda affär tas positionen bort.
    Ingenting skickas till mäklaren – det här rättar bara appens egen logg. Händelsen sparas som revisionsspår."""
    t = db.one("SELECT t.*, p.mode, p.asset_id FROM trades t JOIN positions p ON p.id=t.position_id WHERE t.id=?", (trade_id,))
    if not t:
        raise ValueError("affären finns inte")
    _touch_limits()
    if t["mode"] != "real":
        raise ValueError("bara verkliga affärer kan tas bort här")
    pid = t["position_id"]
    if not _timeline_ok(pid, None, skip_id=trade_id):
        raise ValueError("kan inte ta bort köpet så länge det finns försäljningar som bygger på det – ta bort försäljningen först")
    cur = db.one("SELECT state,instrument_id FROM positions WHERE id=?", (pid,))
    if cur and cur["state"] == "closed" and t["side"] == "sell" and db.one("SELECT 1 x FROM positions WHERE mode='real' AND instrument_id=? AND state='open' AND id<>?", (cur["instrument_id"], pid)):
        raise ValueError("kan inte ta bort säljet: samma produkt har köpts igen i en annan öppen position. Ta bort den nya positionens affärer först.")
    with db.tx() as c:
        c.execute("DELETE FROM trades WHERE id=?", (trade_id,))
        left = c.execute("SELECT COUNT(*) n FROM trades WHERE position_id=?", (pid,)).fetchone()["n"]
        if left == 0:
            pr = c.execute("SELECT proposal_id FROM positions WHERE id=?", (pid,)).fetchone()
            c.execute("DELETE FROM positions WHERE id=?", (pid,))
            if pr and pr["proposal_id"]:                                          # förslaget som markerades VERKLIG ska bevakas igen, annars försvinner det ur bevakningen
                c.execute("UPDATE proposals SET user_state='BEVAKAS' WHERE id=? AND user_state='VERKLIG'", (pr["proposal_id"],))
        else:
            qty = _calc(pid)["open_qty"]
            if abs(qty) < 1e-9:
                last = c.execute("SELECT MAX(ts) m FROM trades WHERE position_id=?", (pid,)).fetchone()["m"]
                c.execute("UPDATE positions SET state='closed', closed_at=? WHERE id=?", (last, pid))
            else:
                c.execute("UPDATE positions SET state='open', closed_at=NULL WHERE id=?", (pid,))
    db.event("trade_deleted", f"Verklig affär #{trade_id} ({t['side']} {t['qty']:g} @ {t['price']:g}) borttagen ur loggen (position #{pid})", "info", t["asset_id"], None, pid,
             dedupe=f"del:{trade_id}")
    return {"deleted": trade_id, "position_removed": left == 0}


# ----------------------------------------------------------------- beräkning
def _calc(pid: int) -> dict:
    """Genomsnittsmetoden. Köpavgifter ingår i anskaffningsvärdet, säljavgifter dras från intäkten."""
    tr = db.q("SELECT * FROM trades WHERE position_id=? ORDER BY ts, CASE side WHEN 'buy' THEN 0 ELSE 1 END, id", (pid,))
    qty = cost = realized = bought = sold = fees = 0.0
    for t in tr:
        if t["side"] == "buy":
            qty += t["qty"]
            cost += t["qty"] * t["price"] + t["fees"]
            bought += t["qty"] * t["price"] + t["fees"]
        else:
            avg = cost / qty if qty else 0
            realized += t["qty"] * t["price"] - t["fees"] - avg * t["qty"]
            sold += t["qty"] * t["price"] - t["fees"]
            cost -= avg * t["qty"]
            qty -= t["qty"]
        fees += t["fees"]
    if abs(qty) < 1e-9:
        qty = cost = 0.0
    return {"open_qty": qty, "open_cost": cost, "avg_cost": cost / qty if qty else None, "realized": realized,
            "total_bought": bought, "total_sold": sold, "fees": fees, "trades": tr}


def _open_cost(mode: str) -> float:
    return sum(_calc(p["id"])["open_cost"] for p in db.q("SELECT id FROM positions WHERE mode=? AND state IN ('open')", (mode,))) + \
        sum(p["stake"] or 0 for p in db.q("SELECT stake FROM positions WHERE mode=? AND state='PENDING'", (mode,)))


def _realized_total(mode: str) -> float:
    return sum(_calc(p["id"])["realized"] for p in db.q("SELECT id FROM positions WHERE mode=?", (mode,)))


def _latest_analysis(asset_id: str) -> dict | None:
    r = db.one("SELECT json FROM analysis_latest WHERE asset_id=?", (asset_id,))
    return json.loads(r["json"]) if r else None


def position_view(md, pid: int, with_analysis: bool = True) -> dict:
    pos = db.one("SELECT * FROM positions WHERE id=?", (pid,))
    ins = db.one("SELECT * FROM instruments WHERE id=?", (pos["instrument_id"],))
    c = _calc(pid)
    asset = md.asset(pos["asset_id"])
    plan = json.loads(pos["plan_json"]) if pos["plan_json"] else None
    out = {"id": pid, "mode": pos["mode"], "label": "PAPER (simulerad)" if pos["mode"] == "paper" else "VERKLIG (manuellt registrerad)",
           "state": pos["state"], "asset_id": pos["asset_id"], "asset": asset["name"] if asset else pos["asset_id"],
           "instrument": {k: ins[k] for k in ("id", "name", "ticker", "isin", "type", "direction", "leverage", "financing_level", "knockout_level", "price_symbol", "currency")},
           "broker": pos["broker"], "proposal_id": pos["proposal_id"], "strategy": pos["strategy"], "opened_at": pos["opened_at"],
           "closed_at": pos["closed_at"], "qty": c["open_qty"], "avg_cost": c["avg_cost"], "invested": c["open_cost"],
           "realized": c["realized"], "fees_total": c["fees"], "trades": c["trades"], "note": pos["note"], "stake": pos["stake"],
           "order_type": pos["order_type"], "limit_price": pos["limit_price"], "plan": plan, "plan_version": pos["plan_version"],
           "pending_version": pos["pending_version"], "underlying_entry": pos["underlying_entry"], "warnings": [], "hints": []}
    if pos["state"] == "PENDING":
        out["status_text"] = f"Limit-order väntar vid {pos['limit_price']:.2f} (underliggande)"
        return out
    # --- pris
    q = None
    try:
        q = md.quote(pos["asset_id"])
    except Exception as e:  # noqa: BLE001
        out["warnings"].append(f"Ingen underliggande kurs: {e}")
    p_u = q["price"] if q else None
    out["underlying"] = {"price": p_u, "entry": pos["underlying_entry"], "freshness": q["freshness"] if q else None, "change_pct": q.get("change_pct") if q else None, "raw_price": q.get("raw_price") if q else None, "ref_price": q.get("ref_price") if q else None,
                         "move_pct": ((p_u / pos["underlying_entry"] - 1) * 100) if (p_u and pos["underlying_entry"]) else None}
    value_per_unit, price_info = None, {"status": "SAKNAS"}
    if pos["state"] == "closed":
        out["unrealized"] = 0.0
        out["value"] = 0.0
    elif pos["mode"] == "paper":
        m = json.loads(pos["model_json"])
        if p_u is not None and q["freshness"]["state"] != "NO_DATA":
            daily, partial = _daily(md, pos["asset_id"])
            fv = fair_value(m, p_u, q.get("ts") or time.time(), daily, partial)
            value_per_unit = fv["fair"] * (1 - m["half_spread_pct"] / 100)
            price_info = {"status": "MODELL", "price": value_per_unit, "source": "modell (simulerad produkt)", "ts": q.get("ts")}
            out["model"] = {"ko": fv["ko"], "financing_level": fv.get("financing_level")}
            if fv["ko"]:
                out["warnings"].append("KNOCK-OUT: produkten har enligt modellen slagits ut – värde 0.")
    else:
        price_info = instrument_price(ins, md)
        value_per_unit = price_info["price"]
        if price_info["status"] == "SAKNAS":
            out["warnings"].append("Ingen tillförlitlig kurs för produkten – ingen avkastning visas. Ange kurs manuellt eller en Yahoo-symbol för produkten. "
                                   "Underliggande rörelse visas enbart som information, inte som din avkastning.")
        elif price_info["status"] == "GAMMAL":
            out["warnings"].append("Produktkursen är gammal – värden kan vara missvisande.")
        elif price_info["status"] == "MANUELL":
            out["warnings"].append("Produktkursen är manuellt angiven.")
    out["price"] = price_info
    if pos["state"] == "open" and value_per_unit is not None:
        out["value"] = c["open_qty"] * value_per_unit
        out["unrealized"] = out["value"] - c["open_cost"]
        out["unrealized_pct"] = out["unrealized"] / c["open_cost"] * 100 if c["open_cost"] else None
    elif pos["state"] == "open":
        out["value"] = out["unrealized"] = out["unrealized_pct"] = None
    out["total_pnl"] = (out["realized"] + (out.get("unrealized") or 0.0)) if (out.get("unrealized") is not None or pos["state"] == "closed") else None
    # --- plan/analys
    if with_analysis and pos["state"] == "open":
        _plan_status(md, out, plan, p_u, ins, pos)
    return out


def _plan_status(md, out, plan, p_u, ins, pos):
    an = _latest_analysis(pos["asset_id"])
    if plan and p_u:
        pl = plan["plan"]
        e, st, t1, t2 = pl["entries"][0]["price"], pl["stop"], pl["t1"], pl["t2"]
        out["levels"] = {"entry": e, "stop": st, "t1": t1, "t2": t2, "dist_stop_pct": (p_u / st - 1) * 100, "dist_t1_pct": (t1 / p_u - 1) * 100}
        if p_u <= st:
            out["hints"].append({"sev": "critical", "text": f"Underliggande ({p_u:.2f}) är vid/under stop-loss {st:.2f}. Planen säger: stäng positionen."})
        elif p_u >= t2:
            out["hints"].append({"sev": "high", "text": f"Target 2 ({t2:.2f}) nått – planerat vinstmål uppnått."})
        elif p_u >= t1:
            out["hints"].append({"sev": "high", "text": f"Target 1 ({t1:.2f}) nått – exit (helt eller delvis) kan vara lämplig; överväg att flytta stop."})
        elif p_u >= e + 0.75 * (t1 - e):
            out["hints"].append({"sev": "medium", "text": f"Närmar sig Target 1 ({t1:.2f})."})
        hz = plan["plan"].get("horizon_bars", 20) * 1.5 * 86400 * 7 / 5
        if time.time() - pos["opened_at"] > hz:
            out["hints"].append({"sev": "low", "text": "Tidshorisonten i planen är passerad – utvärdera om caset fortfarande gäller."})
    if ins["type"] == "mini" and ins["knockout_level"] and p_u and an and an.get("atr"):
        gap = abs(p_u - ins["knockout_level"])
        if gap < 1.5 * an["atr"]:
            out["hints"].append({"sev": "critical", "text": f"Knock-out-nivån {ins['knockout_level']:.2f} är bara {gap:.2f} från kursen (<1,5 ATR)."})
    if an and an.get("ok") and an.get("ctx"):
        wd = datetime.now(timezone.utc).weekday()
        ng = an["ctx"]["next_gap"]
        lev = ins["leverage"] if ins["type"] != "plain" else 1
        if wd == 4 and ng.get("weekend_p5_pct") is not None:
            loss = min(100.0, lev * abs(ng["weekend_p5_pct"]))
            out["hints"].append({"sev": "high" if loss >= 15 else "medium", "text":
                                 f"Fredag: helg framför. Historiskt gappar 5 % av måndagsöppningar mer än {ng['weekend_p5_pct']:.2f}% nedåt"
                                 f" (≈ −{loss:.0f}% i din produkt). Stop gäller inte över stängd marknad – överväg att minska/stänga före helgen."})
        if an["ctx"]["close_type"] == "svag":
            out["hints"].append({"sev": "medium", "text": "Svag stängning senaste dagen (nära dagens lägsta) – ökad risk för nedgap vid nästa öppning."})
    if an and an.get("ok"):
        valid = an["status"] in ("MÖJLIG ENTRY", "BEVAKA") or (an["uptrend"] and an["rsi"] < 75)
        out["analysis_holds"] = {"holds": bool(valid), "status": an["status"], "text":
                                 ("Ursprungsanalysen håller fortfarande (upptrend/aktivt läge)." if valid else
                                  "Förutsättningarna har försvagats: " + "; ".join(an["against"][:2]))}
        if not valid and not pos["strategy"]:                                         # strategipositioner följer strategins egen plan (stop/mål/tid), inte motorns trendanalys
            out["hints"].append({"sev": "high", "text": out["analysis_holds"]["text"]})
        if an["rsi"] > 70 and an.get("sma50") and an["close"] > an["sma50"] + 2.5 * an["atr"]:
            out["hints"].append({"sev": "medium", "text": f"Överköpt (RSI {an['rsi']:.0f}) och utsträckt över SMA50 – risk för återgång; exit-läge värt att överväga."})
    rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    out["hints"].sort(key=lambda h: rank[h["sev"]])


def accept_pending_plan(md, pid: int) -> dict:
    pos = db.one("SELECT * FROM positions WHERE id=?", (pid,))
    if not pos or not pos["pending_version"]:
        raise ValueError("ingen väntande planändring")
    from . import proposals
    v = db.one("SELECT * FROM plan_versions WHERE proposal_id=? AND version=?", (pos["proposal_id"], pos["pending_version"]))
    old = json.loads(pos["plan_json"]) if pos["plan_json"] else None
    new = json.loads(v["plan_json"])
    ch = proposals.diff(old, new) if old else ["ny plan"]
    db.x("UPDATE positions SET plan_json=?, plan_version=?, pending_version=NULL WHERE id=?", (v["plan_json"], v["version"], pid))
    db.event("plan_accepted", f"Du godkände planändring för position #{pid}: {'; '.join(ch)} (orsak: {v['reason']})", "info", pos["asset_id"], pos["proposal_id"], pid)
    return position_view(md, pid)


def dismiss_pending_plan(pid: int) -> None:
    db.x("UPDATE positions SET pending_version=NULL WHERE id=?", (pid,))


# ------------------------------------------------------------------ statistik
def stats(md, mode: str) -> dict:
    if mode not in ("paper", "real"):
        raise ValueError("mode")
    rows = db.q("SELECT id FROM positions WHERE mode=? AND state IN ('open','closed')", (mode,))
    views = [position_view(md, r["id"], with_analysis=False) for r in rows]
    open_v = [v for v in views if v["state"] == "open"]
    closed = [v for v in views if v["state"] == "closed"]
    realized_all = sum(v["realized"] for v in views)
    unreal_known = [v["unrealized"] for v in open_v if v.get("unrealized") is not None]
    unknown = [v["id"] for v in open_v if v.get("unrealized") is None]
    invested_open = sum(v["invested"] for v in open_v)
    deployed = sum(_calc(v["id"])["total_bought"] for v in views)
    # avslutade affärer (en per stängd position; delförsäljningar ingår i realized)
    pnls = [v["realized"] for v in closed]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    # drawdown över realiserad kurva i tidsordning
    ev = sorted(((v["closed_at"] or 0, v["realized"]) for v in closed))
    peak = eq = dd = 0.0
    base = paper_account()["capital"] if mode == "paper" else None
    for _, p in ev:
        eq += p
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    out = {"mode": mode, "label": "PAPER (simulerad)" if mode == "paper" else "VERKLIGA (manuellt registrerade)",
           "invested_open": invested_open, "total_deployed": deployed,
           "position_value": sum(v["value"] for v in open_v if v.get("value") is not None),
           "realized": realized_all, "unrealized": sum(unreal_known) if unreal_known else (0.0 if not open_v else None),
           "positions_without_price": unknown, "n_open": len(open_v), "n_closed": len(closed),
           "win_rate": len(wins) / len(closed) if closed else None,
           "avg_win": sum(wins) / len(wins) if wins else None, "avg_loss": sum(losses) / len(losses) if losses else None,
           "profit_factor": (sum(wins) / -sum(losses)) if wins and sum(losses) < 0 else None,
           "max_drawdown": dd, "max_drawdown_pct_of_capital": (dd / base * 100) if base else None,
           "return_pct_on_deployed": ((realized_all + sum(unreal_known)) / deployed * 100) if deployed else None,
           "note": "Avkastning exkluderar positioner utan produktkurs." if unknown else None}
    if mode == "paper":
        out["capital"] = base
        out["cash"] = base + realized_all - invested_open
    for key in ("asset_id", "strategy"):
        g = {}
        for v in closed:
            g.setdefault(v[key] or "okänd", []).append(v["realized"])
        out["by_" + ("asset" if key == "asset_id" else "strategy")] = {k: {"n": len(x), "pnl": sum(x), "win_rate": sum(1 for i in x if i > 0) / len(x)} for k, x in g.items()}
    out["plan_vs_outcome"] = [_plan_vs(v) for v in closed if v.get("plan")]
    return out


def _plan_vs(v: dict) -> dict:
    pl = v["plan"]["plan"]
    e, st = pl["entries"][0]["price"], pl["stop"]
    sells = [t for t in v["trades"] if t["side"] == "sell" and t.get("underlying_price")]
    buys = [t for t in v["trades"] if t["side"] == "buy"]
    risk = e - st
    ue = v.get("underlying_entry")
    ux = sells[-1]["underlying_price"] if sells else None
    return {"position_id": v["id"], "asset": v["asset"], "planned_rr": pl.get("rr_net"), "planned_entry": e, "planned_stop": st, "planned_t1": pl["t1"],
            "actual_underlying_entry": ue, "actual_underlying_exit": ux,
            "underlying_result_R": ((ux - ue) / risk) if (ux and ue and risk > 0) else None,
            "realized_pnl": v["realized"], "instrument_return_pct": (v["realized"] / sum(t["qty"] * t["price"] + t["fees"] for t in buys) * 100) if buys else None}
