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

## 6. Strategibibliotek – 22 strategier mot slumpkontroll (`analyst/strategies.py`)
> **Delvis överspelad (§18):** tabellerna nedan är medelvärden över alla marknader och månadsviktade; poolat överskott per affär och walk-forward står i §18. Månadsskifte på index är det enda som överlever (≈ +0,14 % per affär efter 2013, p ≈ 0,07).
22 långa strategier (brytningar, högre botten, dippar, RSI2, Bollinger-studs, IBS, kapitulation, volatilitetskläm, kalender- och säsongseffekter m.fl.) × 45 utgångar (stop 1/1,5/2 ATR, mål 1/2/3 ATR, tid 1/3/5/10/20 dagar) på 217 marknader med all historik (ca 86 miljoner affärsutfall).
**Kontroll:** samma utgång med slumpmässiga ingångar (var 5:e dag). En strategi måste slå kontrollen – annars är det bara marknadens uppgång.

**Steg 1 – överskott mot slump i testet (sista 40 % av varje tillgångs historik), snitt över alla marknader:**

| Strategi | Överskott | Positiv på | t |
|---|---|---|---|
| Månadsskifte | +0.091 % | 72 % | +6.3 |
| Vinterhalvåret (nov–apr) | +0.032 % | 64 % | +3.0 |
| Djup dipp på fem dagar | +0.101 % | 54 % | +1.8 |
| Studs från nedre bandet | +0.040 % | 57 % | +1.2 |
| Kapitulation (stor panikdag) | +0.030 % | 52 % | +0.8 |
| Gap-ner i uppåttrend | +0.008 % | 46 % | +0.2 |
| Dipp i uppåttrend | -0.005 % | 52 % | -0.2 |
| Översåld studs (RSI2) | -0.007 % | 48 % | -0.4 |
| Stängde nära dagens lägsta (IBS) | -0.010 % | 47 % | -0.7 |
| Kurs över 50-dagarssnittet | -0.039 % | 46 % | -1.5 |
| Utbrott efter tyst period | -0.074 % | 39 % | -2.3 |
| Brytning över senaste svänghögsta | -0.053 % | 43 % | -2.7 |
| Falsk nedbrytning (stop-hunt) | -0.080 % | 46 % | -2.8 |
| Efter nedåtmåndag | -0.054 % | 36 % | -3.1 |
| Studs på 20-dagars-EMA | -0.096 % | 28 % | -4.2 |
| Inside-dag-utbrott | -0.112 % | 33 % | -4.6 |
| Nytt 52-veckorshögsta | -0.160 % | 25 % | -5.3 |
| Brytning över 20-dagarshögsta | -0.089 % | 32 % | -5.8 |
| Fredagsköp | -0.039 % | 33 % | -6.3 |
| Högre botten + brytning | -0.120 % | 23 % | -6.6 |
| Brytning över 55-dagarshögsta | -0.144 % | 30 % | -6.7 |
| Brytning i uppåttrend | -0.120 % | 30 % | -7.0 |

Brytningar (köp över högsta nivån) var **sämre** än slumpmässiga köp. Att välja "bästa strategin" per tillgång gav +0,05 % mer än slump i testet (≈ 0) – per-tillgångs-urval är brus och används inte för signaler.

**Steg 2 – klassnivå, månadsvis tidsserie** (medelvärde över tillgångar per månad, så att samma kalenderdag på alla marknader inte räknas som många oberoende observationer), och stabilitet i historikens första/andra halva:

| Klass | Strategi | Överskott/affär | t | 1:a / 2:a halvan | Period |
|---|---|---|---|---|---|
| aktier | Studs från nedre bandet | +0,62 % | 5.8 | +0,40 % / +0,84 % | 1971–2026 |
| index | Studs från nedre bandet | +0,45 % | 4.8 | +0,44 % / +0,47 % | 1971–2026 |
| index | Månadsskifte | +0,20 % | 3.8 | +0,16 % / +0,24 % | 1971–2026 |

Råvaror: ingen strategi med evidens (månadsskifte var negativt) – inga strategisignaler där.
**Förbehåll:** de två strategierna valdes efter att resultatet setts bland 22 (datasnokning); Bonferroni-gränsen är t ≈ 3,4. Bollinger-studs på index klarar den i båda halvorna, månadsskifte är gränsfall. Aktier har överlevnadsbias (dagens storbolag). Behandla det som en indikation som ska bekräftas framåt med övningsaffärer.

**Realistisk förväntan** (senaste 60 % av historiken, efter kostnader; stop 2 ATR, mål 3 ATR):

| Klass/strategi/hävstång | Affärer | Snitt | Median | Vinst | ≥ +40 % | ≤ −25 % |
|---|---|---|---|---|---|---|
| aktier Studs från nedre bandet x1 | 8211 | +0,47 % | +0,27 % | 52 % | 0.0 % | 0.0 % |
| aktier Studs från nedre bandet x5 | 8211 | +1,87 % | -1,09 % | 49 % | 6.8 % | 10.8 % |
| aktier Studs från nedre bandet x10 | 8211 | +3,79 % | -6,26 % | 45 % | 23.6 % | 36.4 % |
| index Studs från nedre bandet x1 | 2707 | +0,31 % | +0,24 % | 52 % | 0.0 % | 0.0 % |
| index Studs från nedre bandet x5 | 2707 | +1,24 % | -0,16 % | 50 % | 1.3 % | 2.1 % |
| index Studs från nedre bandet x10 | 2707 | +2,67 % | -2,44 % | 48 % | 12.9 % | 21.4 % |
| index Månadsskifte x1 | 10541 | +0,21 % | +0,27 % | 56 % | 0.0 % | 0.0 % |
| index Månadsskifte x5 | 10541 | +1,02 % | +1,10 % | 55 % | 0.6 % | 1.3 % |
| index Månadsskifte x10 | 10541 | +2,39 % | +2,06 % | 55 % | 5.1 % | 9.9 % |

Strategin ger få affärer (index ca 3 per marknad och år för Bollinger-studs). Små positiva snitt med hävstång, men medianen är ofta ≈ 0 eller negativ och +40 % i en affär är sällsynt: "5 000 kr → +2 000–3 000 kr" är ett undantag, inte en regel.

## Slutsats
Inget av det som testats ger en dokumenterad fördel över slump/kontroll efter kostnader. Det som finns är marknadsexponering (beta),
och trendföljning som krisförsäkring med pris. Handla inte hävstångsprodukter på dessa regler. Ej finansiell rådgivning.

## 7. Strategiförbättring (2026-12-09): utgångar och tidsuppdelad kontroll

