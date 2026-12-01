# Plan: Marknadsanalytiker på localhost

Mål: ett personligt system som körs på din egen dator, bara nåbart av dig (`127.0.0.1`), som bevakar guld, silver, Nasdaq, stora bolag och index, föreslår köp med entry/stop/mål och följer upp dem.

---

## 0. Nuläge (klart)

| Del | Status |
|---|---|
| Datahämtning (Yahoo → Stooq → CSV), färskhetskontroll | ✅ fungerar, testad mot live-data |
| Indikatorer, stöd/motstånd, poängsättning, handelsplan | ✅ |
| Historisk validering (backtest, in-sample) | ✅ (enkel) |
| Uppföljning av förslag (`proposals.json`), utvärdering | ✅ (enkel) |
| CLI (`scan`, `analyze`, `follow`, `review`, `watch`) | ✅ |
| Tester (18 st, syntetisk data) | ✅ |
| Körs lokalt hos dig, UI, notiser, schemaläggning | ❌ |

---

## 1. MÅSTE göras innan systemet fungerar för dig

Dessa är blockerare. Inget av dem är kodarbete förutom punkt 3.

| # | Uppgift | Vem | Klart när |
|---|---|---|---|
| 1 | **Flytta koden till din dator.** Koden ligger i molnsessionen, inte på din dator. Pusha till ett privat Git-repo (eller ladda ner mappen) och klona lokalt. | Du | `python3 -m analyst scan` fungerar på din maskin |
| 2 | **Installera Python 3.11+** och beroenden (`pandas`, `numpy`; senare `fastapi`, `uvicorn`). Använd en virtuell miljö. | Du | `python3 -m pytest` ger 18 passed |
| 3 | **Verifiera datakällan från ditt nät.** Yahoo gav 429 och senare 200 i sessionen, alltså opålitligt. Kör `scan` flera gånger över en dag. Välj en betald/stabil källa om felen är frekventa (se avsnitt 3). | Du + jag | ≥95 % av hämtningarna lyckas under en vecka |
| 4 | **Bestäm din riskprofil:** kapital, risk per affär (nu 1 %), max samtidiga positioner, max total exponering, vilken mäklare/instrument du faktiskt handlar (spot, CFD, ETF, termin). Detta styr avgifter, spread och vad "guld" betyder. | Du | Värden ifyllda i `config.json` |
| 5 | **Bestäm instrumentet per tillgång.** Verktyget analyserar terminer (`GC=F`, `SI=F`) som kan skilja sig från det du köper. Välj ETF/spot-motsvarighet och lägg in den. | Du | Varje bevakad rad har det du faktiskt kan handla |
| 6 | **Välj notiskanal** (mejl, Telegram-bot, ntfy, skrivbordsnotis). | Du | En testnotis kommer fram |
| 7 | **Kör pappershandel i minst 4–8 veckor** innan riktiga pengar. Förslag sparas och utvärderas av `review`. | Du | ≥20 avslutade förslag att bedöma |

Utan 1–2 kör inget. Utan 4–5 är siffrorna inte tillämpliga på det du handlar. Utan 7 vet du inte om reglerna fungerar.

---

## 2. Arkitektur (localhost-only)

```
 Schemaläggare (APScheduler / cron)
        │
 Datalager ──► SQLite (priser, förslag, händelser, notislogg)
        │
 Analysmotor (befintlig)  ──►  Förslagsmotor ──► Uppföljning
        │                                │
        └────────── FastAPI (127.0.0.1:8765) ──► Webb-UI (watchlist, förslag, graf, historik)
                                         └──► Notiser (push/mejl)
```

Säkerhet för en lokal tjänst:
- Bind **endast** `127.0.0.1`, aldrig `0.0.0.0`. Ingen port-forwarding, ingen tunnel.
- Lägg en slumpad API-token i `.env` (fil utanför Git, `chmod 600`) och kräv den i anrop. Skyddar mot att andra webbsidor i din webbläsare anropar tjänsten.
- Stäng av CORS (eller tillåt bara `http://127.0.0.1:8765`). Kontrollera `Host`-headern (skydd mot DNS-rebinding).
- Inga mäklarnycklar. **Systemet lägger aldrig order**, bara förslag. Du handlar manuellt.
- API-nycklar (datakälla, Telegram) bara i `.env`, aldrig i `config.json` eller loggar.
- Säkerhetskopiera SQLite-filen (dagligen, kopia utanför mappen).

