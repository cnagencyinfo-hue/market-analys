"""Risk: hävstångsmedveten planering, positionsstorlek från maxförlust, förlustgränser, korrelationsspärr.

Allt räknas i PRODUKTENS termer (vad du kan förlora), inte bara i underliggande pris.
Förenkling som redovisas: förlust vid stop = hävstång × stop-avstånd (en rörelse); gap kan ge större förlust.
"""
from __future__ import annotations

import zlib
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import math

import numpy as np

from . import db, events_cal
from .config import load_config

SE = ZoneInfo("Europe/Stockholm")


def _n(x: float) -> str:
    """Svenskt tusentalsformat (mellanslag)."""
    return f"{x:,.0f}".replace(",", " ")

LEVS = [1, 2, 3, 5, 7, 10, 15, 20]
DEFAULTS = {
    "capital": 100000.0, "max_loss_per_trade": 1000.0, "max_loss_pct_of_stake": 25.0, "max_open_risk": 3000.0,
    "max_leveraged_exposure": 50000.0, "max_positions": 3, "daily_loss_limit": 2000.0, "weekly_loss_limit": 4000.0,
    "cooldown_losses": 2, "cooldown_hours": 24, "max_leverage": 5, "corr_threshold": 0.7, "max_correlated_open": 1,
    "event_blackout_before_h": 12, "event_blackout_after_h": 2, "max_daily_atr_swing_pct": 15.0,
}


def profile() -> dict:
    return {**DEFAULTS, **db.setting("risk_profile", {})}


def save_profile(p: dict) -> dict:
    cur = profile()
    for k, v in p.items():
        if k not in DEFAULTS:
            raise ValueError(f"okänd inställning {k}")
        if not math.isfinite(float(v)) or float(v) < 0 or float(v) > 1e9:
            raise ValueError(f"{k} måste vara ett ändligt tal ≥ 0")
        cur[k] = type(DEFAULTS[k])(v)
    db.set_setting("risk_profile", cur)
    return cur


# --------------------------------------------------------- hävstångstabell
def _returns(asset_id: str, n: int = 750) -> np.ndarray | None:
    rows = db.q("SELECT c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts DESC LIMIT ?", (asset_id, n + 1))
    if len(rows) < 120:
        return None
    c = np.array([r["c"] for r in rows][::-1])
    return c[1:] / c[:-1] - 1


