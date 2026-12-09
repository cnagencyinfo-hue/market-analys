# Forskningsresultat (kontrollerade tester på riktig data, 2026-12-01)

Alla tester är gjorda med förhandsfastställda regler (inga parametrar trimmade mot resultatet), tidsuppdelning mellan val och test,
jämförelse mot slump eller en kontroll, och korrigering för att flera idéer testas. Historik är ingen garanti för framtiden.
Datakälla: Yahoo Finance (gratis, dagsdata). Index är prisindex (utan utdelning); terminer är Yahoos sammanlänkade frontkontrakt
(ojusterade – rullningshopp finns; dataglapp >25 % nollas).

## 1. Systemets egna regler (walk-forward, `analyst/research.py`)
| Urval | Affärer (out-of-sample) | Snitt-R | Slumpad entry | p |
|---|---|---|---|---|
| 11 tillgångar, ~10 år | 294 | +0,06 | +0,15 | 0,84 |
| Guld, silver, Nasdaq 100, S&P 500, 1972–2026 | 120 | +0,11 | +0,14 | 0,58 |
Utlåtande: **EJ BEVISAD**. Med hävstång är medianaffären negativ (x10: −15 till −19 %, x15: −24 till −29 %).

## 2. Strategilabbet (8 idéer, `analyst/lab.py`, Bonferroni)
Ingen idé har bevisad fördel mot slump efter korrigering (bästa p ≈ 0,47). Alla långa strategier förlorade under 2022.
Golden cross såg ut som +1,07R på 20 affärer men var +0,11R på 34 affärer över längre tid (tur).

## 3. Trendföljning över 19 marknader med riskbaserad storlek (`analyst/portfolio.py`)
Regler: signal = tecknet på avkastningen över 3/6/12 mån (blandning), 10 % målvolatilitet per marknad, månadsvis ombalansering, ett dygns
eftersläpning, kostnad 0,1 % tur/retur. Kontroll = alltid lång med SAMMA riskskalning (isolerar timingen). 1971–2026.

| Variant | Sharpe | Kommentar |
|---|---|---|
| A: lång/kort | 0,46 | sämre än kontrollen (p för "A bättre" = 0,94) |
| B: lång/kontant | 0,62 | sämre än kontrollen (p = 0,78) |
| C: kontroll (alltid lång, riskskalad) | 0,70 | |
| D: lika vikt köp-och-behåll | 0,73 | |
Samma bild för bara aktieindex (A 0,47 / C 0,77), för dina fyra fokustillgångar (A 0,38 / C 0,68) och för råvaror (A 0,02 / C 0,67, men
råvaruserierna är ojusterade terminskedjor). Alla lookbacks (3, 6, 12 mån) redovisas; ingen slår kontrollen signifikant.

**Det trendtimingen ändå gör (kriser, varje variant skalad till 10 % vol):**
2008: A +24 %, B +2 % mot −29 % för alltid-lång. 2020 covid: A +17 %, B −6 % mot −21 %. 2022: A +10 %, B +4 % mot −6 %.
Trendföljning skyddar alltså i kriser men kostar avkastning övriga år – nettoeffekten på Sharpe är inte positiv i detta universum.

**Giltighetskontroller:** kraftkontroll (motorn hittar fördelen i konstruerad data med riktiga trender, p<0,05), brustest (hittar ingen i ren slump),
kausalitetstester (signaler/vikter ser aldrig framåt), exakt eftersläpningstest.

## 4. Rangordning av 151 storbolag (`analyst/ranker.py`, USA 111 + Sverige 40, 2016–2026)
15 egenskaper (momentum 3/6/12 mån, återgång, volatilitet, avstånd till årshögsta, trend, RSI, volym m.fl.) mot marknadsjusterad avkastning
5/10/20 dagar framåt. Egenskaper valda på första halvan (krav |t| ≥ 3), testade på andra halvan (2022-06 → 2026-12).
**Ingen** egenskap klarade kravet; bästa IC ≈ 0,02 (t ≈ 1–2), tecknen växlar mellan halvorna. Utlåtande: INGEN BEVISAD FÖRDEL.
Därför är hetlistan i dashboarden en prioritering av uppmärksamhet (läge, rörelse, volym, nivåer) och inte en förutsägelse.
Begränsning: universum = dagens storbolag (urvalsbias).

