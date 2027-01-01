# Trading Command Center (localhost)

Starta:
```bash
pip install -r requirements.txt
python3 -m analyst.server          # skriver ut http://127.0.0.1:8765/?token=...  (öppna den adressen EN gång)
```
Dashboarden är det huvudsakliga arbetsverktyget: live chart per tillgång med AI-ritningar (entry-zon, stop, mål 1/2, stöd/motstånd,
trendlinjer, utbrotts-/bekräftelsenivåer), osäkerhetskon och scenarier, förslagspanel (granska, bevaka, avvisa, paper, registrera verklig affär),
positioner (PAPER och VERKLIGA helt åtskilda), statistik och AI-chat med klickbara nivåreferenser.
Se `ARCHITECTURE.md`. **Ingen automatisk orderläggning finns.** Verkliga affärer görs manuellt hos mäklaren och registreras här.

**Viktigt – bevis:** kör fliken *Bevis → Kör bevistest* innan du litar på signalerna. På 11 tillgångar/ca 10 år (294 out-of-sample-affärer, RESEARCH §1)
hade reglerna **ingen bevisad fördel** (snitt +0,06R mot +0,15R för slumpade entries, p 0,84) och med x15 var medianaffären −24 till −29 %.
Dashboarden visar detta som *EJ BEVISAD* i toppraden tills ett test klarar det förhandsbestämda kriteriet. Dina egna siffror kan skilja sig – kör testet själv.

Flikar: *Översikt* (köpläge, plankort, dina positioner), *Diagram*, *Historik*, *Lärlabb*, *Framåttest* (uppspelning av alla köpläge sedan start, veckostatistik), *Notiser* och *Bevis*. Hävstångs- och riskplanering (insats, stop, förlustgränser, händelsekalender) finns i plankortet och i risk-grindarna; mobilnotiser via ntfy.


**Vy:** startsida *Idag* med marknadsstämning och köpläge; klartextruta med risknivå och räkneexempel; ordförklaringar vid facktermer. Läget Enkelt/Avancerat finns inte längre – allt visas i en vy.

**Kompakt analys med hävstång i fokus:** analysrutan är en rad om läget, en rad om planen, ett räkneexempel och en hävstångstabell (x2–x15, markerar högsta nivå som passar dina regler); allt längre ligger bakom *Förklara mer*. Kortet *Vad historien visar* (`/api/asset/{id}/history`) räknar från lagrade dagsdata: avkastning 1/3/5/10 år, största fall och återhämtningstid, trend, säsongsmönster (märkta svaga när de kan vara slump) och hur daglig hävstång hade gått.

**Hetlistan:** vänsterspalten sorterar ~150 storbolag (USA och Sverige) plus index och råvaror efter var det händer mest just nu och tonar ner resten. Det är en prioritering av din uppmärksamhet, inte en förutsägelse – studien i `RESEARCH.md` (151 bolag) hittade ingen egenskap som förutsäger vilka bolag som rör sig bäst.

**Resultat av alla kontrollerade tester:** se `RESEARCH.md` (egna regler, 8 strategier, trendföljning över 19 marknader – ingen dokumenterad fördel).

**Strategilabb** (`Bevis → Kör strategilabb`, eller `analyst/lab.py`): prövar 8 kandidatstrategier med förhandsfastställda parametrar, entry nästa öppning,
gapmedvetna utgångar, out-of-sample (sista 40 %), jämförelse mot slumpade entries och Bonferroni-korrigering. Resultat 2026-12-01 på 11 tillgångar/10 år:
ingen strategi har bevisad fördel (bekräftat på 26–55 års data för guld, silver, Nasdaq 100 och S&P 500; med hävstång är medianaffären negativ för alla); allt är positivt även för slump (urvalsbias: dagens vinnare i lång uppgång); alla long-strategier förlorade 2022.

Valfritt: `cp .env.example .env` och sätt `ANTHROPIC_API_KEY` för fri AI-dialog (annars regelbaserad chat).
Kostnadsantaganden för pappershandel (spread, slippage, courtage, finansiering) ligger i `config.json` → `paper`.
Tester: `python3 -m pytest` (syntetisk data). Backend/CLI från tidigare steg fungerar fortfarande (`python3 -m analyst scan`).

---

# Marknadsanalytiker

Data-först marknadsanalys för etablerade tillgångar (guld, silver, Nasdaq, stora bolag, index).
Ger konkreta förslag med entry, stop-loss, mål, risk/reward, tidshorisont och motargument – och följer upp dem.

## Principer (hårdkodade, inte önskemål)
- **Inga påhittade kurser.** Utan färsk, verifierad data (max 5 dagars ålder) görs ingen analys.
- **Styrkepoängen (0–100) är heuristisk**, inte en sannolikhet. Den empiriska träffbilden kommer från en
  historisk test av samma regler på samma tillgång (in-sample, flaggas när n < 20).