Bredare sökning: 22 strategier × med/utan trendfilter × stop (1/1,5/2/3 ATR) × mål (1,5–6 ATR) × håll (5/10/20 d), index och aktier. Urval på de första 60 % av varje tillgångs historia, kontroll på de sista 40 %. Allt jämfört med slumpade entries med samma utgång.

- Det mesta av det "positiva" är marknadens drift: snittet över alla kombinationer är ca +0,1–0,2 %/affär, men **överskottet mot slump är ≈ 0** (index −0,02 %, aktier −0,07 % på testdelen).
- Överskottet **består inte** för index (korrelation tränings-/testdel −0,17). För aktier krymper de 30 bästa från +0,60 % till +0,08 % ut ur urvalet – dvs. ~85 % av vad urvalet "hittar" är brus.
- Det som håller i båda perioderna: **aktier/bb_studs med stop 3 ATR, mål 6 ATR, håll 20 d** (överskott +0,25 % tränings-, +0,30 % testdel, t≈5 på testdelen). Det ersätter (2/3/10), vars överskott på testdelen bara var +0,05 %. Observera survivorship bias i aktieuniversumet.
- Index/bb_studs visar överskott bara på testdelen (+0,24…+0,5 %) men inte på träningsdelen – lämnas oförändrad och märks osäker. Månadsskifte (index) ligger kvar (t≈1,9 på testdelen: svag).
- Priset: längre håll och bredare stop ⇒ fler tidsutgångar, större svängningar. x5 på aktier: snitt +4,2 %, median −1,5 %, ≥+40 % i 16 %, ≤−25 % i 24 % av affärerna. Använd lägre hävstång (x2–x3) på aktier.

## 8. Lärlabb: hävstång × hålltid (2026-12-09)

`analyst/leverlab.py` (statisk tabell `leverlab.json.gz`, sidan 🔬 Lärlabb): samma insats på varje affär, hävstång x1–x20 mot fasta hålltider 1–20 dagar, med och utan stop (2 ATR), per marknad/strategi samt slumpat köp som jämförelse. Mått: tillväxt (ln(1+r), golv −99 %), snitt kr, vinstandel, sprängda, sämsta 5 %.

Huvudresultat (gamla data, efter kostnader): positivt *snitt* räcker inte – med upprepade lika stora insatser blir tillväxten negativ redan från ca x3–x4 på aktier och x5 på index, och kraftigt negativ från x10. Bäst tillväxt hamnar vid x1–x3 med 10–20 dagars håll (aktier/bb_studs x1 20 d: +1,16 %/affär; index/bb_studs med stop x3 20 d: +0,56 %). Slumpat köp med hävstång ≥ x2 är negativt nästan överallt (dagligt ombalanserade produkter förlorar på volatilitet). Framåttestet loggar nu x1,2,3,4,5,10,15,20 för varje signal.

## 9. Sannolikhetsmaskinen: kalibrering (2026-12-10)

`analyst/calib.py` (statisk tabell `calib.json.gz`, visas på sidan Bevis). 217 tillgångar, 226 000 prognoser, strikt framåt: residualpoolen tränad på de första 40 % av varje historia, utvärdering på resten. Tre volatilitetsmodeller (konstant / EWMA 0,94 / GARCH-lik med återgång) matar en bootstrap med 300 banor per punkt; händelser: uppåt efter 10/20 dagar, mål-före-stop (2/3 ATR 10 d, 3/6 ATR 20 d). Jämfört med grundfrekvensen via Brier skill.

- **Volatilitet går att förutsäga:** korrelation prognos↔utfall 0,75 (GARCH-lik) mot 0,46 för konstant vol.
- **Riktning går inte:** skill ≈ −0,3 %; efter omkalibrering är lutningen ≈ 0 (modellens "66 %" skulle i verkligheten vara ≈ grundfrekvensen 55 %).
- **Mål före stop:** råmodellen överskattar träffsannolikheten (förutspår 20 %, utfall 13,5 %) och har negativ skill; efter omkalibrering (Platt, fit på halva tillgångarna, test på andra halvan) ≈ +0,2–0,3 % skill – i praktiken inget övertag, men rangordningen är rätt (högsta kvintilen 15 % mot lägsta 12 %).
- **Slutsats:** en simuleringsmaskin ger inte riktningsövertag här. Värdet ligger i volatilitetsprognosen: riskstorlek, stop-avstånd, hävstångsval.

## 10. Kvantitativ analys av de två TikTok-referenserna (2026-12-10)

Inget i videorna är verifierat (90 % positiva månader, +40 066 USD/år median, 81,3 % win rate, +593,7 % m.m. är påståenden). Principerna används, siffrorna inte.

**Fanns redan (verifierat i koden/testerna):** strategibibliotek med slumpkontroll, tidsuppdelad IS/OOS-utvärdering, kostnader, gap-medveten utgång, klassnivåtest per månad, framåttest (stateless uppspelning), sannolikhetskalibrering (§9), hävstång×håll (§8).
**Tillkom nu:**
1. `analyst/regime.py` – marknadsregim per dag utan framtidsläcka (trend ned/sidled/upp × vol lugn/orolig). Regimvis utvärdering visar att bb_studs förlorar mot slump i nedtrend (aktier −1,1 %/−2,5 %, index −0,1 %/−0,9 %, få affärer) och att index/bb_studs saknar fördel i orolig marknad ⇒ de lägena **blockeras** (ingen ny köpsignal läggs till). Månadsskifte har positivt överskott i alla regimer.
2. Strategihälsa (`strategies.health`): senaste 12/24 månaders överskott mot slump; "SVAG" ⇒ varning, "AV" (12 m negativt, t < −2 och 24 m negativt) ⇒ strategin stängs av. Alla tre strategier är OK just nu (aktier/bb_studs +0,96 %/månad, t 1,5).
3. `analyst/montecarlo.py` – 10 000 simulerade år ur strategins verkliga utfall (sista 40 %), slumpad ordning och månadsblock; andel förlustår, risk att tappa hälften/90 %, drawdown. Månadsblock ger tydligt sämre risk än slumpad ordning (aktier x5, 20 %/affär: halverat 15 % mot 1,7 %).
**Saknas / kräver test:** intradagsdata (Nasdaq 5-min/prop-firm-regler), regimväljare mellan flera strategier (kräver fler strategier med stabilt regimberoende – idag har bara bb_studs/månadsskifte visat överskott), ändringspunktsdetektering (CUSUM) för tidigare larm, parameterkänslighet (robusthetstest), Risk of Ruin per kontoregler.

## 11. CUSUM och intradag-pilot (2026-12-10)