## 5. Spelbok med 235 miljoner scenarier (`analyst/playbook.py`)
Varje måndag som ingångsdag, per marknad: stop 0,75–2 ATR × mål 0,5–3 ATR × hålltid 3/5/10/20 dagar × hävstång x1–x15 (dagligen ombalanserad produkt,
gap-medvetna utgångar, spread, slippage, finansiering, avgift). 217 marknader: 15 råvaror (2001–), 51 index (1971–), 151 storbolag (1971–) = **235 014 528 scenarier**.
Inställningen väljs på första 60 % av tiden (högsta t-värde, minst 150 affärer/48 månader) och redovisas på sista 40 %.

Resultat (utanför urvalet, per affär, efter kostnader): index x5 +0,41 %, x10 +1,21 %; aktier x5 +0,63 %, x10 +1,32 %; råvaror x5 +0,75 %, x10 +2,64 %. Vinstandel 38–48 %.
**Tolkning – ingen bevisad träffsäkerhet:** utan hävstång (x1) blir snittet +0,11 %, i nivå med marknadens vanliga uppgång på 3–5 dagar (ca 0,15 %).
Hävstångsresultaten är i huvudsak drift × hävstång minus kostnad. Aktier har överlevnadsbias (dagens storbolag), affärer överlappar mellan marknader (n är inte oberoende),
och i upptrendsregimen försvinner det mesta av överskottet (index x10 +0,60 %). Färre än hälften av affärerna vinner – "små frekventa vinster" uppnås inte; snittet bärs av ett fåtal stora.
Dashboarden visar därför närmaste historiska inställning vid varje plan, med den här varningen.

## 6. Strategibibliotek – 15 strategier mot slumpkontroll (`analyst/strategies.py`)
15 långa strategier (brytning över 20/55-dagars- och swinghögsta, högre botten, dipp i uppåttrend, RSI2, Bollinger-studs, volatilitetskläm, 52-veckorshögsta, MA-kors, inside-dag, EMA-studs, falsk nedbrytning, gap-ner) × 27 utgångar (stop 1/1,5/2 ATR, mål 1/2/3 ATR, tid 5/10/20 dagar) på 217 marknader med all historik, ca 29 miljoner affärsutfall.
**Kontroll:** samma utgång men slumpmässiga ingångar (var 5:e dag). Urval på första 60 % av varje tillgångs historia (överskottets t-värde), test på sista 40 %.

Genomsnittligt överskott mot slumpkontrollen i testet, per strategi (över alla marknader):

| Strategi | Överskott | Positiv på | t |
|---|---|---|---|
| Studs från nedre bandet | +0.040 % | 55 % | 1.0 |
| Gap-ner i uppåttrend | +0.015 % | 47 % | 0.4 |
| Översåld studs (RSI2) | -0.021 % | 47 % | -0.9 |
| Dipp i uppåttrend | -0.023 % | 47 % | -0.9 |
| Kurs över 50-dagarssnittet | -0.053 % | 43 % | -1.5 |
| Brytning över senaste svänghögsta | -0.072 % | 39 % | -3.0 |
| Falsk nedbrytning (stop-hunt) | -0.098 % | 43 % | -2.7 |
| Studs på 20-dagars-EMA | -0.115 % | 29 % | -3.8 |
| Utbrott efter tyst period | -0.116 % | 40 % | -3.1 |
| Brytning över 20-dagarshögsta | -0.118 % | 33 % | -6.4 |
| Inside-dag-utbrott | -0.143 % | 32 % | -5.1 |
| Brytning i uppåttrend | -0.162 % | 29 % | -8.0 |
| Högre botten + brytning | -0.164 % | 22 % | -7.3 |
| Brytning över 55-dagarshögsta | -0.197 % | 28 % | -7.7 |
| Nytt 52-veckorshögsta | -0.213 % | 25 % | -6.0 |

**Urvalstestet:** den valda "bästa strategin" per marknad gav +0.007 % mer än slumpkontrollen i testet (obalanserat urval: -0.095 %). Alltså ≈ 0: att välja bäst på historiken skapar ingen mätbar fördel.
**Brytningsstrategier (köp över högsta nivån) var sämre än slumpmässiga köp** (t ≈ −6 till −8 över 217 marknader). Ingen strategi bevisas bättre än slump.
75 av 217 marknader får en "validerad" strategi (plus i både urval och test) – det är i nivå med vad slump ger vid urval ur 378 alternativ, så märkningen betyder "strukturerat underlag", inte bevisad fördel.
Dashboarden ger KÖPLÄGE NU bara när marknadens egen strategi ger signal, och visar alltid detta resultat vid planen.

## Slutsats
Inget av det som testats ger en dokumenterad fördel över slump/kontroll efter kostnader. Det som finns är marknadsexponering (beta),
och trendföljning som krisförsäkring med pris. Handla inte hävstångsprodukter på dessa regler. Ej finansiell rådgivning.
