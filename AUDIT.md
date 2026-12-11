# Granskning av hela systemet (natten 10–11 december)

Natten 10–11 december: fyra oberoende huvudgenomgångar (säkerhet, robusthet/dataintegritet, backtest-/strategikorrekthet, gränssnitt), därefter nio regressions-/specialgranskningsomgångar (mutationstest av testsviten, kaos-/felsimulering, säkerhet omgång 2 och slutlig, prestanda på 512 MB/0,5 CPU, ärlighetsgranskning av alla siffror och formuleringar, förhandsobduktion av hela handelsflödet). Omgångarna 3–9 hittade upprepade gånger fel i mina egna rättningar; de är rättade och har fått tester. Allt hittat har verifierats med skript eller test innan det rättades. Detaljrapporterna ligger i RESEARCH.md §17–§18 och i testerna (`tests/test_audit_fixes.py`, `tests/test_money_guards.py`, `tests/test_stats.py`).

## 1. Det viktigaste (läs detta)

1. **Matematiken säger: det finns ingen bevisad fördel i aktiesignalerna.** När man mäter mot slumpköp (samma tillgång, samma stop/mål/tid, samma år) är överskottet för Aktier/Studs −0,04 % per affär (intervall −0,77…+0,69). Det som såg ut som "bevisat" var marknadens uppgång plus överlevnadsbias (dagens storbolag). Enda gruppen med spår av verklig fördel: **Månadsskifte på index** (+0,21 % per affär, p 0,048–0,049, okorrigerat för att fyra grupper testats, med korrekt t-fördelning, intervall −0,04…+0,45 % ⇒ "svag indikation"; efter 2013 halverad till ca +0,14 %). Se RESEARCH §18.
2. **Kontoresultatet var för snällt på tre sätt (rättat):** tillgångsurvalet tittade på framtiden, courtage saknades och beviskortet testade mot noll i stället för mot slump. Ärlig uppspelning 2016→ med courtage 0,069 % (minst 1 kr): **ca +40 % på 10,9 år (ca +3,2 %/år på kapitalet vid 1 % risk), max nedgång ca −23 %, Sharpe ca 0,56–0,59** (siffran räknas live och driver med datauppdateringar; en omkörning senare gav +43 %). Med minimicourtage 39 kr per sida faller det till ca +9 tkr av 100 tkr kapital: *små insatser med fast minimicourtage är förlustaffärer i förväg.* Turordningskontroll (24 körningar med slumpad prioritet vid platsbrist): mitten ca +24…+28 %, spann ca +10…+40 %, alltid plus (historiskt spann, ingen prognos); systemets egen prioritering (ca +40 %) ligger i övre kanten och kan vara verklig fördel eller tur. RESEARCH §18e.
3. **Dagshandel på intraday-data går inte att bedöma** (bara 48 dagar data). Veckohandel via tvärsnittseffekter (reversal/momentum) har krympt till 0,05–0,13 % per vecka, under spread och courtage.
4. **Deflated Sharpe (ny metod):** efter avdrag för att 22 strategier prövats är sannolikheten att kontots veckovinst är > 0 bara ca 8 % på 3 år (70 % utan avdrag). Resultatet går alltså inte att skilja från tur ännu (RESEARCH §18k). Det är skälet till att appen ska användas med små insatser, övningsläge och uppföljning tills Framåttest har fler veckor.
5. Appen lägger aldrig ordrar och visar inte påhittad data. Det är fortfarande sant och verifierat.

## 2. Vad som är bra

- Inga automatiska ordrar, ingen påhittad data, tydlig separation riktigt/paper (verifierat).
- Signal- och utgångsmatematiken är fri från framåtblick (engångskörning av granskningsskript som inte ligger i repot; kärnan finns kvar som tester: `test_no_lookahead`, `test_no_strategy_looks_into_the_future`): trunkeringstest 9 tillgångar × 25 skärpunkter × 22 strategier ger identiska signaler; vektoriserade utgångar och den enskilda simuleringen stämmer i 300/300 affärer; produktavkastning matchar en oberoende dagssimulering (max diff 1e-15).
- Gap över stop fylls på öppningen (ärligt), stop före mål samma dag.
- Autentisering: token + cookie (httponly, strict), CSRF-header, Origin-kontroll, host-kontroll, brute-force-spärr, inga SQL-injektioner (parametriserad SQL), ingen `eval`/pickle, CSP utan inline-script, DB-lås och WAL.
- Dataskydd: konsistenta dagsstaplar, kapar historik före glapp, filtrerar bort orimliga stapelvärden, dubblettskydd per dag.
- Statistikmodulen (`stats.py`) är matematiskt korrekt: Holm, BH, Wilson, Deflated Sharpe, blockbootstrap, klusterrobust p, Monte Carlo av veckor.
- 273 automatiska tester.