**CUSUM (tidig upptäckt av tappad edge)** – `strategies.cusum`: ensidig CUSUM (k=0,5, h=4) på strategins månadsvisa överskott mot slump; referens från första halvan av historiken, larm bara i andra halvan. Resultat: få larm (aktier/bb_studs 0, index/bb_studs 4, månadsskifte 3 på 20–28 år) och **de förutsade inte sämre månader** (index/bb_studs: 6 månader efter larm +1,17 % mot +0,43 % annars). Månadsöverskottet är för brusigt (sd 2–4 %) – därför visas CUSUM bara som information; avstängningen styrs fortsatt av 12/24-månadersregeln.

**Intradag-pilot** – `analyst/intraday.py`, NQ=F 5-minuters, 48 handelsdagar (gratiskällans gräns ≈ 60 dagar), en affär/dag, NY-session, kostnad 1,5 punkter, mål 1R/2R, jämfört med slumpad entry (60 dragningar/dag). **ORB 30 min:** ≈ 0 R mot slump (t 0,0–0,1 båda riktningarna). **VWAP-trend (pullback):** −0,21 R mot slump (t −1,8), negativt i båda halvorna. Utan 3+ års data går det inte att säga mer; perioden är dessutom en nedgång på ≈ 13 % i indexet. Slutsats: ingen intradag-edge visad. För att få evidens måste 5-minutersdata samlas över tid (eller köpas).

**Timstaplar, 588 dagar (2024-07 → 2026-12), NQ=F och ES=F:** ORB (första timmen som intervall) ≈ 0 R mot slump (t −0,1…+0,2 båda riktningarna samlat), VWAP-trend (67–72 affärer) ≈ 0 R samlat men tydligt sämre än riktningsmatchad slump (t −4…−5). Konsistent över båda instrumenten och båda halvorna. Ingen intradag-edge. Observera: futures-timstaplar börjar på hel timme (09:00), så "första timmen" inkluderar 30 min före öppning.

## 12. Storlek och hävstång på KÖP NU-korten
Förslaget bygger bara på det som visat värde i testerna: (1) hävstångstak per klass (index/aktier x3, råvaror x2) eftersom tillväxten i Lärlabbet vänder ned från ca x4, (2) ett steg lägre hävstång när den GARCH-liknande volatilitetsprognosen är >1,25× normal nivå (prognoskorrelation 0,75 mot 0,46 för konstant volatilitet), (3) insatsen räknas så att förlust vid stop ≈ risk_pct (standard 1 %) av kapitalet. Ingen riktningsprognos ingår – kalibreringen visade ingen sådan förmåga. Förslaget är ett underlag, inte rådgivning; orderläggning sker alltid manuellt.

## 13. ICT-begrepp på dagsdata och vad systemet faktiskt ger (2026-12-10)
> **Obs:** siffrorna om "nuvarande systemet" (snitt +0,7 % per affär, +9…27 % per år) mäter mot noll, saknar courtage och använder tillgångsurval med framtidsinformation. De är överspelade av §18 (överskott mot slumpköp) och §18c/e (ärligt kontoresultat).
Masterdokumentet (ICT, orderflow, options, macro, quant, Zanshin) testades så långt gratis data räcker. Dagsstaplar, 217 tillgångar, köp på signalstängning, 5 dagars hållning, mot slumpmässig baslinje:
- **FVG-retest (long):** exceß −0,04 % (index) / −0,07 % (aktier). Ingen fördel.
- **Sweep av topp (kort):** ingen fördel (−0,02…−0,12 %).
- **Sweep av botten (long):** +0,03…+0,17 % per 5 dagar, störst i uppåttrend. Litet och troligen på kostnadsnivå; t-värdena är överdrivna av att tillgångarna rör sig samtidigt. Samma idé (köp svaghet i uppåttrend) som "Studs från nedre bandet" redan fångar.
- **Orderflow, options, GEX, Silver Bullet:** går inte att testa utan tick/optionsdata respektive intradag. Se intradagsresultatet i §11 (ingen edge på 5-min/timdata).

**Det nuvarande systemet i siffror** (uppspelning 3 år, samma regler och kostnader som Framåttest, x1): 2 885 stängda affärer, vinst i 56 %, snitt +0,7 % per affär, profit factor 1,5, ca 3 signaldagar per vecka. Aktier "Studs från nedre bandet": 55 % / +1,6 % (n=916), index samma strategi 57 % / +0,7 % (n=400), index "Månadsskifte" 57 % / +0,2 % (n=1569, PF 1,22). Målet nås bara i ca 10 % (aktier), 25 % (index) respektive 4 % (månadsskifte) av affärerna; resten slutar på stop eller tidsgräns. Förbehåll: strategierna valdes efter att resultaten setts, aktieurvalet har överlevnadsbias och affärer samma dag är korrelerade; siffrorna är en övre gräns tills Framåttestet visar annat.

**Handelsprofil "Jämn" (litet mål, bred stop)** – rutnät över stop 1–3 ATR × mål 0,5–3 ATR × hållning 5/10/20 dagar för "Studs från nedre bandet", hela historiken, delad vid 2019 (urval/test): stop 3 ATR, mål 1,5 ATR, 20 dagar gav test-träff 69 % (aktier) och 73 % (index) med positivt snitt (+0,69 % / +0,47 % per affär, PF 1,36 / 1,42) och likartat resultat i urvalet (aktier 71 % / +0,80 %). Brytpunkten för träff vid stop 3 / mål 1,5 är 67 %, så marginalen är tunn. Uppspelning 3 år, alla strategier, x1: Standard 56 % träff / +0,69 % snitt / PF 1,49; Jämn 64 % / +0,45 % / PF 1,38 (bara Studs: 56 % → 72 % träff, +1,3 % → +0,8 % snitt). Slutsats: Jämn ger fler vinster men lägre förväntad vinst per affär. Standard är kvar som förval; profilen väljs på Översikt och gäller köpkort, push och Framåttest.

**Profilerna på ett konto (uppspelning 3 år, insats så att förlust vid stop ≈ 1 % av kapitalet, högst N samtidiga positioner):** Standard med 3 / 5 / 8 platser: +9,4 / +14,8 / +27,1 % per år (största nedgång 9 / 17 / 19 % av 100 000 kr). Jämn: +1,9 / +1,2 / +4,2 % per år (nedgång 11 / 18 / 27 %). Den höga träffprocenten (63–67 %) räcker alltså inte: när insatsen sätts efter stoppavståndet blir varje vinst ca 0,5 R mot −1 R vid förlust. Slutsats: Standard är klart bättre på pengar; Jämn visas bara som jämförelse. Fler platser ger mer vinst men proportionellt större nedgång; det är ingen gratis förbättring.