def product_table(asset_id: str, plan: dict, atr: float, horizon_days: int, prof: dict | None = None, rets: np.ndarray | None = None, gap_p5_pct: float | None = None) -> dict:
    """Utfall i produkten för olika hävstång (daglig ombalansering). Bootstrap visar volatilitetsnötning över horisonten."""
    prof, cfg = prof or profile(), load_config()["paper"]
    e, st, t1, t2 = plan["entries"][0]["price"], plan["stop"], plan["t1"], plan["t2"]
    stop_d, t1_g, t2_g, atr_p = (e - st) / e, (t1 - e) / e, (t2 - e) / e, atr / e
    rt_cost = (cfg["lev_spread_pct"] + 2 * cfg["slippage_pct"]) / 100          # in+ut
    rets = rets if rets is not None else _returns(asset_id)
    H = int(min(max(horizon_days, 3), 40))
    paths = None
    if rets is not None:
        rng = np.random.default_rng(zlib.crc32(asset_id.encode()) ^ 7)
        r = rets - rets.mean()
        idx = rng.integers(0, len(r), size=(1500, H))
        paths = r[idx]
    rows = []
    cap = 1 if horizon_days <= 7 else None
    for L in LEVS:
        loss_stop = min(1.0, L * stop_d + L * 0 + rt_cost)
        row = {"lev": L, "loss_at_stop_pct": loss_stop * 100, "gain_t1_pct": (L * t1_g - rt_cost) * 100, "gain_t2_pct": (L * t2_g - rt_cost) * 100,
               "wipeout_move_pct": 100 / L, "daily_swing_pct": L * atr_p * 100, "stop_beyond_wipeout": L * stop_d >= 1.0,
               "weekend_gap_loss_pct": (min(1.0, L * abs(gap_p5_pct) / 100) * 100) if gap_p5_pct is not None else None}
        if paths is not None:
            cost_d = ((L - 1) * cfg["financing_rate_pct"] + cfg["product_fee_pct"]) / 100 / 365 * 1.4
            idxp = np.cumprod(np.maximum(0.0, 1 + L * paths) * (1 - cost_d), axis=1)
            fin = idxp[:, -1]
            row.update(med_return_pct=(np.median(fin) - 1) * 100, p10_return_pct=(np.quantile(fin, 0.10) - 1) * 100,
                       p_loss50=float((idxp.min(axis=1) <= 0.5).mean()), underlying_med_pct=(np.median(np.prod(1 + paths, axis=1)) - 1) * 100)
        reasons = []
        if L > prof["max_leverage"]:
            reasons.append(f"över din maxgräns x{prof['max_leverage']}")
        if row["loss_at_stop_pct"] > prof["max_loss_pct_of_stake"]:
            reasons.append(f"förlust vid stop {row['loss_at_stop_pct']:.0f}% > {prof['max_loss_pct_of_stake']:.0f}% av insatsen")
        if row["daily_swing_pct"] > prof["max_daily_atr_swing_pct"]:
            reasons.append(f"normal dagsrörelse ±{row['daily_swing_pct']:.0f}% i produkten")
        if row["stop_beyond_wipeout"]:
            reasons.append("stop ligger bortom totalförlust")
        if horizon_days > 25 and L > 3:
            reasons.append("horisont >5 veckor: daglig ombalansering urholkar – max x3")
        elif horizon_days > 7 and L > 5:
            reasons.append("horisont >1 vecka: max x5 för dagliga produkter")
        if row["weekend_gap_loss_pct"] is not None and row["weekend_gap_loss_pct"] > prof["max_loss_pct_of_stake"] * 1.5:
            reasons.append(f"ett typiskt dåligt helggap (p5) ger −{row['weekend_gap_loss_pct']:.0f}% – stop skyddar inte över helgen")
        row["ok"], row["reasons"] = (not reasons) or L == 1, reasons
        rows.append(row)
    ok = [r["lev"] for r in rows if r["ok"] and r["lev"] > 1]
    rec = max(ok) if ok else 1
    note = None
    if rec == 1:
        note = "Ingen hävstång uppfyller dina regler för den här planen – överväg vanlig ETF/underliggande eller avstå."
    return {"asset_id": asset_id, "rows": rows, "recommended": rec, "note": note, "round_trip_cost_pct": rt_cost * 100,
            "assumptions": "Förlust vid stop = hävstång × stop-avstånd + kostnad (en rörelse; gap kan ge mer). Bootstrap av historiska dagsavkastningar över horisonten."}


def size_from_max_loss(max_loss: float, loss_at_stop_pct: float, capital_free: float, prof: dict | None = None, lev: float = 1) -> dict:
    prof = prof or profile()
    if loss_at_stop_pct <= 0:
        raise ValueError("förlust vid stop måste vara > 0")
    stake = max_loss / (loss_at_stop_pct / 100)
    capped, why = stake, []
    if stake > capital_free:
        capped, why = capital_free, [f"begränsad av ledigt kapital {_n(capital_free)}"]
    exp_room = prof["max_leveraged_exposure"]
    if capped * lev > exp_room:
        capped, why = exp_room / lev, why + [f"begränsad av max hävstångsexponering {_n(exp_room)}"]
    return {"stake": capped, "uncapped_stake": stake, "max_loss_at_stop": capped * loss_at_stop_pct / 100, "notes": why}


# ---------------------------------------------------------- gränser/sperrar
def realized_events(mode: str) -> list[dict]:
    """Realiserat resultat per försäljning (genomsnittsmetoden), i tidsordning."""
    out = []
    for p in db.q("SELECT id,asset_id FROM positions WHERE mode=?", (mode,)):
        qty = cost = 0.0
        for t in db.q("SELECT * FROM trades WHERE position_id=? ORDER BY ts, CASE side WHEN 'buy' THEN 0 ELSE 1 END, id", (p["id"],)):
            if t["side"] == "buy":
                qty += t["qty"]
                cost += t["qty"] * t["price"] + t["fees"]
            else:
                avg = cost / qty if qty else 0
                out.append({"ts": t["ts"], "pnl": t["qty"] * t["price"] - t["fees"] - avg * t["qty"], "position_id": p["id"]})
                cost -= avg * t["qty"]
                qty -= t["qty"]
    return sorted(out, key=lambda e: e["ts"])