- **Hellre tre bra än tjugo dåliga:** `scan` visar max 3 förslag; resten blir en rad.
- **Statusar:** `MÖJLIG ENTRY`, `BEVAKA`, `AVVAKTA`, `KÖP INTE`. Förslag vars regler historiskt förlorat på tillgången nedgraderas.
- Avgifter/spread dras av i risk/reward (`cost_pct`). Positionsstorlek räknas från kapital och risk per affär.
- **Ej automatiserat:** fundamenta, makro och nyheter. Det står i varje rapport – kontrollera manuellt.

## Användning
```bash
pip install pandas numpy
python3 -m analyst scan                 # skanna bevakningslistan (config.json)
python3 -m analyst scan --save          # spara BEVAKA/MÖJLIG ENTRY för uppföljning
python3 -m analyst analyze Guld         # djupanalys av en tillgång
python3 -m analyst --capital 250000 --risk-pct 0.5 analyze Nasdaq\ 100
python3 -m analyst follow               # entry nådd? stop? mål nära? analysen ogiltig?
python3 -m analyst review               # utvärdera tidigare förslag (vinstandel, snitt-R)
python3 -m analyst watch --interval 3600   # proaktivt: följ upp + skanna löpande
python3 -m pytest                       # tester (syntetisk data)
```
Proaktiv körning via cron (vardagar efter börsstängning):
`30 22 * * 1-5  cd /sökväg/marknadsanalytiker && python3 -m analyst follow && python3 -m analyst scan --save >> rapport.log`

## Nytt: köpläge, plankort och mobilnotiser
- Hetlistan har flikar (Råvaror/Index/Aktier), visar bara aktiva (knapp *Visa inaktiva*), skylt **KÖPLÄGE NU / BEVAKA / VÄNTA – nyhet**, online/stängd och minikurva.
- *Så gör du*-kortet: hävstång, insats, stop-loss (nivå + % + kr), mål, hålltid, strategi och en målräknare ("jag vill tjäna 2 000 kr").
- Mobilnotis vid köpläge: fliken Notiser → *Skapa min kanal* → installera appen ntfy och prenumerera på kanalnamnet. Notisen innehåller produkt, insats och nivåer i kr, inga kontouppgifter.
- Bara marknader som är öppna (online) visas; stängda dyker upp igen när de öppnar. Reglage: *inaktiva*, *stängda*.
- 22 strategier testade mot slumpkontroll (`analyst/strategies.py`, RESEARCH.md §6). Fyra kombinationer ger KÖPLÄGE NU (Studs: index och aktier, Månadsskifte: index, Djup dipp: råvaror). Ingen är bevisad mot slumpköp; bara Månadsskifte på index är en svag indikation (RESEARCH §18). Notis med produkt, stop, mål och realistisk förväntan.
- AI-chatten är en flytande knapp (🤖) som öppnas/stängs, valet minns.
- Förberäknad spelbok: `analyst/static_data/playbook.json.gz` (se RESEARCH.md §5). Hämta ny djup data: `scripts/fetch_extra.py`.

## Framåttest (3 veckor)
Fliken **🧪 Framåttest** spelar upp alla köplägen sedan startdatumet (`config.json` → `forward`, standard 2026-12-10, 21 dagar) och visar utfall per klass (index/aktier/råvaror), per strategi och hävstång, mot backtestens förväntan. Tillståndslöst (räknas om från marknadsdata), så Renders omstarter spelar ingen roll. Vid dag 21 skickas en notis. Se även *Kända svagheter* i fliken.

## Datakällor
Yahoo Finance (chart-API) → Stooq → egen CSV (`{"name": "X", "csv": "fil.csv"}`, kolumner Date,Open,High,Low,Close,Volume).
Svarta lådor eller delay hos källorna är inte verifierade av verktyget; kontrollera kursen mot din mäklare före handel.
Terminer (GC=F, SI=F) kan skilja sig från spotpris. Kontrakt rullar → historik kan ha hopp.

## Metod (kort)
Trend (SMA50/200) · stöd/motstånd (klustrade swing-nivåer, ingen framåtblick) · RSI-återhämtning och positiv divergens ·
MACD-vändning · utbrott över 20-dagars högsta · volym · överköpt/utsträckt ger poängavdrag.
Stop = under närmaste stöd (1–3 ATR), mål = motståndsnivå eller ATR-baserat tak. R/R netto ≥ 2 krävs för `MÖJLIG ENTRY`.

## Begränsningar
Främst dagsdata; intradagsinsamling finns men är för kort (ca 48 dagar) för att säga något om dagshandel. Backtesten är liten och delvis in-sample – den visar inte framtida avkastning.
Stopp/mål i uppspelningen är gapmedvetna, men skatt, valuta och korrelation mellan förslag ingår inte. Ej finansiell rådgivning.