## 14. Kontoresultat över hela historiken (2026-12-10)
> **Överspelad av §18c/§18e:** siffrorna nedan saknade courtage och använde tillgångsurval med framtidsinformation. Ärligt resultat: ca +24…+41 % på 10,9 år (spann +13…+38 % med slumpad turordning), nedgång −23 %.
Uppspelning på ett konto (100 000 kr, 1 % risk per affär, högst 3 samtidiga positioner, först till kvarn) från första möjliga signal (dec 2015, 530 affärer): **Standard +34 % totalt (ca +3 % per år), största nedgång −33 % av kapitalet**. Per år: 2016 −6 %, 2017 +6, 2018 −0,5, 2019 +14, 2020 +11, 2021 +2, 2022 −8, 2023 −14, 2024 +15, 2025 −3, 2026 +20. De senaste tre åren (+9 % per år) är en gynnsam period. Resultatet beror också på startdatum (platserna fylls först till kvarn).
Profiler över hela historiken: Standard +3,1 %/år, nedgång −33 %; **Stabil** (bred stop 3 ATR, mål 3 ATR, 5 dagar) +1,9 %/år, nedgång −14 %; Jämn +1,8 %/år, nedgång −19 %. Rutnät (stop 2/3 × mål 3/4,5/6 × 5/10/20 dagar, test sedan 2019): stop 3 ATR halverar nedgången mot stop 2 (−14…−25 % mot −30…−60 %) vid likartad avkastning (3–4 %/år); valt efter att ha sett 18 kombinationer, alltså in-sample.
Slutsats: med dagens strategier är förväntan måttlig och mycket volatil; mer pengar kräver mer risk (och proportionellt större nedgång), inte bättre träffprocent. Strategierna är valda på samma data.

## 15. Nya kandidater och prioritering mellan samtidiga signaler (2026-12-10)
**Kandidater** (klassnivå, inställning vald på första halvan, test på andra; överskott mot slumpkontroll per affär): Råvaror "Djup dipp på fem dagar" (1/3/3): +0,17 % → +0,58 %, t = 2,2 (svag; vald bland 4 strategier × 45 inställningar). Aktier/Index "Djup dipp" t = 5,6 / 5,5 men samma köp-svaghet-i-uppåttrend som Studs från nedre bandet (överlappar, ingen ny diversifiering). Råvaror Kapitulation/IBS/Inside bar och Aktier Säsong: inget. **Råvaror Djup dipp lades in** (11 råvaror valideras; hävstångstak 2×). Kontoeffekten är liten (platserna fylls av aktier först): 3,0 %/år, nedgång −31 %.
**Prioritering** (viktigast): ca 20 signaler per dag konkurrerar om 3 platser. Av sju egenskaper vid signalen höll bara volatilitet (ATR %) och bandbredd i båda halvorna, mätt i R (utfall per riskenhet): rangkorrelation +0,10 (urval) / +0,10 (test), översta mot nedersta tredjedelen 0,16 → 0,23 R (test). Dipp-djup, RSI och 5-dagarsrörelse var inkonsekventa. Uppspelning på kontot med "mest volatila först" samma dag: **+5,3 %/år, nedgång −26 %** mot +3,0 %/år, −31 % med först-till-kvarn. Köpnotiser och köpkort använder samma prioritet. Egenskapen valdes efter att ha sett sju, så det är en indikation.

## 16. Dag- och veckohandel (kort hållning)

Testat: Studs från nedre bandet (bb_studs) med stop 1–3 ATR, mål 0,5–1,5 ATR och hållning 1–3 dagar. Uppspelning på kontot sedan 2019, 3 platser, mest volatila först, 100 000 kr, 1 % risk per affär. Mått per vecka, inte per år.

- Vinstveckor: 44–53 % av veckorna. Ingen kombination ligger klart över hälften.
- Snitt per vecka: −127 till +65 kr på 100 000 kr. Bäst är stop 3 ATR, mål 1 ATR, hållning 1 dag (+65 kr/vecka, 4,7 affärer/vecka, nedgång −22 %).
- Stop 1 ATR förlorar pengar i alla kombinationer (−80 till −127 kr/vecka). Stop 3 ATR är bäst, i linje med tidigare test.
- Andelen vinstaffärer stiger med lägre mål (upp till 68 %) men pengarna gör inte det. Samma mönster som i §14.
- Dagsdata (48 dagar 5-min, 588 dagar timdata) visade ingen kantlinje för ORB/VWAP. Riktig daghandel går inte att validera med gratisdata.

Slutsats: veckohandel med dessa signaler är i praktiken jämnt, med små plusvärden efter kostnader. Ingen kort profil läggs till eftersom Stabil (stop 3, mål 3, 5 dagar) ligger på samma nivå. Appen visar nu vecko-mått: plusveckor, snitt, sämsta vecka och sämsta fyra veckor.

## 17. Matematisk bevisprövning (analyst/stats.py, kortet "Är det bevisat?" i Framåttest)

Metoder: bootstrap-intervall (blockbootstrap), permutationstest (teckenvändning), Holm och Benjamini–Hochberg för många tester, Deflated Sharpe, Monte Carlo av veckoutfall, Kelly, variance ratio (Lo–MacKinlay). Allt är ren numpy med tester i `tests/test_stats.py`. Data: 217 tillgångar, 10 743 avslutade affärer, x1 efter kostnader, in-sample.

**Slumpen kan inte förklara systemet som helhet, men enskilda "bästa strategi per aktie" är brus.**
- Alla affärer: snitt +0,66 % per affär (95 %: +0,53 till +0,80), vinstandel 55,5 % (54,5–56,4). På dagsnivå (1 535 signaldagar, korrelerade affärer medelvärdesbildade) +0,84 % (+0,50 till +1,23), p < 0,0001. Deflated Sharpe räknad på ca 1 000 provade varianter: 99,9 % sannolikhet att äkta Sharpe > 0.
- Per klass och strategi klarar Månadsskifte (index), Studs från nedre bandet (aktier och index) korrigering för många tester (Holm). Råvaror/Djup dipp är en indikation (p = 0,005, 180 affärer) men klarar inte korrigeringen.
- Per tillgång: 221 kombinationer, 44 med p < 0,05 (11 väntas av slump), 0 klarar Holm, 4 klarar BH 10 %. Urval per enskild tillgång är mestadels brus. Tilliten ligger i klass + strategi.
- Per år: aktier/Studs positiv 10 av 11 år, index/Studs 8 av 11, index/Månadsskifte 8 av 12, råvaror/Djup dipp 9 av 11. Svaga år 2018 och 2022 (björnmarknader).

**Varför köp-dipp har teoretiskt stöd (variance ratio):** aktier VR(10) median 0,89 och 66 % av aktierna har z < −2 (återgår mot snittet), index 0,93, råvaror 0,95–0,98 (20 % har z < −2). Senaste 8 åren svagare (aktier VR(5) 0,93). Gäller dagsdata; kan delvis vara bid-ask-studs och överlevnadsbias.