## 3. Vad som var dåligt / kryphål, och vad som är rättat

| Område | Fynd | Status |
|---|---|---|
| Backtest | Tillgångsfilter "validerad" såg hela historiken (framtidsläckage) | **Rättat**: kvalificering först efter egna tidigare affärer (testad). Resultat +69 % → +45 % |
| Backtest | Courtage saknades i alla simuleringar | **Rättat** i uppspelningen + kostnadskänslighetstabell. Övriga labb (lab/leverlab/history) har fortfarande bara spread/finansiering |
| Bevis | Test mot noll ⇒ slumpköp "klarar" också. Permutationstest hade p-golv som gjorde Holm omöjlig | **Rättat**: överskott mot matchad kontroll, klusterrobust p utan golv |
| Bevis | "+0,89 % per affär" var månadsviktat (3–5× för stort) | **Rättat**: poolat överskott visas |
| Signal | Köpsignal på pågående dagsstapel (repaint), signalcache fryste dagen | **Rättat**, åldersgräns 6 dagar |
| Signal | 46 % av giltiga köpsignaler blockerades tyst av insatsavrundning | **Rättat** (avrunda nedåt, exponeringstak) |
| Notiser | En enda felpunkt: kraschar en kontroll tystnar alla (inkl. STOP-larm) | **Rättat**: isolerade kontroller, kritiska larm först, utan timtak, 8 försök |
| Notiser | Positionstips skapade ny notis varje kurstick; paper larmade som riktigt | **Rättat** |
| Data | Cachad inaktuell kurs visades som "MARKNAD STÄNGD" | **Rättat** (INAKTUELL – N d gammal) |
| Data | Dubbletter av dagsstaplar vid källbyte; orimliga staplar sparades | **Rättat** + städning av befintliga dubbletter |
| Data | En trasig symbol satte hela Yahoo i väntläge | **Rättat**: symbolpaus |
| Data | NaN i API-svar ger ogiltig JSON | **Rättat** |
| Affärer | Registrering icke-atomär; sälj före köp gav fantomvinst; ingen ångra | **Rättat**: transaktion, tidslinjekontroll, "Ta bort felregistrerad affär" |
| Affärer | NaN/Infinity/negativa tal i POST korrumperade databasen | **Rättat** (middleware + validering) |
| Säkerhet | Brute force kringgick via falsk X-Forwarded-For; minnestillväxt | **Rättat** |
| Säkerhet | Default-allow utanför /api; saknade headers på tidiga svar; obegränsade strängar/tillgångar; chat utan gräns; `.token` med fel rättigheter | **Rättat** |
| Drift | Inga larm om hängande jobb; healthz alltid "ok" | **Rättat**: jobbvakt + 503 om bevakningen stannat + banner i UI |
| Drift | Ingen backup; gratis Render glömmer disk | **Delvis**: Ladda ner säkerhetskopia, varning om disk inte är monterad. **Åtgärd för dig: persistent disk** |
| Drift | Databasen växte obegränsat | **Rättat**: daglig städning |
| UI | Mobil/surfplatta bruten; klippt panel; dubbelklick gav dubbla affärer; tysta fel; köpräknare ignorerade riskregler; BEVAKA visade köpplan; riskregler ej nåbara | **Rättat** (verifierat med Playwright 375/414/768/1366) |
| UI | Månadsskifte fel dag för NZ/AU-index (0 av 180 träffar) | **Rättat**: börsens lokala dag |
| Statistik | Veckostatistik torsdag–onsdag; pågående veckans affärer lades i sista färdiga veckan | **Rättat** (måndag–söndag, pågående vecka räknas först när den är klar) |
| Regression (egen granskning av nattens ändringar) | `/api/buy/queue` gav alltid tom lista (FastAPI-`Query`-defaults vid direktanrop) ⇒ köpräknaren ignorerade riskreglerna | **Rättat + test** |
| Regression | Kritiskt STOP-larm gavs upp efter 8 försök (~4 min kanalavbrott) och kom aldrig fram | **Rättat**: växande paus (max 10 min), aldrig upp inom 12 h; test |
| Regression | Dagsstaplar för kaffe/kakao/bomull (5–11 %) kastades för att avräkningskursen ligger utanför dagens spann | **Rättat**: spannet vidgas, bara >5 % kastas |
| Regression | Cache-thrash: värmejobbet slängde sina egna poster, tunga svar i förfrågan | **Rättat** (rensa gamla timmar, större tak, 15 min svarscache) |
| Statistik | Klusterrobust p för generöst vid få kluster (11 % falska positiva vid 3 kluster); "indikation" trots intervall över noll | **Rättat**: Student-t med k−1 frihetsgrader; domen "svag indikation" när intervallet korsar noll |
| Övrigt | Månadsskifte missades efter sommartidsskifte+helg; radera enda affär lämnade förslaget som VERKLIG; symbolpaus per tidsram; senaste produktkurs prunades; falsk "nätverksfel"-banner vid renderfel | **Rättat** (alla med test) |
| Pengar (oberoende penge-granskning, 15 fynd, alla reproducerade) | Mini-future räknades som x1 ⇒ riskgrindarna släppte igenom x20-produkt | **Rättat**: hävstång härleds ur finansieringsnivån (köp + paper) |
| Pengar | BEAR-produkt med köpplan gav omvända MÅL/STOP-larm | **Rättat**: kombinationen avvisas |
| Pengar | Stoppalarm uteblev tyst när kursen saknades/var gammal; position utan plan fick inga larm | **Rättat**: egna push-larm "kan inte följa stop" och "ingen plan/stop" |
| Pengar | MÅL NÅTT/TID UT kunde försvinna för alltid efter 4 min kanalavbrott | **Rättat**: inga larm ges upp inom 12 h (växande paus) |
| Pengar | Fantomvinst +500 kr vid radering av felregistrerat köp (olika sortering i beräkning och kontroll) | **Rättat**: samma ordning (köp före sälj vid samma minut), test |
| Pengar | Två öppna positioner i samma produkt efter radering; negativ/orimlig hävstång accepterades; paper-stängning med negativt antal | **Rättat** |
| Pengar | Öppen risk räknades mot planens entry i stället för faktisk ingång (−42 % för låg) | **Rättat** |
| Pengar | Köp-push och grindar tillät dubbel position i samma tillgång; dubbla pushar per händelse | **Rättat** |
| Pengar | Insatsen räknade inte courtage och (i uppspelningen) inte spread i förlusten vid stop | **Rättat**; köpkortet visar nu att förlusten kan bli ca 50 % större med hävstång (dagligt ombalanserade certifikat slits av svängningar: 40–46 % av stopp förlorar mer än antaget, p95 ≈ +46 %) |
| UI/logik | Beredskapslistan och kom-igång-listan krävde pappersaffärer som inte går att skapa i appen (kunde aldrig bli gröna) | **Rättat**: ersatta av Framåttest-affärer och beviskortet; "registrera första affär" |
| Stoppalarm | En felaktig kurs (±20 % på en dag) kunde få dig att sälja i panik | **Rättat**: larmet går ändå men med uppmaning att kontrollera kursen |
| Säkerhet (omgång 2, pentest) | Främling kunde låsa ägarens inloggning (40 felaktiga token → 429 även för rätt token); `since=abc` gav 500; råa Python-fel i svar; XFF styrbar lokalt; logout-kaka med andra attribut | **Rättat**: rätt token släpps alltid in, ogiltig indata ger 400, XFF används bara i publikt läge. Inga kritiska/höga fynd; default-deny, CSRF, CSP, SQL-parametrar, SSRF-citering och ReDoS höll. Kvar (info): `csv`-källa i config kan läsa filer/URL (ej nåbar via API), Actions pinnade till major-tagg, beroenden utan hash |
| Research | Regimfilter (200-dagarssnitt, volatilitet) såg ut att ge +0,2…+0,5 %/affär | **Avfärdat**: artefakt av omatchad kontroll; med regimmatchad kontroll 0 av 834 test klarar Holm (RESEARCH §18h) |
| Research | Nattdrift (köp stängning, sälj öppning) är statistiskt tydlig (+0,03…0,06 %/natt, p < 0,001) | **Ingen strategi**: under en tiondel av spreaden i en produkt (RESEARCH §18j) |
| Matematik | Snitt per vecka visades utan osäkerhet | **Tillagt**: 95 %-intervall (blockbootstrap) i uppspelningen; på 3 år −89…+232 kr/vecka ⇒ går inte att skilja från noll (RESEARCH §18i) |
| Data | Redan lagrade felaktiga staplar (309 st, bl.a. felaktig splitjustering hos Yahoo: o=h=l=8,05 men c=24,1) rensades aldrig och användes i backtest/framåttest | **Rättat**: engångsrensning vid start + `_store` raderar lagrad rad som underkänns; strategitabellen regenererad (3 tillgångar ändrade, klassbevisen i praktiken oförändrade) |
| Data | Öppningskursen validerades inte (o=0 gav −100 % i stop-simuleringen); spikar i hög/låg (l<50 % eller h>200 % av stängning) släpptes igenom och blåste upp ATR | **Rättat**: o ≤ 0 → stängning, o kläms in i spannet; orimligt spann kastas |
| Data | Aktiesplit kunde ge falskt "STOP NÅDD – Sälj nu" (stop/mål är absoluta priser, historiken justeras) | **Delvis rättat**: larmet går men med varning "möjlig split/felkurs – kontrollera" när stop ligger >30 % över (eller mål >30 % under) gårdagens kurs. Ingen automatisk split-hämtning |
| Data | Köpsignal på dagsstapel hämtad före stängning; fel `prev_close`/dagsförändring efter stängning; dubbel köppush när Yahoo stämplar om sista stapeln (ASX/NZX); 5m-livestämplar sparades för alltid; delade cacher utan lås | **Rättat** (signalen väntar tills stapeln hämtats efter stängning; dedupe per handelsdag; lås och `pop`) |
| Testkvalitet | Mutationsgranskning (engångskörning, skriptet ingår inte i repot): av 49 avsiktliga fel i pengakritisk kod fångades bara 22 av testsviten (grindar för max förlust/öppen risk/exponering, öppen risk med hävstång, stop/mål på exakt nivå, stoppalarm på cachad kurs, kritiska larm mot timtak, replay-avgifter/-spärrar, cluster_p, sane_rows) | **Rättat**: nya tester (`tests/test_money_guards.py`) låser varje överlevande mutant; sviten har nu 254 tester (39 i `test_money_guards.py`) |
| UI | Tabellen "Intradag – Nasdaq" visade kommatecken (saknad `.join`); tomma lägen drog slutsatser av noll data ("efterhandsval inte bättre", "tilliten ligger i grupperna"); flikraden klipptes på mobil; periodväljaren stack ut; Lärlabb visade −135 % per affär; fältnamn på engelska i felmeddelande | **Rättat** |
| Formulering | "KÖP NU" / "Sälj nu" kunde läsas som råd; modalen "Registrera köp hos Avanza" kunde läsas som att appen köper; pris-enhet oklar | **Rättat**: "KÖPLÄGE", "Din plan säger: sälj", "Registrera ett köp du gjort hos Avanza", prisfältet förklarar att det är produktens kurs |
| Stoppbevakning (kaostest) | Om databasen inte kan skrivas (full disk, låst) uteblev STOPP-larmet tyst och /healthz svarade ändå 200 | **Rättat**: larm skickas direkt som reserv; bevakningsjobb som kraschar 3 varv i rad räknas som stoppat (/healthz 503) |
| Stoppbevakning | Gammal men "pålitlig" kurs (FÖRSENAD) gav ingen "blind"-varning; NaN/−5/1e300/1e12 från Yahoo användes som kurs (falskt MÅL/STOP, eller tyst); ogiltig kurs fick färsk tidsstämpel | **Rättat**: kurs godtas bara om ändlig, > 0 och inom ×0,4…×2,5 av senaste stängning; tidsstämpel följer kursens källa; stop_blind även vid gammal kurs |
| Notiser | Larm som inte kom fram inom 12 h (ntfy nere) försvann för alltid; MÅL NÅTT/TID UT skapas bara en gång; klockhopp bakåt fördröjde STOPP-larm 2 h | **Rättat**: stop/mål/tid ut ges inte upp förrän efter 3 dygn; backoff ignorerar negativ tid |
| Stoppbevakning | Riktig position som inte kunde beräknas gav bara en medium-händelse utan push; timeout för EN symbol pausade hela Yahoo | **Rättat**: push (high) "kan inte bevaka stop"; fel räknas per symbol |
| Indata | `hold_days=-5` gav falskt "TID UT"; plan med ogiltigt mål 2, kurs i framtiden, obegränsad strategi-sträng | **Rättat** (validering) |
| Drift | Skadad databas upptäcktes inte vid start | **Rättat**: `quick_check` + varning. **Kvar**: (dubbeltryck på samma affär avvisas numera) inget lås mot två samtidiga instanser lokalt, trasig/tom disk på Render återskapar tom databas (varning finns) |
| Regression (omgång 3) | Min egen kurs-sanering kunde göra appen blind vid en verklig krasch >60 % (gårdagens kurs märkt LIVE, inget larm); reservutskicket upprepades varje 30 s; nätfel pausade symbolen upp till 6 h; många försenade STOP-larm skickades på en gång utan ålder | **Rättat** (andra gången jag rättar min egen rättning: ny sanering ×0,1…×10, ingen trovärdig kurs ⇒ "kan inte följa stop"-varning i stället för gammal kurs; reservlarm högst 1 ggr/h; nätfel pausar ≤ 2 min; bara senaste försenade larm per position skickas med "larm från HH:MM – kontrollera nuvarande kurs") |
| Regression (omgång 4) | Verklig krasch >90 % / omvänd split gav bara ett "blind"-larm (högt, tystas nattetid, dedupe per dag); nätfel flaggade aldrig Yahoo; misslyckat reservutskick spärrade nästa försök | **Rättat**: kurs under stop men orimlig ⇒ kritiskt larm "STOP? … kontrollera" (dedupe per timme); nätfel i eget 5-minutersfönster; spärr bara efter lyckat utskick |
| Regression (omgång 5) | Mitt eget "STOP?"-larm gick varje timme även när marknaden var stängd/kursen gammal, och slog falskt på pence/pund-skalfel; nätfel-räknaren rensades inte vid återhämtning; reservutskick kunde blockera bevakningen vid varje varv | **Rättat**: STOP? kräver öppen marknad, färsk kurs (≤30 min) och ingen skalfelsmönster (×0,01/×0,001/×100/×1000), högst en gång per dag; lyckad hämtning rensar nätfelsfönstret; reservutskick högst en gång per minut |
| Dubbeltryck vid registrering | Två tryck på "Registrera" skapade två lika affärer (fel antal/PnL) | **Rättat**: identisk affär (samma antal, kurs, ±90 s) avvisas; `allow_duplicate` för avsiktliga dubbletter |
| Prestanda/resurser (mätt på 512 MB / 0,5 CPU) | Uppspelningen (8–60 CPU-s) räknades om av flera trådar samtidigt vid varje timskifte (6 kopior låg kvar efter 5 min); snabbkursen läste 2 500 femminutersrader per tillgång (2,5 CPU-s per bevakningsvarv efter några veckor); bevakningsloopen kunde räkna en uppspelning själv; 5-minutersdata växte obegränsat (~50 MB/månad); `/api/history` gav 500 när det fanns affärer (numpy-heltal); globalt Yahoo-uppehåll lämnade innehavda tillgångar på gammal kurs; start körde dedupe två gånger; ntfy-timeout 15 s | **Rättat**: single-flight + visa gammal version medan en tråd räknar om, bevakningen räknar aldrig själv; snabbkurs läser 5 rader; 5-/15-min äldre än 120 dagar rensas (dagsdata aldrig); `int()` i historiken; innehavda tillgångar får ett försök var 45 s trots uppehåll; dedupe en gång; ntfy-timeout 6 s; 6 index; `MALLOC_ARENA_MAX=2`. Uppmätt: bevakningsloopen aldrig minuter sen (stop upptäckt på 6–48 s) |
| Regression (omgång 6) | Min egen spärr-sparning kunde krascha riskläsningen vid skrivfel, skärptes inte när förlusten växte och skrev för historiskt `now`; dubbeltryckgrinden hade ingen bekräftelse i appen; BEAR-kontrollen kringgicks när appen skickade namn + riktning 1; 5-minuters-försöket för innehavd tillgång åts upp av dagsdata-försöket | **Rättat**: skrivfel ⇒ spärr räknas ändå på levande siffror, posten skärps, sparas bara i verklig tid; appen frågar "registrera ändå?"; produktens riktning gäller (BEAR om något säger BEAR); försök per tidsram; pushtitel KÖPLÄGE |
| Slutgranskning (omgång 7, regression + säkerhet) | Spärren sparades först vid nästa läsning (en förlustaffär kunde raderas före dess); felaktig cookie räknades men spärrades aldrig; fel typ i JSON (t.ex. lista i stället för text) gav 500; `limit=-1` på händelser = obegränsat; stora kroppar lästes före storlekskontroll; `mode` på riskgrinden ovaliderad | **Rättat**: spärren sparas vid registrering/radering; cookie-spärr (30/10 min); `_wrap` fångar TypeError (400); `limit` 1–300; Content-Length kontrolleras först; `mode` begränsad till paper/real. Auth täcker alla rutter (varje rutt anropad utan inloggning = 401), ingen SQL-injektion, ingen sökvägsgenomgång, XSS-sänkor escapade |
| Förhandsobduktion av handelsflödet (hela köp→bevakning→larm simulerat) | (1) Inget stoppstopp-larm om kursflödet dog över natten (sessionstider i cachen gamla ⇒ "marknad stängd"); (2) `/api/stats?mode=real` gav 400 efter första avslutade köpläges-positionen (`rr_net` saknades); (3) positionskortet visade kursen utan färskhetsetikett; (4) stop/mål som bara rörts mellan två kontroller (nedtid, snabb svängning) gav inget larm; (5) stop- och blind-larm tystnade resten av dygnet; (6) tilläggsköp med ny plan ignorerade den tyst; (7) tilläggsköp kringgick exponerings-/riskgränser; (8) trendvarning "förutsättningarna har försvagats" på strategipositioner; (9) tid ut räknades i kalenderdagar i kortet; (13) rubriken dubblerades i pushen | **Rättat alla utom stop-höjning**: >10 h gammal cachad kurs en vardag ⇒ "kan inte följa stop"; `rr_net` valfri; färskhetsbricka på kortet; 5-minutersstaplarna sedan köpet kontrolleras mot stop/mål ("STOP NÅDD (intradag)"); stop-larm igen för varje ytterligare 3 % nedåt, blind-larm var 6:e timme; varning vid tilläggsköp om ignorerad plan/total exponering/öppen risk/positionsrisk; strategipositioner får ingen trendvarning; handelsdagar i kortet; push utan dubbel rubrik. **Kända begränsningar**: intradag-larmet ignorerar staplar >15 % från nuvarande kurs (en riktig krasch som sedan återhämtat sig >15 % under nedtid larmar därför inte i efterhand; vanliga stop-larmet gäller när bevakningen kör); **Kvar**: ingen funktion för att flytta stop på en öppen position (sätt trailing-stop hos Avanza själv), sälj registrerat med underliggandes kurs i stället för produktens avvisas inte, risk efter vinstrally i dagligt ombalanserad produkt underskattas lätt |
| Regression (omgång 8) | Mina nya intradag-larm kunde bränna det enda målet-larmet (delad nyckel), larma på datafel-staplar (−48 % på 5 min) och räkna stapeln som innehåller köpet; "död källa" kunde larma var 6:e timme under helgdagar | **Rättat**: egen nyckel per dag, staplar >15 % från nuvarande kurs ignoreras, bara staplar som startar efter köpet, "död källa" högst en gång per dygn och inte efter >5 dygn (långhelg) eller måndag före 07 UTC, stop-trappan max 4 larm, "död källa" larmar upp till 14 dygn, formuleringen "kontrollera hos Avanza om stoppet utlöstes" |
| Deflated Sharpe (ny matematisk metod på kontot) | Veckosnittet såg positivt ut men urvalet av 22 strategier ingick inte i bedömningen | **Inlagt**: DSR i Framåttest. 3 år: 70 % sannolikhet att sann vinst > 0 utan avdrag, **8 % efter avdrag för 22 prövade strategier** ⇒ går inte att skilja från tur (RESEARCH §18k) |

