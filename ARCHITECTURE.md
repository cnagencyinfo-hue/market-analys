# Trading Command Center – arkitektur

Allt körs lokalt. Servern binder **endast 127.0.0.1**, kräver token + cookie (SameSite=Strict), kontrollerar Host/Origin,
saknar CORS och har ingen orderläggning (varken kod eller API).

| Lager | Modul | Ansvar |
|---|---|---|
| Marknadsdatatjänst | `marketdata.py` (+ `data.py` för CLI) | Yahoo → Stooq → lokal CSV, backoff vid 429, cache i SQLite, ärlig färskhetsetikett (LIVE/FÖRDRÖJD/FÖRSENAD/STÄNGD/CACHAD/NO_DATA/FIL) |
| Analysmotor | `indicators.py`, `engine.py` | SMA/RSI/MACD/ATR, pivots, stöd/motstånd; analys enbart på **stängda** dagsbarer |
| Strategimotor | `analysis.py` | Poängsättning, status, handelsplan (entry/stop/mål/R-R), backtest, nedgradering vid negativ historik |
| Prognosmotor | `forecast.py` | Block-bootstrap-kon (10/50/90), schematiska scenarier, modellsannolikheter. Deterministisk, ingen LLM |
| Ritningsmotor | `drawings.py` | Nivåer, entry-zon, stop, mål, trendlinjer – varje objekt bär `asset_id` |
| Handelsförslag | `proposals.py` | Livscykel, versioner med orsak, inga tysta ändringar av följda planer |
| Positioner | `positions.py` | Paper (modell med spread/slippage/courtage/finansiering), verkliga manuella affärer, produktmodeller, statistik |
| Bevakning | `monitor.py`, jobb i `server.py` | Limit-fyllning, stop/mål/KO-varningar, snabba rörelser, dedupe |
| Gap & föregående dagar | `context.py` | Stängningsläge (CLV), gap natt/helg, empirisk gaprisk mot stop, betingat snittgap. Kausalt (ingen framåtblick). Prognosens första steg är veckodagsbetingat; backtesten fyller gappade stopp på öppningskursen |
| Risk | `risk.py` | Hävstångstabell i produktens termer (förlust vid stop, totalförlust, dagsrörelse, volatilitetsnötning via bootstrap), storlek från maxförlust, förlustgränser, paus efter förluster, korrelationsspärr, `gate()` |
| Händelsekalender | `events_cal.py` | FOMC hämtas från federalreserve.gov (verifierad); jobbdata/KPI uppskattade (markerade); ingen ny entry nära stora händelser |
| Bevis | `research.py` | Walk-forward (expanderande, parametrar väljs på äldre data), slumpjämförelse (permutationstest), produktnivå, förhandsbestämt kriterium, beredskapschecklista |
| Notiser | `notify.py` | ntfy/Telegram, dedupe, tysta timmar, max 12/h, datafel-vakt. Aldrig belopp |
| Journal | `journal.py` | Varför, känsla, följde du planen – och utfall per mönster |
| AI-chat | `chat.py` | LLM (valfritt) eller regelbaserat; nivåreferenser `[[id]]` valideras mot verkliga ritningar |
| Databas | `db.py` | SQLite (WAL). Allt överlever omstart |
| Visualisering | `web/` | Lightweight Charts v4 (Apache-2.0, lokalt kopierad) + canvas-lager för zoner/kon |

## Dataflöde
marknadsdata → `engine.analyze_asset` (stängda dagsbarer) → strategi → ritningar + prognos → `analysis_latest`/`analyses`
→ `proposals.sync` (ny version vid materiell ändring) → UI (`/api/asset/{id}/analysis`) → chart.

## Separation av tillgångar
- Eget `asset_id` i alla tabeller; ritobjekt, prognos och förslag bär `asset_id`.
- Fronten rensar alla ritningar vid byte, kastar svar för fel tillgång och verifierar `asset_id` före ritning (testat i e2e: 0 felplacerade).

## Handelsprinciper
- Paper och verkliga positioner ligger i samma tabell men skiljs av `mode` och redovisas aldrig ihop.
- Hävstångsprodukter: daglig ombalansering kedjas dag för dag; mini-future mot finansieringsnivå + knock-out (intradaglåg). Verkliga produkter prissätts via egen kurs (Yahoo-symbol eller manuell). Saknas kurs visas ingen avkastning.
- Planändringar: icke-följda förslag får ny version; följda positioner får ett FÖRSLAG som kräver ditt godkännande.

## Tabeller
assets, bars, feed_meta, settings, calendar, journal, research_runs, notify_log, analysis_latest, analyses, proposals, plan_versions, instruments, instrument_quotes, paper_account, positions, trades, events, chat.