---

## 3. Faser

### Fas 1 – Stabil kärna (1–2 veckor)  ← gör först
- [ ] Ersätt `proposals.json` med **SQLite** (tabeller: `bars`, `proposals`, `events`, `notifications`). Ger historik och spårbarhet.
- [ ] Lagra rådata **med källa och hämtningstid**, så varje siffra går att härleda.
- [ ] Datakvalitet: kontroll av hopp (>15 % på en dag), saknade dagar, volym = 0, terminskontrakt-rullning. Misstänkt data ⇒ ingen analys.
- [ ] Andra datakälla som reserv (t.ex. Stooq-nyckel, Alpha Vantage/Twelve Data/Polygon med gratis nivå). Jämför mot varandra; avvikelse >0,5 % ⇒ varning.
- [ ] Marknadskalender/tidszoner: analysera endast stängda barer (ta bort pågående dag), hantera helger och börshelger.
- [ ] Konfig med `.env` + validering (pydantic). Fel konfig ⇒ tydligt felmeddelande, inte krasch.
- [ ] Loggning till fil med rotation.

### Fas 2 – Bättre analys (2–3 veckor)
- [ ] **Walk-forward-validering** i stället för in-sample: träna/justera trösklar på äldre period, testa på nyare. Redovisa med konfidensintervall.
- [ ] Rapportera vid backtest: antal affärer, vinstandel, snitt-R, max drawdown, resultat efter avgift/spread/slippage. Kräv minst n≥30 innan förslag får `MÖJLIG ENTRY` på en tillgång (annars max `BEVAKA`).
- [ ] Marknadsregim: volatilitet (VIX/ATR-percentil), trendstyrka (ADX), bredd. Dämpa köpsignaler i högrisk-regim.
- [ ] Flera tidsramar (vecka + dag): dagsignal får inte gå mot veckotrenden.
- [ ] Korrelationskontroll: inte tre förslag som är samma bet (t.ex. Nasdaq + Nvidia + Microsoft). Portföljnivå-risk.
- [ ] Gaprisk: stop kan inte garantera utgång; modellera slippage vid gap.
- [ ] Justera för splits/utdelningar; använd justerade priser för indikatorer.
- [ ] Ny signaltyper vid behov (volymprofil, relativ styrka mot index) – bara om de förbättrar walk-forward-resultatet.

### Fas 3 – Fundamenta, makro och nyheter (2–3 veckor)
Nu markerat som **ej verifierat**. För att täcka punkt 2 i din specifikation behövs:
- [ ] Makrodata: räntor, inflation, dollarindex, realräntor (guld/silver reagerar på dessa) via FRED (gratis API-nyckel).
- [ ] Ekonomisk kalender (Fed, CPI, jobbdata): **inga nya entries nära stora händelser**; flagga i rapporten.
- [ ] Fundamenta för bolag: P/E, tillväxt, marginaler, skuldsättning, vinstdatum (källa: Financial Modeling Prep / liknande). Skilj tydligt "teknisk" och "fundamental" undervärdering i rapporten.
- [ ] Rapportdatum: ingen entry dagarna före resultat om inte avsiktligt.
- [ ] Nyheter: hämta rubriker per tillgång; LLM-sammanfattning som **kontext och motargument**, aldrig som ensam trigger. Alla påståenden ska ha källänk; osäkert ⇒ "ej verifierat".

### Fas 4 – Webb-UI på localhost (1–2 veckor)
- [ ] FastAPI-backend, `uvicorn --host 127.0.0.1 --port 8765`.
- [ ] Sidor: Översikt (dagens 0–3 förslag + status), Bevakningslista, Förslagsdetalj (prisgraf med stöd/motstånd, entry/stop/mål inritade), Pågående positioner, Historik/utvärdering, Inställningar.
- [ ] Prisgrafer med lightweight-charts (ingen extern tjänst, assets lokalt).
- [ ] Du bekräftar manuellt i UI: "jag tog affären" (pris, antal) så att uppföljningen använder din verkliga entry i stället för teoretisk.
- [ ] Export av förslag till CSV/PDF.