## 4. Vad som kan gå fel (riskbild)

1. **Edge försvinner.** Överskottet är litet och avtagande (aktier/Djup dipp +0,41 % före 2008 → +0,13 % efter 2020). Kontrollera framåt: Framåttestet är rätt väg.
2. **Kostnader äter vinsten.** Spread 0,3 % + finansiering + courtage mot ett överskott på ~0,1–0,2 % per affär. Små insatser är olönsamma.
3. **Certifikatsmodellen är förenklad.** Bara dagligen ombalanserade BULL modelleras: inga knock-out/Mini Future, ingen valuta, helggapp ej inräknade i sizing. Kontrollera barriär och finansieringsnivå på just din produkt.
4. **Överlevnadsbias** i aktieuniversumet gör alla absoluta aktietal för höga.
5. **Gratis Render sover och glömmer.** Notiser skickas inte när tjänsten sover; registrerade affärer försvinner utan monterad disk.
6. **Datakällor.** Yahoo/Stooq är inofficiella och kan ändras eller strypas; råvaror har vissa dåliga staplar.
7. **Mänskligt fel.** Fel antal/pris vid registrering (nu live-summa och varning), och att köpa fast status är "väntar".
8. **Beteende efter förlustserier.** Reglerna (paus efter förluster, dagliga/veckovisa gränser) hjälper bara om de följs.