## 🐂 BULL-experten (hävstång, stängning, återställning)

Varje plankort och köpkort har en ruta *BULL-experten* (`analyst/bull.py`, API `/api/asset/{id}/bull?lev=&hold=`) som räknar på hur ett dagligt hävstångscertifikat (BULL/BEAR AVA, Morgan Stanley) faktiskt beter sig:
- **Sälj senast:** certifikatet stänger 17:25 eller 22:00 (se `hours.py`); sedan kan du inte sälja förrän nästa öppning, men underliggande rör sig ändå. Rutan visar sälj-senast-tid (15 min före stängning, spreaden vidgas), hur många timmar du är låst (helg/helgdag) och en dom: *sälj före stängning* eller *går att hålla över natten med x?*.
- **Natt- och helggap:** från dagsstaplarna (öppning mot föregående stängning) – vad 1 natt/helg av 100 hade gjort med produkten vid vald hävstång, och hur ofta gapet passerat återställningsnivån.
- **Återställningsnivå (Reset Level):** når underliggande den under dagen ombalanseras produkten direkt och förlusten låses (X10 med 2 % buffert ⇒ ca 18 % kvar). Bufferten är produktspecifik (2–15 % på produktsidorna); utan ISIN används en uppskattning (råvaror 2 %, index 3 %, aktier 4 %) och det står i rutan.
- **Effektiv hävstång** just nu (kurs ÷ (kurs − finansieringsnivå)), **nötning** per dag (L(L−1)/2·σ² + finansiering) och **bästa hävstång** enligt Lärlabbets tillväxt utanför urvalsperioden.
- **Läs produktens egna nivåer:** skriv ISIN i rutan → `/api/bull/product/{isin}` läser Financing Level, Reset Level, ratio, köp/sälj och om produkten är uppsagd från Morgan Stanleys produktsida (bara giltiga ISIN, 2 min cache).
- **Riskregel:** storleksförslaget sänker hävstången om 1 natt av 100 historiskt hade kostat mer än *max förlust i % av insatsen* medan certifikatet var stängt (motiveringen visas).
- **Larm för riktiga positioner** (instrumenttyp `daily_leveraged`): *BULL STÄNGER SNART* ca 30 min före stängning (hög nivå inför helg eller när natten är för riskabel för din gräns) och *ÅTERSTÄLLNINGSNIVÅ* när underliggande gått 65 % respektive 85 % av vägen mot nivån. Registrera produktens Reset Level i fältet knockout-nivå och Financing Level i finansieringsnivå för exakta larm.
- AI-chatten får samma underlag och svarar på t.ex. "när måste jag sälja innan den stänger?" och "vad är återställningsnivå?".
Allt är modeller för planering och larm; produktens sida hos Avanza/Morgan Stanley är facit.

## 📊 Historik

Knappen **📊 Historik** i huvudmenyn spelar upp systemets köplägen bakåt (3 mån / 1 år / 3 år) och visar vinster och förluster i kronor: resultat, vinstandel, vinstfaktor, största nedgång, ackumulerad kurva, per månad, per inriktning/strategi och senaste affärer. Du väljer hävstång, insats per affär och max samtidiga affärer. Endpoint: `/api/history`. **Observera:** strategierna är valda på samma historik (in-sample) – siffrorna visar hur systemet beter sig, inte vad du kan förvänta dig framåt. Det ärliga facit är fliken Framåttest.

## ⏱ Intradagsinsamling

Tjänsten sparar 5-minutersdata för Nasdaq-100- och S&P 500-terminer (NQ=F, ES=F) var 30:e minut (`intraday`-tabellen, idempotent). Gratiskällan lämnar bara ca 60 dagar bakåt, så **evidensen växer bara om tjänsten har en persistent disk** (se render.yaml, plan Starter) – annars nollställs den vid omstart. Sidan Bevis visar hur många dagar som sparats, när 120/250/750 dagar nås, och utvärderar ORB och VWAP-trend mot slump på all sparad data.

## 🛠 Drift, backup och ärlig bevisnivå

