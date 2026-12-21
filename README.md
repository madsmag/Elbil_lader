# Elbil-lader

Find de billigste timer at lade din elbil, op til 4 dage frem. Appen siger, om du skal lade nu eller vente, og hvor meget du sparer.

Den består af to dele:

1. **`elbil_lader.py`** henter spotpriser (Energi Data Service) og vejr (Open-Meteo), træner en prognosemodel og regner ladeplaner. Kan bruges direkte fra terminalen.
2. **`docs/`** er en webapp (PWA) uden server og uden build-trin. Den læser to JSON-filer og regner ladeplanen i telefonen.

```
GitHub Action (3 gange i døgnet)
   └─ python elbil_lader.py --eksport docs/data
        ├─ docs/data/prognose.json   spotpris pr. time for DK1 og DK2, 100 timer frem
        └─ docs/data/tariffer.json   nettarif pr. time for hvert netselskab + Energinet og elafgift
GitHub Pages serverer docs/
   └─ appen henter de to filer og regner ladeplanen lokalt
```

Prognosen er den samme for alle i samme prisområde, og tariffer ligger i filen for alle netselskaber. Derfor skalerer det til mange brugere uden en server. Indstillinger og gemte ladninger ligger kun i brugerens egen browser (localStorage).

## Sæt det op

1. **Slå GitHub Pages til:** Settings → Pages → *Build and deployment*: Source = *Deploy from a branch*, Branch = `main`, mappe = `/docs`. Appen ligger så på `https://<brugernavn>.github.io/<repo>/`.
2. **Kør opdateringen første gang:** Actions → *Opdater prognose og tariffer* → *Run workflow*. Det tager et par minutter. Derefter kører den automatisk. Indtil da viser appen eksempeldata og et gult banner.
3. **Åbn appen på telefonen** og vælg *Føj til startskærm* i browserens menu.

Hvis workflowen fejler med 429 fra Energi Data Service, er det en midlertidig grænse hos dem. Scriptet venter og prøver igen. Kør den igen senere, hvis det ikke lykkes.

## Brug scriptet fra terminalen

```
pip install -r requirements.txt
python elbil_lader.py --netselskaber                       # liste over netselskaber
python elbil_lader.py --netselskab "Cerius" --vis-tariffer  # tjek tariffer mod din regning
python elbil_lader.py --behov "2026-11-26 07:00=40" --netselskab "Cerius" --tillaeg 0.05
python elbil_lader.py --backtest --sammenlign               # hvor god er prognosen?
python elbil_lader.py --kroner-backtest --netselskab "Cerius" --sim-kwh 25
python elbil_lader.py --eksport docs/data                   # skriv filerne til appen
```

## Kør appen lokalt

```
cd docs
python -m http.server 8000
```

Åbn `http://localhost:8000`. De medfølgende filer i `docs/data/` er eksempeldata (`"demo": true`), som appen flytter, så de altid starter nu.

## Det skal du vide

- **Modellen** forudsiger hver time ud fra de kendte priser, prisniveauet de seneste uger, vejret i Danmark, ved havvindmøllerne, i Nordtyskland og Sydsverige, helligdage og kalender. To modeller midles. Fejlen på dag 2-4 efter de kendte priser er ca. 25 % lavere end med den første model (målt på tre perioder à 30 dage). Forsøgene kan genkøres under Actions → *Forsøg med modellen*. `--kroner-backtest` og `--sammenlign` bruger stadig den første model.
- **Prognosen er et skøn.** Kun priserne for i dag og i morgen er endelige. Resten er en model med et usikkerhedsinterval. Vurder selv modellen med `--backtest`.
- **Planen tager højde for din uge.** Du angiver batteriniveau nu, forventet forbrug pr. ugedag og hvornår bilen er væk (der lades ikke da). Appen finder den billigste plan for de næste ca. 4 dage, så ture altid kan nås, og batteriet holder sig mellem reserve og ladegrænse.
- **Besparelsen sammenlignes med Clever-metoden.** Den antager, at Clever planlægger billigste timer et døgn ad gangen. Appen tjekker, om det kan betale sig at vente til en senere nat. Besparelsen er beregnet med timepriser, ikke målt. Den læser ikke din bil eller måler.
- **Tariffer vælges automatisk** som den almindelige "Nettarif C" hos dit netselskab. Netselskaber navngiver forskelligt, så tjek mod din regning. Netselskaber uden en tydelig forbrugstarif er sprunget over.
- **Leverandørens tillæg** står ikke i de åbne data. Det skal du selv skrive ind under Indstillinger.
- Appen sender ikke notifikationer. Sæt bilens eller laderens timer efter anbefalingen.

Kilder: [Energi Data Service](https://www.energidataservice.dk) og [Open-Meteo](https://open-meteo.com).

## Versioner

Versionsnummeret står i `docs/version.js` og øverst under Indstillinger i appen.

- 1.7.0 Vejr over hele døgn og flere døgn og stille/mørke perioder som ekstra oplysning. Fejlen faldt ca. 3 %, og skævheden mod for lave priser blev halveret. Priser i Tyskland, Sverige og Norge blev testet uden gevinst.
- 1.8.0 Interaktiv prisgraf: zoom ind på kendte og beregnede priser (knib, +/−, genveje), flyt, tryk for pris, oversigt og gitterlinjer foran søjlerne.
- 1.9.0 Batteriniveau hentes automatisk fra bilen via Škodas officielle API (kun batteri, ladestatus og stik gemmes). Nøgle og VIN ligger som GitHub secrets.
- 1.10.0 Knappen "Aflæs nu fra bilen" på forsiden henter batteriniveauet med det samme. Kræver en GitHub-nøgle (kun Actions) gemt i browseren.
- 1.10.1 Viser både bilens seneste meldingstid og hvornår tallet blev hentet.
- 1.6.0 Kroner-test og kommandolinjen bruger model 2. Versionsnummer i appen.
- 1.5.0 Prognosemodel 2 (niveau efter kendte priser, vejr i nabolande, helligdage, to modeller midlet).
- 1.4.0 Test af prognosen i appen.
- 1.3.0 Batteriniveau falder automatisk efter ugeplanens kørsel.
- 1.2.0 Uge og ladetider som fane, forbrug i km.
- 1.1.0 Ladeplan med batteriniveau, ugeplan og sammenligning med Clever-metoden.
- 1.0.0 Første webapp.
