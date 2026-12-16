# VRN Fahrtmonitor

Home-Assistant-Integration, die einzelne geplante Abfahrten im Verkehrsverbund Rhein-Neckar (VRN)
auf **Verspätung** und **Ausfall** prüft: ein Status-Sensor pro Fahrt, dazu ein Blueprint für
Push-Nachrichten. Mit optionalem Ausstieg verfolgt der Sensor die Fahrt bis zur Ankunft dort und
meldet, wann sie ankommt.

Datenquelle ist der offene EFA-Dienst des VRN (rapidJSON, ohne Konto). Inoffiziell, keine
Verbindung zum VRN.

## Installation

1. HACS → ⋮ → *Benutzerdefinierte Repositories* → `https://github.com/scoop/ha-vrn-monitor`,
   Typ *Integration*
   ([direkt öffnen](https://my.home-assistant.io/redirect/hacs_repository/?owner=scoop&repository=ha-vrn-monitor&category=integration)).
2. *VRN Fahrtmonitor* herunterladen, Home Assistant neu starten.
3. *Einstellungen → Geräte & Dienste → Integration hinzufügen → VRN Fahrtmonitor*.

## Einrichtung

**Optionen** (Zahnrad am Eintrag):

| Option | Bedeutung |
|---|---|
| Prüffenster | Minuten vor der planmäßigen Abfahrt, ab denen abgefragt wird (Standard 45) |
| Abfrageintervall | Sekunden zwischen zwei Abfragen, solange eine Fahrt beobachtet wird (30–600, Standard 150) |
| Nur prüfen, solange diese Entität an ist | Optionaler Ferien-Schalter (`input_boolean`, `binary_sensor`, `switch`, `schedule`). Ist er `off`, sind alle Fahrten inaktiv und die API wird nicht abgefragt. |

**Fahrt hinzufügen** (am Eintrag):

1. Haltestelle suchen. Bei genau einem Treffer geht es direkt weiter, bei mehreren wählst du aus.
   Liefert die Suche nur Orte/Adressen (z. B. ein Schulname), wird das gemeldet statt geraten:
   dann den Haltestellennamen suchen.
2. Linie und Steig auswählen (aus den aktuellen Abfahrten der Haltestelle, eigene Werte möglich),
   planmäßige Abfahrtszeit, Wochentage, optional ein Name.
3. Die Fahrt wird für ihren nächsten Termin im Fahrplan gesucht. Wird sie nicht gefunden, gibt es
   eine Fehlermeldung; mit *Auch speichern* lässt sich das überspringen.
4. Optional den Ausstieg suchen (bei mehreren Treffern auswählen). Die Integration sucht dieselbe
   Fahrt (Linie und `tripCode`) in den Ankünften dort und merkt sich die planmäßige Ankunft. Hält die
   Fahrt dort nach der Abfahrt nicht, gibt es eine Fehlermeldung. Für eine mit *Auch speichern*
   angelegte Fahrt, die nicht im Fahrplan steht, geht kein Ausstieg. Leer lassen = nur die Abfahrt.

Jede Fahrt wird ein eigenes Gerät mit einem Sensor `…_status`. Fahrten lassen sich nachträglich
ändern (Linie, Steig, Zeit, Tage, Ausstieg; Ausstieg leeren entfernt ihn); für eine andere
Einstiegs-Haltestelle löschen und neu anlegen.

## Status

| Zustand | Anzeige | Bedeutung |
|---|---|---|
| `on_time` | Pünktlich | Echtzeit vorhanden, Abweichung < 1 min (auch zu früh) |
| `delayed` | Verspätet | Echtzeit ≥ 1 min später als geplant, Minuten in `delay_min` |
| `cancelled` | Fällt aus | Fahrt als ausgefallen gemeldet |
| `no_realtime` | Keine Echtzeit | Fahrt im Fahrplan, aber (noch) keine Prognose. **Nie als pünktlich gewertet.** |
| `not_found` | Nicht gefunden | Fahrt nicht in den Abfahrten der Haltestelle |
| `api_error` | API-Fehler | Abfrage fehlgeschlagen, Details in `error` |
| `inactive` | Inaktiv | Außerhalb des Prüffensters, kein Prüftag, Ferien-Schalter aus oder Bus abgefahren |

Attribute: `delay_min`, `planned`, `estimated`, `line`, `stop`, `platform`, `destination`,
`checked_at`, `error`, `hints` (Hinweistexte der Fahrt, z. B. Umleitung), dazu `exit_stop`,
`arrival_planned`, `arrival_estimated`, `departure_delay_min` (ohne Ausstieg leer), und die
Fahrzeugposition (unten).

`delay_min` = (Prognose − Plan) in ganzen Minuten, abgeschnitten (90 s → 1).

**Mit Ausstieg** gilt der Status für die Ankunft dort: `delay_min` ist die Verspätung bei der Ankunft,
`on_time`/`delayed` brauchen eine Ankunftsprognose (sonst `no_realtime`, auch wenn die Abfahrt eine
Prognose hat). `planned`/`estimated` bleiben die Abfahrtszeiten, `departure_delay_min` die
Abfahrtsverspätung. `cancelled`, wenn die Fahrt ausfällt oder den Ausstieg auslässt. `not_found`,
wenn die Fahrt vor der Abfahrt am Einstieg fehlt oder am Ausstieg (noch) nicht auftaucht.
Verschwindet sie am Ausstieg, nachdem sie dort gelistet war, oder ist die planmäßige Ankunft vorbei,
ist sie angekommen: `inactive`.

### Fahrzeugposition

Solange die Fahrt Echtzeit meldet (`on_time`/`delayed`), steht im Sensor, wo das Fahrzeug ist:

| Attribut | Bedeutung |
|---|---|
| `last_stop`, `last_stop_time` | Zuletzt erreichte Haltestelle und Abfahrt dort (Ist bzw. Prognose) |
| `next_stop`, `next_stop_time` | Nächste Haltestelle und erwartete Ankunft |
| `latitude`, `longitude` | Geschätzte Position: zwischen den beiden Haltestellen nach Zeit interpoliert |

Das gilt auch vor dem Einstieg (der Bus auf dem Weg zur Haltestelle). Der VRN liefert keine
GPS-Positionen; die Position ist eine Schätzung aus den Echtzeit-Zeiten der Haltestellen, auf der
Luftlinie zwischen ihnen. Mit `latitude`/`longitude` zeigt eine Kartenkarte den Sensor an:

```yaml
type: map
entities:
  - sensor.rnv_7_07_29_status
hours_to_show: 1
```

Ohne Echtzeit (`no_realtime`, `cancelled` …) oder wenn die Abfrage fehlschlägt, sind die Attribute
leer; der Status bleibt davon unberührt.

## Abfragen

- Nur innerhalb des Prüffensters, im Abfrageintervall (Standard alle 150 s).
- Das Fenster endet zur planmäßigen Abfahrt. Ist der Bus bei der letzten Abfrage verspätet, wird weiter
  geprüft bis 3 min nach der Prognose, höchstens 30 min nach Plan. Ist die Fahrt dann nicht mehr in
  der Abfahrtsliste, ist der Bus weg und der Sensor wird `inactive`.
- **Mit Ausstieg**: Abfahrten am Einstieg bis zur Abfahrt (wie oben), Ankünfte am Ausstieg vom
  Fensterbeginn bis zur planmäßigen Ankunft. Ist die Fahrt verspätet, länger: bis 3 min nach der
  letzten Ankunftsprognose bzw. nach der um die Abfahrtsverspätung verschobenen Ankunft, höchstens
  30 min nach Plan. Liegt die Ankunft noch mehr als 10 min voraus, wird die Ankunftsliste ab 10 min
  vor der planmäßigen Ankunft abgefragt (an großen Haltestellen reichen 40 Einträge ab jetzt nur
  rund 20 min weit).
- Pro Haltestelle und Art (Abfahrten/Ankünfte) eine Abfrage, egal wie viele Fahrten dort beobachtet
  werden. Ausnahme: Liegen die Ankünfte mehrerer Fahrten am selben Ausstieg mehr als 10 min
  auseinander, bekommt jede Gruppe eine eigene Ankunftsabfrage.
- Fahrzeugposition: zusätzlich eine Abfrage pro Fahrt mit Echtzeit (`XML_TRIPSTOPTIMES_REQUEST`).
- Der VRN erlaubt 2.500 Anfragen pro Stunde; selbst zehn Haltestellen gleichzeitig liegen bei 240/h
  (150 s) bzw. 600/h (60 s), plus je Fahrt mit Echtzeit 24/h bzw. 60/h.

## Push-Blueprint

[![Blueprint importieren](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fscoop%2Fha-vrn-monitor%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fvrn_monitor%2Fdelay_notification.yaml)

Eingaben: Fahrten (Status-Sensoren), Schwelle in Minuten (Standard 5), Mobile-App-Gerät,
Dringlichkeit für iOS (Standard *Zeitkritisch*: kommt auch während eines Fokus wie „Schlafen“ an,
sofern zeitkritische Mitteilungen für die Home-Assistant-App erlaubt sind; *Kritisch* klingelt auch
bei Stummschaltung; Android ignoriert die Einstellung).
Gepusht wird beim Eintritt in *Verspätet ≥ Schwelle* oder *Fällt aus* und beim Wechsel von
*Verspätet* zu *Fällt aus*. Steigt eine bereits gemeldete Verspätung weiter, kommt keine neue
Nachricht. Text ohne Ausstieg: „+6 min, Abfahrt ca. 07:48“; mit Ausstieg: „Ankunft Mannheim, Hbf
ca. 10:59 (+4 min)“. Nach einem Neuladen der Integration (Konfigurationsänderung) oder einem HA-Neustart, wenn der
Sensor vorher `unavailable` war, wird nicht erneut gepusht.

## Beobachtungen zur VRN-API

Ermittelt mit Live-Abfragen (`XML_DM_REQUEST`, `useRealtime=1`, `mode=direct`):

- **Zeiten** kommen in UTC (`…Z`), Ortszeit ist Europe/Berlin.
- **Echtzeit** (`departureTimeEstimated`, `realtimeStatus: ["MONITORED"]`) gibt es erst, wenn sich
  das Fahrzeug am Linienstart angemeldet hat. Bei einem Regionalbus an einer Zwischenhaltestelle
  waren das rund 25–30 min vor Abfahrt; davor liefert die API nur den Plan. Deshalb gibt es den
  Status `no_realtime` statt „pünktlich“.
- **Prognosen schwanken** von Abfrage zu Abfrage um 1–2 min (z. B. +1, +3, +1 innerhalb weniger
  Minuten).
- **Ausfall** wird markiert mit `isCancelled: true` und `realtimeStatus: ["TRIP_CANCELLED"]`, ohne
  Prognose; teils zusätzlich `location.properties.realtimeStatus` mit `…CANCELLED`. Ausfälle
  können schon Stunden vorher erscheinen.
- **Unbekannte Haltestelle**: HTTP 200 ohne `stopEvents`.
- **Ankünfte**: Mit `itdDateTimeDepArr=arr` liefert derselbe Request Ankünfte
  (`arrivalTimePlanned`, `arrivalTimeEstimated`, `realtimeStatus`), auch von Fahrten, die dort enden.
  Auch mit Startzeit in der Zukunft (`itdDate`/`itdTime`) kommen Prognosen mit. Bei einem
  Regionalbus kam die Ankunftsprognose am Ausstieg in derselben Minute wie die Abfahrtsprognose am
  Einstieg. Eine verspätete Fahrt bleibt mit Prognose gelistet und verschwindet wenige Minuten nach
  der prognostizierten Ankunft. Die Ankunftsverspätung kann größer sein als die Abfahrtsverspätung
  (beobachtet: +3 bei der Abfahrt, +5 bei der Ankunft).
- **Dieselbe Fahrt** an allen Haltestellen erkennt man an Linie und
  `transportation.properties.tripCode`.
- **Fahrtverlauf** (`XML_TRIPSTOPTIMES_REQUEST` mit `line` = `transportation.id`, `tripCode`,
  `stopID`, `date`/`time` der Abfahrt dort, `coordOutputFormat=WGS84[dd.ddddd]`): alle Halte der
  Fahrt mit Koordinaten (`[lat, lon]`) und Echtzeit-Zeiten. Bereits passierte Halte haben
  sekundengenaue Zeiten, kommende auf die Minute gerundete Prognosen. Unbekannte Fahrt: `leg` ohne
  `stopSequence`. Der Abfahrtsmonitor liefert die Haltfolge mit `includeCompleteStopSeq` nicht.
- **Verbindungsauskunft** (`XML_TRIP_REQUEST2`) taugt nicht für den Status: ohne Echtzeit setzt sie
  die Prognose gleich dem Plan, ohne Kennzeichen.
- **Stopfinder** (`XML_STOPFINDER_REQUEST`, `type_sf=any`) liefert Haltestellen (`type: stop`),
  aber auch POIs und Adressen; die Suche nach einer Einrichtung kann ausschließlich POIs ergeben.
  Die Integration berücksichtigt nur Haltestellen.

## Entwicklung

```sh
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

Testdaten sind aufgezeichnete Antworten der VRN-API (Mannheim) unter `tests/fixtures/`.
