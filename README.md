# xcresults

Repo for en nettside med langrennsresultater, først tenkt publisert med GitHub Pages.

## Resultatdata

Fellesformatet ligger i [schema/results.schema.json](./schema/results.schema.json), og et lite eksempel for sesongen 2025/2026 ligger i [data/season-2025-2026.json](./data/season-2025-2026.json).

Formatet har provider-uavhengige felt for arrangement, renn og resultat. Provider-ID-er lagres som tekst slik at store ID-er ikke mister presisjon i JavaScript. Resultattid lagres som millisekunder; plassering, tid, navn og klubb kan være `null` når kilden ikke oppgir dem.

`dataStatus` beskriver hvor komplett rennets resultatdata er:

- `complete`: alle normaliserte resultatlinjer er med.
- `partial`: bare deler av resultatlisten er med.
- `source-only`: kilden er registrert, men resultatlinjer er ikke normalisert.

Eksemplet fra eTiming inneholder 320 resultatlinjer fra 1, 2, 3, 5 og 10 km. Deltakernavn og klubb er koblet på med deltaker-ID og kontrollert startnummer. Plassering er `null` der kilden ikke oppgir en plassering. Eksemplet fra NSF-Timing registrerer et renn fra 2025/2026, men lar resultatlisten stå tom: API-ets bootstrap inneholder rå timingdata, og plasseringer/sluttider skal ikke fylles inn før de er tolket korrekt.

Sesongen er avgrenset til 1. juli 2025–30. juni 2026. Liveres er foreløpig ikke med.

## Frontend

Frontend er statisk og kan publiseres direkte med GitHub Pages. Kjør lokalt fra repoets rot med `python3 -m http.server 8000`, og åpne `http://localhost:8000`. Velg et renn og deretter aldersklasse i resultatvisningen.

## Regelmessig oppdatering

Kjør `python3 scripts/update_results.py` for å hente eTiming-renn lokalt. Importeren søker etter publiserte langrennarrangement fra Sør-Trøndelag skikrets måned for måned i sesongen 2025/2026, og oppdaterer alle offentlige renn med aldersklasser. Den kobler resultatene til deltakerne og avbryter hvis en resultatliste er ufullstendig eller deltaker-ID/startnummer ikke stemmer. Arrangementer som ennå ikke har resultater registreres som `source-only`. Øvrige arrangement i JSON-filen, inkludert NSF-Timing-prøven, bevares.

GitHub Actions-jobben i `.github/workflows/update-results.yml` kjører ukentlig mandag kl. 05:15 UTC og kan også startes manuelt fra fanen Actions. Den committer bare når dataene faktisk er endret. Jobben bruker ingen API-nøkkel; NSF-Timing og Liveres er foreløpig ikke automatisert.