def limits_status(mode: str, now: float | None = None) -> dict:
    prof, now = profile(), now or datetime.now().timestamp()
    d = datetime.fromtimestamp(now, SE)
    day0 = d.replace(hour=0, minute=0, second=0, microsecond=0)
    week0 = day0 - timedelta(days=d.weekday())
    ev = realized_events(mode)
    day_pnl = sum(e["pnl"] for e in ev if e["ts"] >= day0.timestamp())
    week_pnl = sum(e["pnl"] for e in ev if e["ts"] >= week0.timestamp())
    # följd av förlorande avslutade positioner
    closed = db.q("SELECT id,closed_at FROM positions WHERE mode=? AND state='closed' ORDER BY closed_at DESC LIMIT 10", (mode,))
    pnl_by = {}
    for e in ev:
        pnl_by[e["position_id"]] = pnl_by.get(e["position_id"], 0) + e["pnl"]
    streak, last_loss_ts = 0, None
    for c in closed:
        if pnl_by.get(c["id"], 0) < 0:
            streak += 1
            last_loss_ts = last_loss_ts or c["closed_at"]
        else:
            break
    halts = []
    # Spärren ska inte kunna hävas genom att radera förlustaffären: när gränsen väl nåtts sparas den för dagen/veckan
    dkey, wkey = f"halt_day:{mode}:{day0:%Y-%m-%d}", f"halt_week:{mode}:{week0:%Y-%m-%d}"
    live = abs(now - datetime.now().timestamp()) < 600                       # bara i verklig tid sparas spärren (ett historiskt `now` får inte skriva i databasen)

    def _remember(key, pnl, limit):
        try:
            old = db.setting(key)
            if limit and -pnl >= limit and live and (not old or pnl < old["pnl"]):      # sparas/skärps när gränsen nåtts; skrivfel får aldrig stoppa läsningen (spärren räknas då på levande siffror)
                db.set_setting(key, {"pnl": pnl, "ts": now})
                return {"pnl": pnl}
            return old
        except Exception:  # noqa: BLE001
            return None
    dh, wh = _remember(dkey, day_pnl, prof["daily_loss_limit"]), _remember(wkey, week_pnl, prof["weekly_loss_limit"])
    if prof["daily_loss_limit"] and (-day_pnl >= prof["daily_loss_limit"] or -(dh or {"pnl": 0})["pnl"] >= prof["daily_loss_limit"]):
        halts.append(f"Daglig förlustgräns nådd ({_n(-min(day_pnl, (dh or {'pnl': day_pnl})['pnl']))} ≥ {_n(prof['daily_loss_limit'])}). Inga nya affärer idag. (Spärren ligger kvar även om en affär tas bort; den släpps bara om du höjer gränsen.)")
    if prof["weekly_loss_limit"] and (-week_pnl >= prof["weekly_loss_limit"] or -(wh or {"pnl": 0})["pnl"] >= prof["weekly_loss_limit"]):
        halts.append(f"Veckovis förlustgräns nådd ({_n(-min(week_pnl, (wh or {'pnl': week_pnl})['pnl']))} ≥ {_n(prof['weekly_loss_limit'])}). Inga nya affärer denna vecka. (Spärren ligger kvar även om en affär tas bort; den släpps bara om du höjer gränsen.)")
    cooldown_until = None
    if streak >= prof["cooldown_losses"] and last_loss_ts:
        cooldown_until = last_loss_ts + prof["cooldown_hours"] * 3600
        if now < cooldown_until:
            halts.append(f"Paus efter {streak} förluster i rad – tillbaka {datetime.fromtimestamp(cooldown_until, SE):%Y-%m-%d %H:%M}. Ingen återvinning av förluster.")
    # öppen risk / exponering
    from . import positions
    open_risk = exposure = 0.0
    n_open = 0
    for p in db.q("SELECT * FROM positions WHERE mode=? AND state='open'", (mode,)):
        c = positions._calc(p["id"])
        ins = db.one("SELECT leverage,type FROM instruments WHERE id=?", (p["instrument_id"],))
        lev = ins["leverage"] if ins and ins["type"] != "plain" else 1
        exposure += c["open_cost"] * lev
        n_open += 1
        if p["plan_json"]:
            import json
            pl = json.loads(p["plan_json"])["plan"]
            e_eff = p["underlying_entry"] or pl["entries"][0]["price"]                # faktisk ingång (köpet kan ha gjorts över/under planens nivå)
            sd = max(0.0, (e_eff - pl["stop"]) / e_eff)
            open_risk += c["open_cost"] * min(1.0, lev * sd)
        else:
            open_risk += c["open_cost"]  # okänd plan => anta total förlust (konservativt)
    return {"mode": mode, "day_pnl": day_pnl, "week_pnl": week_pnl, "loss_streak": streak, "cooldown_until": cooldown_until,
            "open_risk": open_risk, "exposure": exposure, "n_open": n_open, "halted": bool(halts), "halts": halts, "profile": prof}