- **Åtkomst:** allt utom startsidan, `/healthz` och statiska filer kräver token (`?token=…` första gången, sedan cookie). Token ligger i `ANALYST_ACCESS_TOKEN` eller i `.token` (rättighet 600). Logga ut: `POST /api/logout`.
- **Hälsa:** `/healthz` svarar 503 om bevakningen har stannat (så att en uppringning/UptimeRobot märker det). I appen visas en röd banner om servern inte svarar eller något jobb hänger.
- **Backup:** Notiser → "Ladda ner säkerhetskopia" (`GET /api/export`: positioner, affärer, instrument, inställningar, journal, senaste händelser). På Render måste en **persistent disk** vara monterad och `ANALYST_DATA_DIR` peka dit (t.ex. `/var/data`), annars försvinner dina registrerade affärer vid omstart – appen varnar när disken saknas.
- **Stoppbevakning som inte får tystna:** larm för riktiga positioner skickas även om databasen inte går att skriva (reservutskick, högst en gång per timme), kurser utanför ×0,1…×10 av senaste stängning och NaN/negativa värden används aldrig, en gammal kurs ger "kan inte följa stop"-varning, stop/mål/tid ut ges inte upp förrän efter 3 dygn (försenade larm märks med klockslag), och en misstänkt aktiesplit märks i larmet.
- **Automatisk nattlig backup (gratis, GitHub Actions):** `.github/workflows/backup.yml` hämtar `/api/export` kl 03:17 UTC, krypterar med AES-256 (gpg) och sparar som artifact i 30 dagar (Actions → körningen → Artifacts). Kryptering är obligatorisk eftersom artifacts i publika repon kan laddas ner av alla GitHub-användare. Lägg tre secrets under Settings → Secrets and variables → Actions: `ANALYST_URL` (https://…onrender.com), `ANALYST_ACCESS_TOKEN` (samma som i Render) och `BACKUP_PASSPHRASE` (valfri lång fras – spara den i lösenordshanterare, utan den går kopian inte att öppna). Första gången: Actions → "Nattlig säkerhetskopia" → Run workflow. Öppna: `gpg -d backup.json.gpg > backup.json`. Det finns ingen import-knapp – kopian är till för att du ska kunna läsa av och skriva in affärerna igen.
- **Hälsokoll (gratis):** `.github/workflows/keepalive.yml` pingar `/healthz` var 10:e minut och misslyckas (GitHub mejlar dig) om svaret inte är 200. GitHubs cron är "best effort" och stängs av efter 60 dagar utan aktivitet i repot – använd gärna UptimeRobot (gratis) på `/healthz` som huvudkoll.
- **Varför kan en BULL vara stängd?** Avanzas BULL/BEAR (ändelse "AVA", utfärdare Morgan Stanley, handelsplats First North Stockholm) har egna öppettider – inte samma som underliggande marknad. Enligt Avanzas hjälpsida "Vilka öppettider gäller för Avanza Markets?": vardagar **08:15–22:00** för produkter på råvaror, utvalda globala index, valutor och amerikanska aktier; **09:00–17:25** för övriga (t.ex. svenska aktier), med undantag beroende på underliggande, och avvikelser vid halvdagar och sommar-/vintertidsomställningar. Amerikanska index antas gå till 22:00, övriga index tolkas försiktigt som 09:00–17:25 (Avanza anger inte vilka index som är "utvalda"). Svenska helgdagar räknas som stängt. Därtill: när underliggande marknad är stängd sätter utställaren (market maker) väldigt breda priser eller drar tillbaka dem (produktsidan kan visa spread på 15 %), och produkten kan vara pausad/knockad. Appen visar "● BULL öppen" / "● marknad öppen · BULL stängd" / "● stängd" per tillgång, varnar på köpkortet och i köpnotisen, och skickar ingen köppush förrän både certifikatets tidsfönster och underliggande marknad är öppna med färsk kurs (`analyst/hours.py`). Produktens egen sida på Avanza är facit.
- **TradingView-diagram (gratis):** knappen "TradingView" över diagrammet öppnar TradingViews gratis inbäddade proffsdiagram (5 min/15 min/1 tim/dag) för tillgången. Det är bara visning – TradingView har inget tillåtet gratis datainterface, så analys, larm och stop-bevakning använder fortsatt appens egna källor. CME/COMEX/NYMEX-terminer blockeras i gratisvyn; för råvaror och några index visas därför spot/CFD-priset (OANDA/CAPITALCOM). 217 av 224 tillgångar har diagram (provladdade i webbläsare); sju mindre index saknas.
- **Vilka BULL går att handla nu?** Varje tillgång i listan visar "● BULL öppen" (certifikatens handelsplats och underliggande marknad öppna, färsk kurs), "● marknad öppen · BULL stängd" (t.ex. kväll/natt/helg/helgdag när terminerna rör sig men certifikaten inte) eller "● stängd". Samma bedömning styr köpkorten och köppushen.
- **Max 7 dagars hållning (standardprofil "Max 7 dagar"):** ingen position föreslås hållas längre än en vecka (stop 2 ATR, mål 3 ATR för Studs från nedre bandet; månadsskifte och råvaruvarianten är redan ≤3 dagar). Äldre profiler (Standard 10–20 dagar, Stabil, Jämn) går att välja under Framåttest → Handelsprofil. Uppspelning sedan 2016 på 217 tillgångar (x1, efter kostnader): Max 7 dagar ≈ +5,0 %/år med största nedgång −16 % och sämsta affär −13 % mot Standard ≈ +3,7 %/år, −23 % och −24 % – men sämre vinst per affär (0,34 % mot 0,57 %). Profilen valdes bland fyra testade ⇒ indikation, inte bevis.
- **Beständigt minne (`analyst/memory.py`, API `/api/memory`):** varje köprekommendation som skickas sparas i databasen (på persistent disk överlever den omstarter och uppdateringar) med ingång, stop, mål, hållning, hävstång, insats och marknadsläget vid beslutet (volatilitet mot normalt, regim). Monitorn följer upp den mot dagsstaplarna (stop först, gap fyller vid öppning), skriver utfallet i x1–x20 (daglig nollställning, före spread) och en faktabaserad lärdom per avslut. `/api/memory` ger sammanfattning per strategi, profil och regim med Bayesiansk osäkerhet (Beta-intervall; under 30 affärer säger siffrorna lite), `/api/memory/search?q=` söker lärdomar och `POST /api/memory/lesson` låter dig lägga till egna. Minnet ändrar aldrig strategierna av sig själv – det mäter. Regelbyten sker först efter test mot slumpkontroll.
  - **Bollplanket (chartens fingeravtryck):** varje affär sparas också med 17 mätbara chartegenskaper vid ingången (RSI, avstånd till glidande medelvärden i ATR, Bollinger-läge, momentum, volatilitetsrang, Heikin Ashi-färg/serier, månadsslut, gap m.fl.). `POST /api/memory/backfill` (bakgrundstråd, låg prioritet, en i taget; ~30 s på en vanlig dator, längre på Renders lilla server) fyller minnet med strategiernas historiska affärer (profil `hist:<profil>`, ~30 000 st) – *in-sample*, eftersom strategierna valts på samma data. `GET /api/memory/analyze` frågar per strategi vad som skiljer vinnare från förlorare: träffprocent i lägsta/högsta tredjedelen per egenskap, test klustrat per kalendermånad (affärer samma månad är beroende), Holm-korrigering över alla egenskaper och krav på samma riktning i båda halvorna av tiden. Bara `SAMBAND` klarar allt det – och även det är små effekter (några procentenheter) som kan försvinna ut-ur-urvalet. `GET /api/memory/similar/{id}` visar hur det gick de 100 gånger charten liknade dagens läge; köpnotisen får en historikrad **bara** när intervallet tydligt ligger över eller under strategins normala träffprocent, annars tystnad. Heikin Ashi testas som vilken egenskap som helst och får ingen särbehandling.
- **Målräknare:** under Framåttest visas vad 20 000 kr/vecka skulle kräva (kapital = mål ÷ uppmätt veckosnitt efter kostnader, med osäkerhetsintervall). Med nuvarande mätta resultat (≈ +95 kr/vecka på 100 000 kr sedan 2016) skulle det kräva ca 21 milj kr – målet är ett räkneexempel, aldrig en prognos, och får inte driva upp risken.
- **Städning:** databasen rensas dagligen på gamla analyser, notislogg, chatt och händelser (`db.prune`).
- **Ärlig bevisnivå:** se `AUDIT.md` (granskningen), `RESEARCH.md` §18 (överskott mot slumpköp, walk-forward) och §18e (hur mycket av kontoresultatet som är tur i turordningen). Kort: ingen fördel är bevisad i aktier, enda spår är månadsskifte på index; inga automatiska ordrar.
- **Verktyg:** `python tools/walkforward.py` återskapar walk-forward-tabellerna; `tools/regime_check.py` (regimfilter, §18h), `tools/overnight_check.py` (natt mot dag, §18j) och `tools/e2e/smoke.js` (Playwright-röktest).

## Dagens bästa affärer (`/api/deals`, överst på Översikt)
En enda lista som både skärmen och köpnotiserna bygger på (`analyst/deals.py`; `monitor.check_strategy_signals` använder samma `candidates()`), så de kan aldrig säga olika saker. Urval: tillgångens egen validerade strategi ger köpläge, du har ingen öppen position i den, **marknaden/certifikatet är öppet och kursen färsk** (`hours.tradable`), och riskreglerna klarar det (max positioner, total risk, korrelation, dagsgräns – ackumulerat i prioritetsordning). Topp 3 visas med BULL-produkt, insats, mål och stop i kronor, vinst:risk, max 7 dagar, hur lång tid det brukar ta, en ärlig rad om bevisläget (fördel mot slumpköp bekräftad eller ej) och – bara när minnet har tydlig historik – en rad om liknande lägen. Marknaden stängd: ”köpläge finns men väntar på öppning” (notisen kommer när det går att handla). Inget läge: ”avvakta”. Stor händelse nära (blackout): inga nya köp. ”Jag köpte” öppnar registreringen; appen lägger aldrig order. Mobiloptimerad (kort per affär, stora knappar).

### Vilken BULL är bäst? (`/api/bulls/{id}`, knappen ”Vilken BULL?” på varje affärskort)
Du skriver själv in de certifikat du överväger (namn, hävstång, köpkurs/ask och säljkurs/bid precis som på Avanza); appen hämtar aldrig produktdata därifrån. `analyst/bullrank.py` räknar varje produkt mot dagens plan (ingång/stop/mål): vinst vid mål och förlust vid stop **efter spread**, vinst:risk och hur stor del av målvinsten spreaden äter. Produkter som bryter mot dina regler (maxhävstång, förlust vid stop, normal dagsrörelse) eller där spreaden äter mer än en tredjedel av vinsten rankas aldrig högst; bland resten vinner bäst vinst:risk, sedan närmast din rekommenderade hävstång. Spreaden ändras under dagen och är mycket bredare när marknaden är stängd – uppdatera kurserna precis innan du handlar (gamla kurser flaggas).

### Låst framåttest och rättvisa siffror (2027-01-01)
- **Låst test 4 januari – 6 april 2027:** regler och gräns står i `static_data/forward_lock.json`. `forward.rules_fingerprint()` jämförs med låset; ändrade regler ger domen OGILTIGT (och ett rött pytest). Ändra inte strategier, kostnader, urval eller räknemotor under testet.
- **Bara månadsskiftet på Nasdaq** (`strategies.LIVE_OFF`): ungefär ett köpläge i månaden.
- **Rättvis mätning:** `analyst/fair.py` + `static_data/fair.json`, räknas om med `PYTHONPATH=. python3 tools/fair_evidence.py`. Se RESEARCH.md §20.
- **Alltid jämfört med att äga Nasdaq 100** utan hävstång (`forward.nasdaq_hold`).

### Nasdaq i fokus och ”Välj ändå”
- **Strategitabellen saknade kärntillgångarna** (Nasdaq 100, S&P 500, guld, silver) – tabellen byggdes på universet av 217 tillgångar, så de gav aldrig strategisignaler. De fyra är nu körda med samma pipeline och inlagda: Nasdaq 100 och S&P 500 validerade (klassens strategier: Bollinger-studs och månadsskifte), guld och silver ej validerade (inga signaler). Nasdaq 100 + Nasdaq Composite går först när flera lägen konkurrerar om samma risk (`deals.FOCUS`); de är starkt korrelerade, så riskreglerna släpper normalt bara igenom en av dem åt gången. Kontrollera på Avanza vilket index BULL NASDAQ följer (sannolikt Nasdaq 100).
- **Månadsskiftes-notis före stängning:** på USA:s sista handelsdag i månaden (`deals.us_last_trading_day`, med långfredag/Memorial Day m.fl.) skickar `monitor.check_month_turn` köpnotisen kl 15:30–15:55 New York-tid (ca 20–30 min före stängning, kl ca 21:30–21:55 svensk tid) med produkt, insats, stop och mål räknade på aktuell kurs och senaste avslutade stapelns ATR (`strategies.plan_now`). Då kan du köpa samma dag nära signalpriset i stället för nästa dags öppning (ca 0,3 % dyrare i historiken). Samma dedupe-nyckel som efterhandssignalen ⇒ ingen dubbelnotis; ingen notis om certifikaten är stängda (t.ex. 31 dec = svensk helgdag, då visas en varning på fokuskortet), om du redan äger tillgången eller om riskreglerna säger nej. Ingen automatik.
- **Säkerhetskopia in och ut (gratis Render):** `GET /api/export` laddar ner allt du skapat (affärer, positioner, inställningar, händelser, loggbok, lärdomar, BULL-produkter; historikraderna räknas om med backfill). `POST /api/import` (knappen "Läs in säkerhetskopia" under Notiser) fyller på efter en omstart utan att skriva över befintligt (inställningar ersätts) – händelserna följer med så redan skickade notiser inte skickas igen. Okända tabeller/kolumner ignoreras.
- **Minne (gratis-Render kraschade med "Ran out of memory, över 512 MB"):** affärslistan per profil är 45–65 MB; cachen höll alla fyra profiler (~200 MB). `forward._hstore` behåller nu bara aktiv profil + senast räknade andra. Beviskortet (`evidence_report`) räknades varje timme och två samtidiga anrop kostade ~110 MB var – nu 4-timmarshink och ett lås (en beräkning åt gången). `server.trim_memory()` (gc + `malloc_trim`) efter tunga steg, `M_ARENA_MAX=2`. Mätt med riktig databas: topp 351 → 268 MB. Notiserna: rubriken står inte två gånger (`notify.strip_title`), engelska koder (proposal_stop m.fl.) har svenska rubriker, texterna är kortare.
- **Kallstart 3–4× mindre CPU:** backtesten (`analysis.backtest`) frågar bara hela analysen på barer som *kan* bli ENTRY (`entry_possible`: bekräftad signal, ingen nedtrend, RSI ≤ 75 – samma villkor som `evaluate`, verifierat identiskt på 30 tillgångar/498 ENTRY-barer; 3,2 s → 0,34 s per tillgång). Swing-pivoterna (`strategies.pivots_*`) och hävstångsberäkningen i `forward._simulate` är vektoriserade (bit-identiskt facit; `forward.trades` 19 s → 10 s). `job_forward` räknar först aktiv profil och väntar 5 min innan profiljämförelse/bevisrapporter. `sys.setswitchinterval(0,0005)` (miljövariabel `ANALYST_SWITCH_INTERVAL`) – sidans trådar kommer åt Pythons lås direkt i stället för att vänta upp till 5 ms per databasanrop på en tung bakgrundstråd (emulerad strypt CPU: Översikt 19 s mot 55 s i värsta fasen).
- **Snabbhet:** tunga beräkningar blockerar aldrig sidan. `/api/profile` svarar direkt (cache, annars `pending` och sidan frågar igen var 15:e sekund medan EN bakgrundstråd räknar); uppspelningen delas mellan fönstren 365/1095/4000 dagar (räknas en gång, inte tre) och räknas om var 4:e timme i stället för varje timme; historikmatrisen i minnet (`memory._dataset`) cachas tills raderna ändras (Dagens bästa affärer 8 s → 0,3 s). Gratis Render har mycket lite CPU – efter varje omstart/ny version räknar bakgrundsjobben några minuter och sidan kan då vara trögare; en betald plan hjälper mest.
- **Efter en omstart (gratis Render):** databasen är tom och ca 100 CPU-sekunder analys ska göras innan allt är fyllt – på en svag server tog det minuter och sidan 'laddade för evigt'. Nu: (1) bakgrundsjobben (analys, uppspelning, intraday, kalender) körs i egna trådar som pausar medan någon laddar sidan (`server.bg_yield`; bevakning och kurser väntar max ~6 s, larm försenas aldrig mer), (2) analysen tar Nasdaq/fokus, dina positioner och kärntillgångarna först, sedan tillgångar med strategisignal, sedan resten (resten omanalyseras var 2:a timme i stället för varje timme), (3) den tunga uppspelningen väntar tills första analysvarvet är klart, (4) 'Fullständiga planer' på Översikt räknas först när du öppnar rutan och planerna cachas 45 s serverside, (5) indikatorerna per tillgång cachas tills stapeldatan ändras, (6) startsidan visas FÖRST – diagram, analys och chatt laddas efteråt (förut väntade Översikt på första tillgångens diagram och analys). Mätt från tom databas på en emulerad server med ca 15 % av en processor: Översikt syns efter ca 3 s och affärsrutan efter 5–7 s (förut över 180 s). OS-prioritet (nice) används medvetet INTE – en nedprioriterad tråd som håller Pythons GIL stoppar annars alla förfrågningar.
- `/api/focus` + kortet överst på Översikt: läge nu, BULL öppen/stängd, nästa kända signaldag (månadsskifte = sista handelsdagen i månaden) och historik per strategi (in-sample, före spread).
- **Välj ändå:** en produkt som bryter mot dina regler kan väljas efter varning och bekräftelse. Valet loggas (`POST /api/bulls/override` → händelse + lärdom av typen *avvikelse*), insatsen sänks så att förlusten i kronor blir densamma som i planen, och minnet kan senare jämföra utfallet. Inget köps av appen.
- Bollplanket (analys, liknande lägen, historikrad) använder bara backfill för *aktiv profil*.
- **Loggbok (automatisk):** `monitor.check_strategy_signals` loggar varje signal när den uppstår – även de som väntar på öppning eller blockeras av riskregel – med ingång/stop/mål låsta vid signalen (`INSERT OR IGNORE`, ändras aldrig) och status (`pushad` nedgraderas aldrig). `memory.resolve_open` avgör dem mot dagsstaplarna. `GET /api/memory/log?asset_id=nasdaq-100` ger signaler, status, utfall (underliggande och x3/x5) och dina egna köp (kopplas när du registrerat köpet inom hållningstiden). Allt loggas av systemet självt; du behöver bara registrera dina köp. Appen lägger aldrig order.

### Efterhandsanalys i Framåttestet (`/api/forward/autopsy`, `analyst/autopsy.py`)
Varje köpläge i testfönstret (3 veckor) analyseras automatiskt: **samma signal testad med olika köp** – tre ingångar (signaldagens stängning, nästa dags öppning, dagen efter) × fem utgångar (systemets plan, tajtare, bredare, bara tid 3 d / 7 d), med utfall på tillgången och i x1/x3/x5/x10 (före spread) – och en faktabaserad beskrivning av **vad charten gjorde**: bästa/sämsta punkt i ATR och vilken dag, öppningsgap, om dagsrörelserna var oroligare/lugnare än normalt, om S&P 500 rörde sig åt samma håll (följde marknaden/egen väg) och vilka chartegenskaper som var ovanliga vid signalen jämfört med tillgångens egen historik (inga framtidsdata). Allt är märkt OBSERVERAT och är beskrivning, inte orsaksbevis. Med få oberoende signaldagar utser tabellen ingen bästa variant (`enough=False`): den visar bara hur känslig affären är för hur man köper. Lärdomen som sparas i minnet när en loggad signal avgörs får samma faktabeskrivning.
Rättat samtidigt: `/api/forward` gav 500 när en affär i fönstret fortfarande var öppen (numpy-heltal i svaret) – drabbade Framåttest-fliken så fort första signalen kom.

### Utförandelabbet (`/api/execlab`, `analyst/execlab.py`, överst i Framåttest)
Samma signal, **400 sätt att köpa och gå ur** (5 ingångar × 4 stop × 5 mål × 4 hålltider), vektoriserat på hela historiken (Nasdaq 100 sedan 1986, Nasdaq Composite och S&P 500 sedan 1970-talet; strategier: månadsskifte och Bollinger-studs; gapmedvetet, kostnader och finansiering inräknade, X1/X3/X5/X10). Beslut tas **bara** på walk-forward: varje år väljs bästa sättet på tidigare år och testas på det året mot standardplanen på exakt samma signaler, med månadsklustrad bootstrap; ändring rekommenderas bara om förbättringen är positiv med intervall över noll och har samma tecken i båda halvorna av tiden. Ingångarna jämförs parvis mot signaldagens stängning, vilket mäter vad det kostar att i praktiken köpa nästa dag. Resultat idag: behåll standardplanen; månadsskifte kan köpas samma dag före stängning (datumet är känt), nästa dags öppning kostar ca 0,26 % per affär i X5; väntande order och bekräftelse är sämre. Ingen variant bevisad bättre än standardplanen. Före spread i certifikatet.

## Time Machine, Radar och trader-skills

Byggt efter en genomgång av [day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill) (MIT, Jake Schincariol). De elva skillsen ligger oförändrade i `.claude/skills/trader-*` (licens i varje mapp) och går att köra i Claude Code: `/trader-scanner`, `/trader-news`, `/trader-entry`, `/trader-exit`, `/trader-timemachine`, `/trader-risk`, `/trader-budget`, `/trader-broker`, `/trader-alerts`, `/trader-analyst`, `/trader-pelosi`.

- **Time Machine** (`analyst/timemachine.py`): spelar upp en plan 10 000 gånger på tillgångens egna dagar med samma stop-, mål- och kostnadsregler som framåttestet, och jämför med strategins riktiga signaler. Kontroll på 3 047 gamla signaler: förutsagt mål först 5,9 % mot verkliga 7,9 %, stop först 16,2 % mot 18,3 %.
- **Radar** (`analyst/radar.py`, `scripts/radar_refresh.py`): USA-skanning, affärer i representanthuset och kvartalsrapporter byggs en gång per dygn av `.github/workflows/intraday.yml`. Rapportdatum är uppskattade. Mönstren i skanningen är testade med `tools/setup_study.py` och gav ingen användbar fördel, därför är listan aldrig en köpsignal.
- **Rapportvarning** visas på affärsrutan och i köpnotisen när en rapport kan komma medan affären är öppen.
- Appen lägger fortfarande aldrig några order. `trader-broker` är en fristående skill som kräver en egen Alpaca-koppling och ett skrivet "yes".

## Nasdaq i fokus

- **Fokusläge** (`deals.focus_mode`, standard `nasdaq`): bara Nasdaq 100 och Nasdaq Composite ger köplägen och köpnotiser. Andra tillgångar loggas fortfarande så att lärandet fortsätter, och larm om egna positioner skickas alltid. Byt under fliken Nasdaq. Uppspelning 10 år, x5 på 5 000 kr: Nasdaq +70 kr per affär (95 %: −32 till +179, 276 affärer), allt annat +73 kr.
- **Nasdaq-dagen** (`analyst/nasdaqday.py`): videons Time Machine-teknik på Nasdaq 100-terminens sparade 5-minutersstaplar. Varje uppspelning drar gamla staplar från samma tid på dagen (±2), 10 000 gånger, utan inbyggd riktning. Facit räknas på riktiga dagar, med dagen själv borttagen. Bara förståelse, aldrig köpsignal.
