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

## Slutsats
Inget av det som testats ger en dokumenterad fördel över slump/kontroll efter kostnader. Det som finns är marknadsexponering (beta),
och trendföljning som krisförsäkring med pris. Handla inte hävstångsprodukter på dessa regler. Ej finansiell rådgivning.