**Vad som inte stöds:**
- Veckodagstiming: ingen veckodag avviker signifikant (alla p > 0,11).
- Marknadsstress som stoppregel: utfallet är inte monotont (stress 1,25–1,6 sämst, över 1,6 bäst). Ingen pausregel läggs till.

**Vad som stöds:** volatilitet är förutsägbar (korrelation mellan |avkastning| imorgon och exponentiellt glidande snitt: median 0,37, 99 % av tillgångarna över 0,2). Insatsen ska därför styras av volatilitet, inte av känsla.

**Hur många oberoende satsningar finns det?** Effektivt antal (deltagandekvot av korrelationsmatrisens egenvärden, senaste 3 år): index 7,0 av 51, aktier 19,5 av 151, råvaror 8,3 av 15, alla 17,7 av 217. Tre samtidiga positioner är alltså ofta färre än tre oberoende satsningar.

**Veckoutfall (Monte Carlo, blockbootstrap, standardprofil, 2016→):** i 3 000 slumpade 26-veckorsperioder är utfallet minus i ca en av tre och 1 av 20 ligger under −6,8 % av kapitalet. Detta är spridning i historiska utfall, inte ett löfte.

### 17b. Tre regler som testades mot affärsdatan (inga ändringar gjorda)
- **Bredd (antal signaler samma dag):** ingen jämn trappa. Snitt per signal 0,6 % (1–2 signaler), 0,7 % (3–5), 1,3 % (6–10), 1,5 % (11–20), 0,5 % (över 20, mest Månadsskifte). Ingen "hög övertygelse"-nivå går att motivera.
- **Hälsoregeln** (stäng av strategi efter 12 dåliga månader): affärer som kom efter ett dåligt trailing-år gav i snitt +0,62 % mot +0,73 % efter ett bra år. Aktier/Studs var till och med bättre efter dåligt år (+2,4 %). Regeln har inget bevisat värde, men är i dag inaktiv (alla fyra strategier har status OK). Den lämnas som varning.
- **Regimblockeringar** (BLOCK i regime.py): nedtrendsblockeringen på aktier påverkar bara 18 av 3 484 affärer (snitt −1,3 %, för få för slutsats). Blockeringen av orolig marknad på index slår bort 339 affärer med snitt +0,5 % mot +0,64 % för tillåtna: skillnaden är inom osäkerhetsmarginalen, så blockeringen är oprövad (kostar ca en fjärdedel av indexsignalerna).
- Marknadsstress (relativ volatilitet) som pausregel: ej monoton, se §17.

## 18. Granskningsnatten: rättelser och ärligare bevis

En oberoende genomgång (säkerhet, robusthet, backtest, gränssnitt) hittade tre fel som gjorde resultaten för snälla. Alla tre är rättade och mätta om.

**1. Urvalet av tillgångar tittade på framtiden.** "Validerad" betydde positivt snitt över HELA historiken, och uppspelningen handlade bara validerade tillgångar. Nu får en tillgång handlas först när dess *egna tidigare avslutade affärer* (minst 15) har positivt snitt (`forward._qualified`, testat att historiken inte ändras när framtiden ändras). Kontouppspelning 2016→ (standardprofil, 3 platser, risk 1 %, med courtage): **+44,8 %** i stället för +68,6 % med efterhandsurval. Max nedgång −27 %. Det första talet är det som går att räkna med.

**2. Courtage saknades.** Nu dras courtage (procent + minimum i kr, per sida, enligt inställningarna) per affär. Kostnadskänslighet i Framåttest: med courtage 0,25 % per sida +37 tkr, med minst 39 kr per sida +12 tkr av ca +45 tkr, och ca 97 kr extra per affär tar bort hela vinsten. **Små insatser med fast minimicourtage är förlustaffärer i förväg.**

**3. Beviskortet testade mot noll, inte mot slump.** Slumpmässiga köp (var 5:e dag, samma stop/mål/tid) får också p < 0,001 i aktier, eftersom aktier stiger. Kortet mäter nu **överskott mot slumpköp i samma tillgång och samma år**, med klusterrobust p-värde per månad (inget golv som teckenvändning, vilket gjorde Holm-korrigering omöjlig). Resultat (affärer sedan 2015, x1 efter kostnader):

| Grupp | Affärer | Snitt | Slumpköp | Överskott (95 %) | Dom |
|---|---|---|---|---|---|
| Index · Månadsskifte | 5 524 | +0,24 % | +0,02 % | +0,22 % (−0,02…+0,47) | indikation (p 0,048, okorrigerat för att fyra grupper testats) |
| Index · Studs | 1 157 | +0,50 % | +0,29 % | +0,21 % (−0,17…+0,59) | inget bevisat |
| Råvaror · Djup dipp | 124 | +0,25 % | +0,18 % | +0,07 % | inget bevisat |
| Aktier · Studs | 3 325 | +1,12 % | +1,16 % | −0,04 % (−0,77…+0,69) | inget bevisat |

På dagsnivå är överskottet −0,18 % per signaldag (p 0,83). **Slutsats: Det som tidigare lästes som "bevisat" var till största delen marknadens uppgång (och överlevnadsbias i aktier). Enda gruppen med spår av verklig fördel är Månadsskifte på index.**

### Walk-forward över alla 22 strategier × 36 utgångar × 3 klasser (3 168 kombinationer, `tools/walkforward.py`)
Välj på 1980–2012 (IS), mät 2013→ (OOS), överskott mot matchad kontroll, klusterrobust p:
- **Index:** Månadsskifte IS +0,32 % (z 3,4) → OOS +0,14 % (z 1,5, p 0,07). Fördelen finns kvar men halveras; stabil över delperioder och jämna/udda tillgångar (+0,14…+0,34 %). Av alla index-kombinationer har bara 29 % positivt OOS-överskott; snittet för IS-topp-10 är +0,08 %.
- **Aktier:** den nuvarande huvudstrategin Studs 3/6/20 har överskott −0,21 % före 2013 och +0,24 % efter (p 0,22, intervallet innehåller noll i alla perioder). Dess +1 %/affär är marknadsdrift. Kortare varianter (Djup dipp 3/1/5: IS +0,44 %, OOS +0,22 %, p 0,09) har verkligt men **avtagande** överskott (+0,41 % före 2008, +0,62 % 2008–2014, +0,18 % 2015–19, +0,13 % 2020→).
- **Råvaror:** inget överskott OOS för någon kombination (IS-toppen går negativt OOS).
- Av 1 056 kombinationer per klass har 0 (aktier) / 1 (råvaror) / 18 (index) p < 0,05 OOS; 5 % förväntas av slump.