## 5. Matematiska metoder som lagts in (analyst/stats.py)

Bootstrap-intervall (block), permutationstest, **klusterrobust p-värde** (per månad), Holm och Benjamini–Hochberg, Wilson-intervall, Deflated Sharpe, Monte Carlo av veckor (4/13/26 veckor, block om 4), Kelly, autokorrelation och variance ratio, regimklassning. Verktyget `tools/walkforward.py` kör walk-forward över alla 22 strategier × 36 utgångar × 3 klasser och mäter överskott mot matchad slumpkontroll före/efter en avskärning. Se RESEARCH §17–§18.

## 6. Kvar att göra (ärlig lista)

- Lägg courtage även i lab/leverlab/montecarlo (uppspelningen och historiken har det).
- Punkt-i-tid-universum för aktier (historiska indexmedlemmar) eller redovisa alla aktietal som överskott mot kontroll.
- Faktisk knock-out/Mini Future-modell med barriär och finansieringsnivå.
- Intradagsdata är för kort (48 dagar) för att säga något om dagshandel.
- Förlustgränserna per dag/vecka betyder 0 = av (inte "inga förluster"); (radering av en förlustaffär häver numera inte dags-/veckospärren – den sparas när gränsen nåtts; höjer du gränsen släpps den).
- Förlust vid stop för dagligt ombalanserade certifikat är större än modellen (path-beroende slitage); nu bara varning, ingen exakt modell.
- Pinna GitHub Actions till commit-SHA (kunde inte slås upp härifrån). Lås exakta beroenden med lockfile.
- Kallstart: Framåttest-, Historik- och Profil-sidorna kan ta 1–2 minuter första gången efter en omstart (uppspelningen värms av ett bakgrundsjobb; mätt 55–125 s på 4 kärnor medan startjobben körs). Därefter är de snabba. Ingen pile-up längre, men sidan visar bara "laddar".
- Mark-to-market-nedgång (nu mäts nedgång vid avslut).

