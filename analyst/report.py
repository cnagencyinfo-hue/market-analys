"""Svensk textrapport för ett handelsförslag."""
from __future__ import annotations

ICON = {"MÖJLIG ENTRY": "", "BEVAKA": "", "AVVAKTA": "", "KÖP INTE": ""}
ADVICE = {
    "MÖJLIG ENTRY": "Signalerna stämmer med reglerna. Det är inget råd och ingen prognos; följ din egen plan med stop-loss på plats.",
    "BEVAKA": "Tillgången närmar sig en intressant nivå – invänta bekräftad köpsignal innan entry.",
    "AVVAKTA": "Inget attraktivt läge just nu (risk/reward eller signaler räcker inte).",
    "KÖP INTE": "Risken är för hög just nu.",
}


def f(x: float) -> str:
    return f"{x:,.2f}".replace(",", " ")


def render(name: str, a: dict, source: str, risk_cfg: dict | None = None) -> str:
    p = a["plan"]
    L = [f"{ICON[a['status']]} {name} — {a['status']}   (styrka {a['score']:.0f}/100, heuristisk – ej statistisk sannolikhet)"]
    L.append(f"  Aktuell kurs: {f(a['close'])}  (senaste bar {a['last_bar']:%Y-%m-%d}{', pågående handelsdag – ej slutkurs' if a.get('partial_bar') else ''}, källa: {source})")
    L.append(f"  Bedömning: {ADVICE[a['status']]}")
    trend = "upptrend" if a["uptrend"] else "nedtrend" if a["downtrend"] else "neutral/blandad trend"
    L.append(f"  Trend: {trend} | RSI {a['rsi']:.0f} | SMA50 {f(a['sma50'])} | SMA200 {f(a['sma200'])} | ATR {f(a['atr'])}")
    if a["reasons"]:
        L.append("  Varför intressant:")
        L += [f"    + {n}: {t}" for n, _, t in a["reasons"]]
    L.append("  Motargument/osäkerheter:")
    L += [f"    - {t}" for t in a["against"]]
    sup = ", ".join(f(x) + f" ({n}x)" for x, n in a["supports"]) or "inga identifierade"
    res = ", ".join(f(x) + f" ({n}x)" for x, n in a["resistances"]) or "inga identifierade"
    L.append(f"  Stöd: {sup}")
    L.append(f"  Motstånd: {res}")
    if a["status"] in ("MÖJLIG ENTRY", "BEVAKA"):
        e = p["entries"]
        L.append("  Handelsplan:")
        parts = [f"{f(x['price'])} ({x['share']:.0%})" for x in e]
        L.append("    Entry: " + (" och ".join(parts) if len(e) > 1 else parts[0] + " – limit vid återtest, invänta bekräftelse")
                 + ("  [första nivån = köp vid bekräftad signal, andra = återtest]" if len(e) > 1 else ""))
        L.append(f"    Stop-loss: {f(p['stop'])}  (analysen håller inte under denna nivå)")
        L.append(f"    Mål 1: {f(p['t1'])} [{p['t1_src']}]   Mål 2: {f(p['t2'])}")
        L.append(f"    Risk/reward: {p['rr1']:.1f} brutto, {p['rr_net']:.1f} netto efter ~{p['cost_pct']}% avgift/spread (mål 2: {p['rr2']:.1f})")
        L.append(f"    Tidshorisont: {p['horizon']}")
        if "units" in p:
            L.append(f"    Positionsstorlek vid vald risk: {p['units']:.2f} enheter ≈ {f(p['position_value'])} (maxförlust ≈ {f(p['max_loss'])}). Justera efter eget kapital.")
    bt = a.get("backtest")
    if bt is not None and a["status"] in ("MÖJLIG ENTRY", "BEVAKA"):
        if bt["n"] == 0:
            L.append("  Historik: inga tidigare signaler med dessa regler på denna tillgång – ingen empirisk träffbild.")
        else:
            warn = "  för få observationer" if bt["n"] < 20 else ""
            L.append(
                f"  Historik (samma regler, denna tillgång, in-sample, n={bt['n']}{warn}): mål 1 nåddes {bt['hit_t1']:.0%}, "
                f"stoppades {bt['stopped']:.0%}, tidsutgång {bt['timeout']:.0%}; snitt {bt['avg_R']:+.2f}R inom {bt['horizon']} dagar."
            )
    L.append("  Ej finansiell rådgivning. Inget är garanterat; förluster kan uppstå.")
    return "\n".join(L)