### Fas 5 – Proaktivitet och notiser (1 vecka)
- [ ] Schemaläggare: datahämtning efter börsstängning (USA, Europa, terminer), `follow` och `scan` därefter. Kontroll vid uppstart ifall datorn varit avstängd (ta igen missade körningar).
- [ ] Notistyper: nytt `MÖJLIG ENTRY`, entry nådd, mål närmar sig, stop träffad, analys ogiltig, datafel (>24 h utan ny data).
- [ ] Spamskydd: max N notiser per dag, dedupe, "tysta timmar".
- [ ] Autostart: `launchd` (macOS), `systemd --user` (Linux) eller Aktivitetsschemaläggaren (Windows).

### Fas 6 – Utvärdering och lärande (löpande)
- [ ] Månadsrapport: vinstandel, snitt-R, drawdown, jämfört med att bara köpa-och-hålla indexet.
- [ ] Attribuering: vilka signalkomponenter (RSI, MACD, volym …) hade värde? Ta bort de som inte har.
- [ ] Versionera regler (`rules_version`), så att gamla förslag kan utvärderas mot de regler som gällde då.
- [ ] Ändra parametrar endast efter ≥30 nya avslutade affärer och med walk-forward-test; aldrig efter enstaka förluster.

---

## 4. Riskregler som systemet ska upprätthålla (hårda gränser)

1. Max risk per affär (standard 1 % av kapital), max totalt öppen risk (t.ex. 4 %).
2. Max antal samtidiga positioner (t.ex. 3) och max exponering mot korrelerade tillgångar.
3. **Daglig/veckovis förlustgräns:** vid −X % pausas nya förslag. Ingen "återvinn förlust"-logik, aldrig ökad risk efter förlust.
4. R/R netto ≥ 2 för `MÖJLIG ENTRY`; annars högst `BEVAKA`.
5. Ingen analys på data äldre än 5 dagar, avvikande eller från en enda opålitlig källa.
6. Ingen handel nära större makrohändelser/rapporter utan uttrycklig flagga.
7. Förslag utan stop-loss och motargument genereras aldrig.

---

## 5. Definition of done (när är det "klart")

- [ ] Tjänsten startar med ett kommando och en dubbelklickning, lyssnar bara på `127.0.0.1`, kräver token.
- [ ] Dagliga körningar går utan manuell insats i 14 dagar, och missade körningar tas igen.
- [ ] Datafel och för gammal data ger tydlig varning, aldrig tyst gissning.
- [ ] Varje förslag har: verifierad kurs + tid + källa, entry/stop/mål, netto-R/R, tidshorisont, styrka, motargument, historisk träffbild med n.
- [ ] Notis kommer vid entry, målnärhet och stop.
- [ ] ≥20 pappersaffärer utvärderade med `review`, och resultatet bättre än slump och än index efter avgifter **innan riktiga pengar**.
- [ ] Backup av databasen fungerar och har provåterställts.

---

## 6. Tidslinje (uppskattning, deltid)

| Vecka | Innehåll |
|---|---|
| 0 | Dina blockerare 1–6 (en kväll) |
| 1–2 | Fas 1 |
| 3–5 | Fas 2 |
| 4–7 | Fas 3 (parallellt) |
| 6–8 | Fas 4 + 5 |
| 8–16 | Pappershandel + Fas 6 |
| 16+ | Beslut om riktiga pengar, litet belopp först |

---

## 7. Beslut som behövs från dig

1. Vilken mäklare/instrumenttyp handlar du (påverkar avgifter och vilka tickers)?
2. Kapital och risk per affär?
3. Operativsystem (för autostart)?
4. Notiskanal?
5. Betald datakälla ok (ca 0–30 USD/mån), eller bara gratis?
6. Svenska aktier och OMX med, eller bara USA/råvaror?
7. Ska LLM användas för nyhetssammanfattning (kräver API-nyckel och kostnad)?

---

*Ej finansiell rådgivning. Inget system kan garantera avkastning; pappershandla först och riskera aldrig mer än du har råd att förlora.*