### Andra rättelser från granskningen
- Veckostatistik nu måndag–söndag och utan den pågående veckan (tidigare torsdag–onsdag).
- Månadsskifte beräknas på börsens lokala dag och som "sista stapeln före en ny månad" (klarar helgdagar; NZ50 träffade 0 av 180 månadsskiften förut).
- Slumpkontroll-texten per affär använder poolat överskott, inte månadsvikt (som gav 3–5 gånger för stora tal).
- `track`-rutan i köpkortet visar överskott mot slumpköp, och köpnotisen varnar när fördelen inte kan skiljas från noll.

**Att göra härnäst (inte gjort):** tillgångsfilter med punkt-i-tid-universum (överlevnadsbias), faktisk knock-out/Mini Future-modell, och att låta Framåttestet (live) avgöra om Månadsskifte håller.

### 18b. Tvärsnittseffekter (veckohandel) – testade mot universumets snitt
Köp de sämsta (reversal) eller bästa (momentum) i förra veckans/årets rangordning, håll en vecka, mät överskott mot snittet av alla tillgångar samma vecka. Klusterrobust p per månad.
| Universum | Signal | Överskott/vecka | Delperioder (85–99 / 00–09 / 10–19 / 20→) |
|---|---|---|---|
| 51 index (inga överlevnadsproblem) | Reversal 1 v, köp fredag | +0,18 % (z 6,8) | +0,10 / +0,31 / +0,11 / +0,19 |
| samma, köp måndag (1 dags fördröjning) | | +0,15 % (z 4,7) | +0,27 / +0,20 / **+0,05 / +0,09** |
| 151 aktier (dagens storbolag) | Reversal 1 v | +0,39 % (z 8,0) | +0,49 / +0,62 / +0,09 / +0,27 |
| samma, köp måndag | | +0,32 % | +0,46 / +0,46 / **+0,09 / +0,13** |
| 151 aktier | Momentum 12–1 | +0,30 % (z 5,5) | +0,48 / +0,21 / +0,20 / +0,20 |
| 15 råvaror | Reversal, momentum | ≈ 0 / negativt | – |
Läsning: effekterna finns men har krympt till 0,05–0,13 % per vecka de senaste 15 åren. Aktiesiffrorna är dessutom uppblåsta av överlevnadsbias (dagens storbolag; "höga volatiliteten vann" +0,36 %/vecka är ett typiskt tecken). Efter spread och courtage på ett certifikat (ca 0,3 % per rundtur) återstår ingenting. Ingen ny strategi läggs till.

### 18c. Kontoresultat, ärligt
Uppspelning sedan 2016 med ärligt urval, courtage och samma regler som köpnotiserna (hävstång sänks när förlust vid stop blir > 25 % av insatsen, bara en position per tillgång): +39,4 % på 10,9 år (≈ +3,1 %/år på kapitalet med 1 % risk per affär), max nedgång −22,8 %, Sharpe (vecko) 0,51. *(Efter att insatsen även räknar spread och courtage i förlusten vid stop, §18e: +41,0 %, −22,5 %, Sharpe 0,56.)* Det är i nivå med ett bredare aktieindex i risk/avkastning men med sämre nedgång i förhållande till vinsten, och sämre efter courtage vid små insatser. År med förlust: 2020, 2022, 2023, 2025. (Samma uppspelning utan live-reglerna gav +44,8 % / −27 %; regelföljsamheten kostade lite avkastning men sänkte nedgången.)

### 18d. Kalendereffekter på index (51 index, 1 dags hållning, överskott mot tillgångens eget snitt, klusterrobust p)
Testat: tradingdag 0–3 från månadens start, 0–4 från slutet, veckodag, månad. Delat före/efter 2013.
- Sista handelsdagen i månaden: +0,19 % (före 2013, z 2,7) → **+0,09 % (efter, z 1,4, p 0,08)**. Enda effekten som finns kvar i båda delarna. Dag 1 från slutet gick från +0,11 % till −0,09 %.
- Decembereffekten: +0,12 % före 2013 (z 3,3), −0,02 % efter. Veckodagar: ingen skillnad som håller (måndag +0,05 % efter 2013, p 0,05, bland 29 test).
Slutsats: stöd för Månadsskifte som enda kalendereffekt, men effekten har halverats (≈ 0,1 % per dag, i nivå med spread på ett certifikat).

### 18e. Hur mycket är tur i turordningen? (kontoresultatet)

Uppspelningen tar köplägen först-till-kvarn och prioriterar mest volatila tillgången när flera kommer samma dag. Eftersom platserna (3 samtidiga) är flaskhalsen avgör turordningen vilka affärer som alls tas. Kontroll: samma 2016→-uppspelning (standardprofil, courtage, expanderande urval, insats efter förlust vid stop inklusive spread och courtage) kördes 24 gånger med slumpad turordning inom dagen.

| | Resultat (kr per 100 000 kr kapital) |
|---|---|
| Systemets prioritering (volatilast först) | +41 000 |
| Slumpad turordning: mitten | +23 900 |
| Slumpad turordning: 5:e–95:e percentilen | +13 300 … +38 400 |
| Plus i hur många av 24 körningar | alla |
| Största nedgång (mitten) | −21 200 |
| Med efterhandsurval av tillgångar (inte upprepbart) | +45 800 |

Slutsats: resultatet är positivt i alla körningar, men systemets egen prioritering ligger över slumpspannet (över 95:e percentilen). Antingen är "volatilast först" en verklig fördel (stora rörelser ger mer per riskerad krona) eller så är det ett utfall av ett enda spår; det går inte att avgöra på 10,9 år och 451 affärer. Historiskt spann vid slumpad turordning: ca +10…+40 % på 10,9 år (mitten ca +24…+28 %; senaste omkörning +28 %, spann +9,9…+39,7 %), systemets egen prioritering ca +40 %. Spannet är historiskt, ingen prognos. Siffran visas i appen (Framåttest → uppspelningen, "Hur mycket är tur i turordningen?").

### 18f. Rättelse av p-värden (efter regressionsgranskningen)
Klusterrobusta p-värden använder nu Student-t med (antal månader − 1) frihetsgrader i stället för normalfördelning (simulering under nollhypotesen: 3 kluster gav 11 % falska positiva, 5 kluster 9 %). Effekt på beviskortet: index/Månadsskifte +0,21 % (−0,04…+0,45 %), p = 0,049 ⇒ domen sänkt till **svag indikation** (intervallet korsar noll). Övriga grupper oförändrat "inget bevisat". Per tillgång: 13 av 206 under 5 % (10,3 väntat), 0 efter Holm.