## 7. Det här måste du göra själv

1. Sätt `NTFY_TOPIC` på Render och prenumerera i ntfy-appen (annars inga notiser).
2. Lägg till en **persistent disk** på Render och sätt `ANALYST_DATA_DIR=/var/data`; annars försvinner registrerade affärer vid omstart. Ladda ner säkerhetskopia (Notiser) tills dess.
3. GitHub-secret `RENDER_DEPLOY_HOOK` och kontrollera att Render `autoDeploy` är på (eller kör Manual Deploy).
4. Ändra kapital under "Ändra kapital" om du vill ha rätt kronbelopp.
5. Kontrollera produktens barriär/finansieringsnivå och courtageklass på Avanza innan första riktiga affär.
6. Uppsök en gratis pingtjänst (t.ex. UptimeRobot) mot `/healthz` så att tjänsten inte somnar under börstid.
7. Lägg alltid ett **eget stop-loss/trailing-stop hos Avanza** när du köpt: appen kan inte flytta stop på en öppen position och kan bara larma (ntfy), den säljer aldrig.
8. Börja med **små insatser eller övningsläget** tills Framåttest har fler veckor; just nu går resultatet inte att skilja från tur (DSR ca 8 %).
9. Efter varje omstart på Render: ge appen 1–2 minuter att värma upp uppspelningen innan du bedömer siffrorna i Framåttest.

*Inte finansiell rådgivning. Ingenting här är en prognos.*
