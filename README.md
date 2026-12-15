# VRN Fahrtmonitor

Home-Assistant-Integration, die einzelne geplante Abfahrten im Verkehrsverbund Rhein-Neckar (VRN)
auf **Verspätung** und **Ausfall** prüft: ein Status-Sensor pro Fahrt, dazu ein Blueprint für
Push-Nachrichten.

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
| Nur prüfen, solange diese Entität an ist | Optionaler Ferien-Schalter (`input_boolean`, `binary_sensor`, `switch`, `schedule`). Ist er `off`, sind alle Fahrten inaktiv und die API wird nicht abgefragt. |

**Fahrt hinzufügen** (am Eintrag):

1. Haltestelle suchen. Bei genau einem Treffer geht es direkt weiter, bei mehreren wählst du aus.
   Liefert die Suche nur Orte/Adressen (z. B. ein Schulname), wird das gemeldet statt geraten:
   dann den Haltestellennamen suchen.
2. Linie und Steig auswählen (aus den aktuellen Abfahrten der Haltestelle, eigene Werte möglich),
   planmäßige Abfahrtszeit, Wochentage, optional ein Name.
3. Die Fahrt wird für ihren nächsten Termin im Fahrplan gesucht. Wird sie nicht gefunden, gibt es
   eine Fehlermeldung; mit *Auch speichern* lässt sich das überspringen.

Jede Fahrt wird ein eigenes Gerät mit einem Sensor `…_status`. Fahrten lassen sich nachträglich
ändern (Linie, Steig, Zeit, Tage); für eine andere Haltestelle löschen und neu anlegen.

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
`checked_at`, `error`, `hints` (Hinweistexte der Fahrt, z. B. Umleitung).

`delay_min` = (Prognose − Plan) in ganzen Minuten, abgeschnitten (90 s → 1).

## Abfragen

- Nur innerhalb des Prüffensters, alle 150 s.
- Das Fenster endet zur planmäßigen Abfahrt. Ist der Bus bei der letzten Abfrage verspätet, wird weiter
  geprüft bis 3 min nach der Prognose, höchstens 30 min nach Plan. Ist die Fahrt dann nicht mehr in
  der Abfahrtsliste, ist der Bus weg und der Sensor wird `inactive`.
- Pro Haltestelle eine Abfrage, egal wie viele Fahrten dort beobachtet werden.
- Der VRN erlaubt 2.500 Anfragen pro Stunde; selbst zehn Haltestellen gleichzeitig liegen bei 240/h.

## Push-Blueprint

[![Blueprint importieren](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fscoop%2Fha-vrn-monitor%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fvrn_monitor%2Fdelay_notification.yaml)

Eingaben: Fahrten (Status-Sensoren), Schwelle in Minuten (Standard 5), Mobile-App-Gerät.
Gepusht wird beim Eintritt in *Verspätet ≥ Schwelle* oder *Fällt aus* und beim Wechsel von
*Verspätet* zu *Fällt aus*. Steigt eine bereits gemeldete Verspätung weiter, kommt keine neue
Nachricht. Nach einem Neuladen der Integration (Konfigurationsänderung) oder einem HA-Neustart, wenn der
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