### 18g. Månadsskifte på index: vad det ger i produkt och hur jämnt det är
Index/Månadsskifte (köp sista handelsdagen i månaden, stop 2 ATR, mål 3 ATR, tid ut efter 3 dagar), 5 792 affärer 2015→, efter spread/slip/finansiering. Snitt per affär: x1 +0,23 %, x2 +0,25 %, x3 +0,54 %, x5 +1,12 % (spridning per affär 2,2 / 4,4 / 6,7 / 11,2 %). Träff 53–55 %, medianen följer snittet. Per år (x1, rått snitt): 2016 −0,2, 2017 +0,3, 2018 −0,4, 2019 +0,1, 2020 **+1,4**, 2021 +0,7, 2022 0,0, 2023 0,0, 2024 −0,1, 2025 +0,1, 2026 +0,5 %. Det mesta av snittet kommer alltså från 2020–2021; övriga år ligger nära noll. Eftersom alla index signalerar samma dag finns det bara ca 12 oberoende observationer per år (≈ 130 totalt): därför "svag indikation" i beviskortet och inget mer. Räknat på ett konto ger 12 signaldagar per år, 1 % risk per affär och några index per dag i bästa fall ett par procent per år före courtage – i nivå med slumpspannet i kontoresultatet.

Tilläggskontroll av "volatilast först" (alla stängda affärer, tredjedelar efter ATR %): snitt-R per affär (avkastning delat med stoppavståndet) stiger monotont med volatiliteten: index 0,02 → 0,08 → 0,14, aktier 0,12 → 0,13 → 0,19 (råvaror för få affärer). Det stöder att prioriteringen inte bara är tur, men R är mätt mot noll (inte mot slumpköp) och därmed delvis marknadens uppgång; det är ett in-sample-mönster utan egen korrigering för flera tester.

### 18h. Regimfilter (över/under 200-dagarssnitt, låg/hög volatilitet) – nollresultat (2026-12-11)
Fråga: förbättras överskottet mot slumpkontroll om signalerna bara tas i ett visst marknadsläge? Testat för de strategier som hade ≥150 affärer efter 2013 i alla regimer (index 8, aktier 8, råvaror 6 strategier), tre utgångskombinationer (stop/mål/tid 2/3/10, 1/2/5, 2/6/20), klusterrobust p per månad.

**Första körningen var vilseledande.** Mot en kontroll som inte var matchad på regim såg "under 200-snittet" och "hög volatilitet" fantastiska ut (index +0,48 %/+0,25 % per affär, 100 % av strategierna positiva). Det var ett artefakt: även slumpköp studsar mer under snittet och i orolig marknad, så regimen i sig ger "överskott" mot en kontroll som blandar alla lägen. När kontrollen matchas på samma år **och** samma regim försvinner effekten: medelöverskottet är −0,7…+0,2 % per affär, 12–50 % av strategierna är positiva, och **0 av 834 test klarar Holm**. Ingen regim är konsekvent bättre än någon annan.

Slutsats: inget regimfilter läggs in. Det stärker huvudbilden i §18: strategiernas utfall följer till stor del marknadsläget (som slumpköp också gör), och det som återstår som överskott är litet. Lärdom för alla framtida tester: kontrollen måste matchas på det man filtrerar på.

### 18i. Konfidensintervall på snittet per vecka (kontoresultatet)
Blockbootstrap (block om 4 veckor, 2 000 dragningar) på veckoresultaten i uppspelningen visas nu bredvid "Snitt per vecka". Exempel på 3 års historik (156 veckor, 100 000 kr): snitt +88 kr/vecka, 95 % intervall −89 … +232 kr. Intervallet innehåller noll: även med positivt snitt går det inte att statistiskt skilja kontoresultatet från "ingen edge" på 3 år. Det är samma budskap som order-Monte Carlo (§18e) och bevisprövningen (§17): resultatet är inte bevisat, bara inte motbevisat.

### 18j. Natt mot dag: köpa på stängning och sälja på öppning (dagsdata 2016→, klusterrobust p per månad)
Snitt per natt (stängning→nästa öppning) respektive per dag (öppning→stängning), alla tillgångar i klassen, dagar med |rörelse| < 30 %:

| Klass | Affärer | Natt | Dag | Natt − dag |
|---|---|---|---|---|
| Index (51) | 138 239 | +0,034 % (p < 0,001) | +0,007 % (p 0,22) | +0,026 % (p 0,001) |
| Aktier (151) | 412 943 | +0,041 % (p < 0,001) | +0,021 % (p 0,03) | +0,020 % (p 0,11) |
| Råvaror (15) | 41 238 | +0,058 % (p < 0,001) | −0,008 % (p 0,68) | +0,066 % (p < 0,001) |

Det är den välkända "nattdriften": nästan hela uppgången sker mellan stängning och öppning. Men **den går inte att tjäna pengar på här**: +0,03…0,06 % per natt är en tiondel av vad en hel rundtur spread kostar i en BULL-produkt (ca 0,3 %), och en daglig rundtur betalar spread två gånger plus finansiering. Dessutom är "öppning" i dagsdata för kontantindex ofta första notering och kan innehålla mekaniska effekter. Slutsats: statistiskt tydlig, ekonomiskt oanvändbar för manuell handel; ingen strategi läggs till. Verktyg: `tools/overnight_check.py`.

### 18k. Deflated Sharpe på kontots veckoresultat
Metod: Bailey & López de Prado – sannolikheten att den sanna veckovinsten är > 0 när man tar hänsyn till att flera varianter prövats (här 22 strategier) och till skevhet/tjocka svansar. Kört på uppspelningens veckoserie (3 år, 156 veckor, standardprofil): snitt +39 kr/vecka (95 %: −128…+167), Sharpe (år) ca 0,31, skevhet +0,24, kurtosis 4,7. **Sannolikhet att den sanna vinsten > 0: 70 % utan avdrag, 8 % efter avdrag för 22 prövade strategier** (över 95 % krävs för "hållbart"). Slutsats: tre års veckoresultat går inte att skilja från tur när man räknar med urvalet. Visas som "Sannolikt > 0 (DSR)" i Framåttest. Siffran är live och ändras med data.

## 19. Volatilitetsstyrd hävstång för dagliga BULL (förhandsregistrerad, 2026-12-12) – nollresultat

Fråga: väx kapitalet mer om hävstången väljs efter väntad volatilitet (lägre när marknaden är orolig, högre när den är lugn) än med samma
hävstång hela tiden? Metod, kostnader och beslutsregel låstes i `tools/bull_study.py` innan riktig data kördes (bytesbandet ×1,5 lades till
efter ett prov på syntetisk data, före riktig data). Data: hela bevakningslistan via Yahoo i GitHub Actions (223 av 224 tillgångar),
träning före 2013, test 2013→. Samma genomsnittliga hävstång i träningen, byte av produkt kostar spread + slippage, ca 3 byten/år.