def correlation(a: str, b: str, n: int = 120) -> float | None:
    def closes(x):
        return {r["ts"] // 86400: r["c"] for r in db.q("SELECT ts,c FROM bars WHERE asset_id=? AND tf='1d' ORDER BY ts DESC LIMIT ?", (x, n + 30))}
    ca, cb = closes(a), closes(b)
    days = sorted(set(ca) & set(cb))
    if len(days) < 60:
        return None
    ra = np.diff([ca[d] for d in days]) / np.array([ca[d] for d in days])[:-1]
    rb = np.diff([cb[d] for d in days]) / np.array([cb[d] for d in days])[:-1]
    return float(np.corrcoef(ra, rb)[0, 1])


def gate(mode: str, asset_id: str, stake: float | None = None, lev: float = 1, loss_at_stop_pct: float | None = None, now: float | None = None) -> dict:
    """Får en NY affär göras nu? blocks = hårda regler, warnings = mjuka. Gäller nya affärer, aldrig stängning."""
    prof, st = profile(), limits_status(mode, now)
    blocks, warns = list(st["halts"]), []
    ev = events_cal.blackout(prof, now)
    if ev:
        when = f"om {ev['hours_to']:.0f} h" if ev["hours_to"] > 0 else f"för {-ev['hours_to']:.0f} h sedan"
        blocks.append(f"Stora nyheter {when}: {ev['name']}{'' if ev['verified'] else ' (uppskattad tid)'}. Inga nya affärer precis före eller efter – priserna kan hoppa kraftigt.")
    if st["n_open"] >= prof["max_positions"]:
        blocks.append(f"Max antal samtidiga positioner ({prof['max_positions']}) nått.")
    if db.one("SELECT 1 x FROM positions WHERE mode=? AND asset_id=? AND state IN ('open','PENDING')", (mode, asset_id)):
        blocks.append("Du har redan en öppen position i samma tillgång – dubbla inte upp samma risk.")
    if lev > prof["max_leverage"]:
        blocks.append(f"Hävstång x{lev:g} överstiger din gräns x{prof['max_leverage']}.")
    if loss_at_stop_pct is not None:
        if loss_at_stop_pct > prof["max_loss_pct_of_stake"]:
            blocks.append(f"Förlust vid stop {loss_at_stop_pct:.0f}% av insatsen överstiger {prof['max_loss_pct_of_stake']:.0f}%.")
        if stake:
            risk = stake * loss_at_stop_pct / 100
            if risk > prof["max_loss_per_trade"] + 1e-9:
                blocks.append(f"Maxförlust vid stop {_n(risk)} > din gräns per affär {_n(prof['max_loss_per_trade'])}.")
            if st["open_risk"] + risk > prof["max_open_risk"] + 1e-9:
                blocks.append(f"Total öppen risk skulle bli {_n(st['open_risk'] + risk)} > gräns {_n(prof['max_open_risk'])}.")
    if stake and st["exposure"] + stake * lev > prof["max_leveraged_exposure"] + 1e-9:
        blocks.append(f"Hävstångsexponering skulle bli {_n(st['exposure'] + stake * lev)} > gräns {_n(prof['max_leveraged_exposure'])}.")
    for p in db.q("SELECT DISTINCT asset_id FROM positions WHERE mode=? AND state IN ('open','PENDING') AND asset_id<>?", (mode, asset_id)):
        c = correlation(asset_id, p["asset_id"])
        if c is not None and c >= prof["corr_threshold"]:
            n_corr = sum(1 for q in db.q("SELECT DISTINCT asset_id FROM positions WHERE mode=? AND state IN ('open','PENDING')", (mode,))
                         if q["asset_id"] != asset_id and (correlation(asset_id, q["asset_id"]) or 0) >= prof["corr_threshold"])
            if n_corr >= prof["max_correlated_open"]:
                blocks.append(f"Korrelerad med öppen position i {p['asset_id']} (korrelation {c:.2f}) – samma satsning två gånger.")
                break
            warns.append(f"Korrelerad med {p['asset_id']} ({c:.2f}).")
    return {"allowed": not blocks, "blocks": blocks, "warnings": warns, "status": st}


def pick_buys(cands: list[dict], mode: str = "real", now: float | None = None) -> list[dict]:
    """Köpkandidater i prioritetsordning => vilka får du faktiskt köpa nu? Samma regler som gate(), men dessutom ackumulerat:
    det som redan släppts igenom räknas som öppet (max antal positioner, total risk, exponering, korrelerade). Varje kandidat:
    asset_id, stake, lev, loss_pct (förlust vid stop i % av insatsen), risk_kr. Returnerar kandidaterna med allowed/blocks."""
    prof, st = profile(), limits_status(mode, now)
    out, acc, used_risk, used_exp = [], [], 0.0, 0.0
    for c in cands:
        g = gate(mode, c["asset_id"], c["stake"], c["lev"], c["loss_pct"], now)
        blocks = list(g["blocks"])
        if not blocks:
            if st["n_open"] + len(acc) >= prof["max_positions"]:
                blocks.append(f"Max {prof['max_positions']} samtidiga positioner: de bättre lägena ovan fyller platserna.")
            if st["open_risk"] + used_risk + c["risk_kr"] > prof["max_open_risk"] + 1e-9:
                blocks.append(f"Total risk skulle bli {_n(st['open_risk'] + used_risk + c['risk_kr'])} kr (gräns {_n(prof['max_open_risk'])}) om du köper de ovan också.")
            if st["exposure"] + used_exp + c["stake"] * c["lev"] > prof["max_leveraged_exposure"] + 1e-9:
                blocks.append("Hävstångsexponeringen skulle bli för hög om du köper de ovan också.")
            hit = [a["asset_id"] for a in acc if (correlation(c["asset_id"], a["asset_id"]) or 0) >= prof["corr_threshold"]]
            if len(hit) >= prof["max_correlated_open"]:
                blocks.append(f"Rör sig som {hit[0]} ovan (samma satsning två gånger).")
        ok = not blocks
        if ok:
            acc.append(c)
            used_risk += c["risk_kr"]
            used_exp += c["stake"] * c["lev"]
        out.append({**c, "allowed": ok, "blocks": blocks})
    return out


# ------------------------------------------------ volatilitetsstyrd storlek/hävstång
LEV_CAP = {"index": 3, "aktier": 3, "råvaror": 2}      # Lärlabbet: tillväxten är negativ från ca x4; råvaror har bara en svag indikation


def vol_state(asset_id: str) -> dict | None:
    """Prognos för kommande dagsvolatilitet (GARCH-lik, utan framtidsläckage) mot långsiktig nivå. >1 = oroligare än normalt."""
    from . import calib
    r = _returns(asset_id, 1000)
    if r is None or len(r) < 250:
        return None
    t = np.array([len(r) - 1])
    f = calib.vol_forecasts(r, t)
    lr = float(np.sqrt(np.mean(r[-500:] ** 2)))
    g = float(f["garch"][0])
    return {"forecast_daily_pct": g * 100, "longrun_daily_pct": lr * 100, "ratio": g / lr if lr > 0 else 1.0}


def set_capital(capital: float) -> dict:
    """Sätt kapitalet och skala pengagränserna proportionellt mot förvalen (1 % per affär, 3 % total risk, 2 %/4 % dag/vecka, 50 % exponering)."""
    capital = float(capital)
    if not math.isfinite(capital) or capital < 1000 or capital > 1e9:
        raise ValueError("kapitalet måste vara ett tal mellan 1 000 och 1 000 000 000 kr")
    f = capital / DEFAULTS["capital"]
    cur = profile()
    cur["capital"] = capital
    for k in ("max_loss_per_trade", "max_open_risk", "max_leveraged_exposure", "daily_loss_limit", "weekly_loss_limit"):
        cur[k] = round(DEFAULTS[k] * f, -1)
    db.set_setting("risk_profile", cur)
    return cur


def sizing_inputs() -> tuple[float, float]:
    """Kapital och risk-% för storleksförslag. Kapitalet är det du anger under Dina regler (en enda källa); risken per affär
    är config-värdet (förval 1 %) men aldrig mer än din gräns per affär i kronor."""
    prof = profile()
    cap = float(prof["capital"])
    pct = float(load_config()["risk"].get("risk_pct", 1.0))
    if cap > 0 and prof.get("max_loss_per_trade"):
        pct = min(pct, prof["max_loss_per_trade"] / cap * 100)
    return cap, pct


def stake_for(risk_kr: float, loss_at_stop_pct: float, lev: float, prof: dict | None = None, default: float = 5000.0, fees: tuple | None = None) -> float:
    """Insats så att förlusten vid stop = risk_kr, avrundad NEDÅT till 10 kr (uppåt-avrundning gav förlust några ören över gränsen och blockerade
    ~45 % av giltiga signaler) och aldrig över exponeringsgränsen (insats × hävstång ≤ max_leveraged_exposure)."""
    prof = prof or profile()
    stake = risk_kr / (loss_at_stop_pct / 100) if loss_at_stop_pct and loss_at_stop_pct > 0 else default
    if loss_at_stop_pct and loss_at_stop_pct > 0:                      # courtage köp + sälj ingår i förlusten vid stop: insatsen minskas så att förlust + courtage ≈ risk_kr
        if fees is None:
            pc = load_config()["paper"]
            fees = (float(pc.get("fee_pct", 0.069)), float(pc.get("min_fee", 1.0)))
        fp, mf = fees
        s1 = risk_kr / ((loss_at_stop_pct + 2 * fp) / 100)
        stake = s1 if s1 * fp / 100 >= mf else max(0.0, (risk_kr - 2 * mf) / (loss_at_stop_pct / 100))
    cap = float(prof.get("max_leveraged_exposure") or 0)
    if cap > 0 and lev > 0:
        stake = min(stake, cap / lev)
    return float(max(0.0, math.floor(stake / 10) * 10))


def sizing(asset_id: str, cls: str, lp: dict, stake_default: float, capital: float, risk_pct: float) -> dict:
    """Föreslagen hävstång (tak från forskningen, ett steg ned vid hög volatilitet) och insats så att förlust vid stop ≈ risk_pct av kapitalet."""
    ok = sorted(r["lev"] for r in lp["rows"] if r["ok"])
    cap = LEV_CAP.get(cls, 2)
    vs = vol_state(asset_id)
    why = []
    allowed = [l for l in ok if l <= cap] or [1]
    lev = max(allowed)
    if lev > cap or lp["recommended"] > cap:
        why.append(f"tak x{cap} för {cls}: i Lärlabbet vänder tillväxten ned från ca x4")
    if vs and vs["ratio"] > 1.25 and lev > 1:
        lower = [l for l in allowed if l < lev]
        lev = max(lower) if lower else 1
        why.append(f"prognosticerad volatilitet {vs['ratio']:.2f}× normal nivå → ett steg lägre hävstång")
    elif vs and vs["ratio"] < 0.75:
        why.append(f"lugnt läge (volatilitet {vs['ratio']:.2f}× normal) – ingen höjning ändå, riktningen är inte säkrad")
    if lev > 1:                                                                              # planerna hålls över natten: certifikatet är stängt då, stop skyddar inte mot gap
        try:
            from . import bull
            gp = bull.gaps(asset_id)
            if gp is not None:
                safe = bull.max_safe_leverage(gp["all"], float(profile()["max_loss_pct_of_stake"]), bull.DEFAULT_BUFFER.get(cls, 0.04))
                if safe < lev:
                    lower = [l for l in allowed if l <= safe]
                    lev = max(lower) if lower else 1
                    why.append(f"nattgap: 1 av 100 nätter rörde sig tillgången så mycket att högre hävstång än x{safe:g} hade kostat mer än "
                               f"{profile()['max_loss_pct_of_stake']:.0f} % av insatsen medan certifikatet var stängt → x{lev:g}")
        except Exception:  # noqa: BLE001 – gapkontrollen får aldrig stoppa storleksförslaget
            pass
    row = next(r for r in lp["rows"] if r["lev"] == lev)
    max_loss = capital * risk_pct / 100
    stake = stake_for(max_loss, row["loss_at_stop_pct"], lev, default=stake_default)
    wanted = max_loss / (row["loss_at_stop_pct"] / 100) if row["loss_at_stop_pct"] > 0 else stake
    cap_exp = float(profile().get("max_leveraged_exposure") or 0)
    if stake < wanted - 10 and cap_exp and stake * lev >= cap_exp - 10 * lev - 1e-6:          # bara när exponeringstaket verkligen är det som begränsar (courtage drar ner insatsen lite i alla fall)
        why.append(f"insatsen sänkt från {wanted:,.0f} till {stake:,.0f} kr för att hålla hävstångsexponeringen under din gräns".replace(",", " "))
    risk_kr = stake * row["loss_at_stop_pct"] / 100 if row["loss_at_stop_pct"] > 0 else max_loss
    return {"lev": lev, "stake": stake, "risk_kr": min(max_loss, risk_kr), "risk_pct": risk_pct, "capital": capital, "vol": vs, "why": why}