| Klass (antal) | x | Styrd bättre än konstant | Tillväxt/år median konstant → styrd | Årsskillnad 95 % (bootstrap år) | Dom |
|---|---|---|---|---|---|
| Index (48) | 2 | 6 % | 7,3 % → 4,3 % | −5,5 … −0,5 % | sämre |
| Index | 3 | 17 % | 4,1 % → 0,5 % | −10,2 … −1,2 % | sämre |
| Index | 5 | 31 % | −11,5 % → −18,3 % | −14,3 … +10,9 % | ingen förbättring |
| Råvaror (16) | 2 | 31 % | −14,8 % → −14,5 % | −7,6 … +3,6 % | ingen förbättring |
| Råvaror | 3 | 50 % | −40,7 % → −38,0 % | −10,5 … +18,0 % | ingen förbättring |
| Råvaror | 5 | 75 % | −129 % → −119 % | −11,3 … +79,4 % | ingen förbättring (båda förstör kapitalet) |
| Aktier (139) | 2 | 27 % | 8,8 % → 5,3 % | −6,1 … 0,0 % | sämre |
| Aktier | 3 | 23 % | 1,2 % → −8,3 % | −16,5 … −4,4 % | sämre |
| Aktier | 5 | 27 % | −42,5 % → −61,6 % | −35,8 … −0,9 % | sämre |

Slutsatser: (1) Volatilitetsstyrning ger **ingen förbättring** för någon klass enligt den låsta regeln – för index och aktier är den till och med
sämre (att öka hävstången när det är lugnt straffas när oron kommer tillbaka, plus byteskostnader). Styrd slår oftast den blandade kontrollen,
så volatilitetens timing innehåller lite information – men inte tillräckligt för att slå att ligga still. Appens regel att gå ett steg NED i
hävstång vid hög prognosticerad volatilitet (aldrig upp) lämnas som en riskbroms, inte som en avkastningskälla. (2) Att HÅLLA dagliga
hävstångsprodukter länge förstör kapital: medianindex vid x5 −11,5 %/år, medianråvara redan vid x2 −14,8 %/år (terminsrullning,
finansiering och nötning; terminsserierna från Yahoo är inte rullningsjusterade, så råvarusiffrorna är osäkra), medianaktie x3 ≈ 0. Det stöder
hävstångstaken i `risk.LEV_CAP` och att BULL ska användas för korta affärer. Överlevnadsbias: aktierna är dagens storbolag.

## 20. Djupanalys efter första framåttestet, och ett låst test (2027-01-01)

**Första testet (10–31 december 2026, x5, 5 000 kr per affär):** 20 avslutade affärer, 8 med vinst, totalt −1 665 kr (aktier −1 225, index −440).
Bara fem signaldagar, inget Nasdaqläge. Nasdaq 100 steg 2,6 % under tiden. Ungefär var fjärde treveckorsperiod i historiken har varit lika dålig
eller sämre, så resultatet säger lite. Reglerna ändrades dessutom under testet.

**Motorn räknar rätt.** 20 918 affärer räknades om med separat kod, och 6 600 prov visade att inga signaler använder framtida kurser. Felet låg i
hur bra historiken såg ut, inte i uträkningen av varje affär.

**Siffrorna var för snälla.** `class_evidence` viktade varje månad lika, köpte på signaldagens stängning och jämförde signaler som kräver uppåttrend
med slumpdagar i alla lägen. Rättvis mätning (`analyst/fair.py`, `tools/fair_evidence.py`): varje affär lika mycket, köp på nästa öppning
(månadsskifte: stängning), utgångar enligt profilen max 7 dagar, slumpdagar i samma tillgång, årtionde och trendläge. Lögndetektor: samma
mätning på omkastade kurser ger mellan 0,00 och +0,09 %, alltid med noll inom intervallet.

| Grupp (x1, efter kostnad) | Affärer | Överskott mot slumpdag | 95 % | Tidigare i appen |
|---|---|---|---|---|
| Aktier, studs | 13 066 | +0,25 % | +0,07 … +0,42 | +0,91 % |
| Index, studs | 4 419 | +0,14 % | −0,05 … +0,35 | +0,45 % |
| Index, månadsskifte | 19 086 | +0,23 % | +0,08 … +0,38 | +0,22 % |
| Råvaror, djup dipp | 786 | +0,22 % | −0,07 … +0,54 | +0,35 % |
| Nasdaq 100, månadsskifte (1986→) | 483 | +0,28 % | 0,00 … +0,53 | – |
| Nasdaq Composite, månadsskifte (1971→) | 658 | +0,24 % | +0,07 … +0,42 | – |
| Nasdaq 100, studs | 133 | +0,03 % | −0,53 … +0,59 | – |
| Nasdaq Composite, studs | 153 | −0,12 % | −0,52 … +0,30 | – |

Två kontroller som INTE ska användas: slumpdagar halvåret efter signalen med trendfilter (ger +0,60 % på ren slumpdata) och centrerade fönster.

**Jämfört med att bara äga Nasdaq:** uppspelningen av kontot över 7,8 år gav +24 181 kr på 100 000 kr. 20 000 kr i Nasdaq 100 utan hävstång gav
+53 899 kr under samma tid. Framåttestet visar därför alltid jämförelsen (`forward.nasdaq_hold`).

**Ändrat:** studsen är avstängd på Nasdaq 100 och Nasdaq Composite (`strategies.LIVE_OFF`), kvar är månadsskiftet, ungefär ett köpläge i månaden.
Köpkort, notiser och beviskort använder den rättvisa mätningen. "Bekräftad" kräver att hela intervallet ligger över noll både på hela historiken
och sedan 2013. Nasdaq klarar inte det (sedan 2013: +0,13 %, −0,21 … +0,47).

**Låst test 4 januari – 6 april 2027** (`static_data/forward_lock.json`, bestämt 2027-01-01, före första affären):
- Väntade Nasdaqsignaler: 29 januari, 26 februari, 31 mars. Övriga tillgångar följs utan köpnotiser.
- **Stoppa** om snittet för månadsskiftet på alla index (x1, efter kostnad) är sämre än −1,0 % per affär. Historiskt är 5:e percentilen för tre
  månadsskiften i rad −1,06 % (105 fönster sedan 2018), och ungefär vart tredje fönster har slutat på minus.
- Annars **fortsätt**. Testet kan inte ge svaret "bevisat": att visa en fördel på 0,15 % kräver ungefär 1 850–3 900 affärer.
- Teknik: alla tre signalerna ska ha gett notis i tid, och servern ska ha varit uppe minst 95 % av tiden.
- Regler, kostnader, urval och räknemotor har ett avtryck. Ändras något visar appen "Reglerna har ändrats" och domen blir ogiltig.
