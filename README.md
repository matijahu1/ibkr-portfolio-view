# IBKR Portfolio View

Lokale Webanwendung zum Einlesen, Anzeigen und Analysieren des eigenen
Bestands von Interactive Brokers (IBKR). Die Anwendung dient ausschließlich
der Übersicht und Dokumentation – es werden keine Orders aufgegeben oder
geändert.

## Funktionsumfang

* **Portfolio-Übersicht:** Liest den aktuellen Bestand aus Interactive
  Brokers ein und stellt Aktien sowie Optionen übersichtlich dar.
* **Offene Orders:** Derselbe Klick auf *„Daten aktualisieren“* liest auch alle
  offenen Orders des Kontos ein. Sie erscheinen im eigenen Reiter
  *„Offene Orders“*. Die Ansicht ist rein lesend.
* **Historische Instrumente:** Aktien bleiben auch nach dem Verkauf in der
  Übersicht erhalten und werden mit einem Bestand von `0` geführt. Optionen
  mit Bestand `0` werden beim nächsten erfolgreichen Update entfernt, sofern
  keine offene Order oder gespeicherte Bewertung auf sie verweist.
* **Detailansichten & Notizen:** Ein Klick auf ein Instrument öffnet eine
  Detailseite, auf der sich eigene Bewertungen, Prognosen, Kennzahlen und
  Freitext-Notizen dauerhaft speichern lassen. Bei Aktien zeigt die Detailseite
  ganz unten zusätzlich die gehaltenen Optionen auf diese Aktie sowie alle
  offenen Orders zur Aktie und zu Optionen, deren Basiswert sie ist.
* **CSV-Export für Aktienfinder:** Über die Funktion *„Aktien exportieren“*
  lässt sich der aktuelle Aktienbestand (Menge, Währung, Name, Symbol und
  ISIN) als CSV-Datei herunterladen und direkt im Aktienfinder als Depot
  importieren. *„Aktien mit Optionen exportieren“* lädt die Aktien hinter den
  aktuell gehaltenen Optionen in `options.csv` herunter. Die Exportmenge ist
  dabei immer `1`; der echte Aktienbestand wird dadurch nicht verändert.

## Hintergrund & Motivation

Für mich ist diese Anwendung eine gezielte Ergänzung zum **Aktienfinder**,
aus dem ich ausgewählte Kennzahlen übertrage. Da ich bei Kauf- und
Verkaufsentscheidungen nicht jedes Mal neu herleiten möchte, welches KGV oder
welche Bewertungsgrenze ich für ein Unternehmen angesetzt habe, dient dieses
Werkzeug als zentraler Speicher für genau diese persönlichen Referenzwerte.

## Hinweis zur Sicherheit

Die Anwendung arbeitet rein lesend auf den Portfoliodaten und lokal auf dem
eigenen Rechner. Eine Handelsfunktion existiert nicht; es werden zu keinem
Zeitpunkt Orders an Interactive Brokers übermittelt oder bestehende Orders
verändert.

## Mitwirken & Feedback

Dieses Projekt ist ursprünglich als reines Privatprojekt für meinen eigenen
Bedarf entstanden. Ich stelle den Code jedoch gerne öffentlich zur Verfügung,
falls andere einen ähnlichen Anwendungsfall haben.

Wenn du Ideen, Verbesserungsvorschläge oder Wünsche hast – oder dich in
irgendeiner Form am Projekt beteiligen möchtest – freue ich mich über einen
Austausch über die GitHub Issues oder Pull Requests.

## Haftungsausschluss

Die Nutzung dieser Software erfolgt auf eigene Gefahr. Das Projekt wird ohne
jegliche Gewährleistung für Richtigkeit, Vollständigkeit oder Aktualität der
angezeigten Daten bereitgestellt.

Alle dargestellten oder selbst hinterlegten Kennzahlen, Bewertungen und
Prognosen dienen ausschließlich der persönlichen Dokumentation und stellen
keine Anlageberatung oder Empfehlung zum Kauf oder Verkauf von Wertpapieren
dar.

## Einrichtung

Voraussetzung: Python 3.11 oder neuer sowie eine installierte TWS oder IB Gateway.
Die Anwendung ist für Windows, macOS und Linux ausgelegt. Bisher wurde sie lokal
unter Windows getestet; die anderen Betriebssysteme sind noch nicht praktisch geprüft.

Im Projektverzeichnis eine virtuelle Umgebung erstellen:

```text
python -m venv venv
```

Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
```

Alternativ ohne Aktivierung: `.\.venv\Scripts\python.exe -m pip install -e .`.
Eine bereits vorhandene Umgebung wie `venv` kann stattdessen verwendet werden.

macOS / Linux:

```sh
source .venv/bin/activate
python -m pip install -e .
```

## IBKR vorbereiten

1. TWS oder IB Gateway starten und beim gewünschten Konto anmelden.
2. In den API-Einstellungen unter **API → Settings** den Socket-Zugriff aktivieren
   (in TWS: **Enable ActiveX and Socket Clients**).
3. **Read-Only API** aktivieren. Für diese Anwendung sind ausschließlich lesende
   Zugriffe nötig.
4. Den tatsächlich eingestellten Socket-Port prüfen. Übliche Standardwerte:

   | Anwendung | Paper | Live |
   | --- | --- | --- |
   | TWS | 7497 | 7496 |
   | IB Gateway | 4002 | 4001 |

5. Falls nötig `127.0.0.1` als vertrauenswürdige IP eintragen und lokale
   Verbindungsanfragen bestätigen. TWS/IB Gateway während des Abrufs geöffnet lassen.

`ib_async` verbindet sich mit der angemeldeten Anwendung. Ein Flex-Token oder
API-Key wird für diesen Socket-Zugang nicht verwendet. Zugangsdaten werden nicht
in dieser Anwendung eingegeben oder gespeichert. Ein historischer Export ist für
diesen ersten Schritt nicht erforderlich.

Quellen: [ib_async](https://github.com/ib-api-reloaded/ib_async),
[API-Methoden und Synchronisierung](https://ib-api-reloaded.github.io/ib_async/api.html).

## Starten

Für Live Daten zunächst die TWS starten und dann folgende Befehle ausführen:

```powershell
$env:IB_PORT = "7496"
python -m portfolio.web
```

```sh
IB_PORT=7496 python -m portfolio.web
```

Unter Windows kann die Anwendung alternativ per Doppelklick auf
`start_portfolio.bat` gestartet werden. Die Datei setzt den Port auf `7496`,
wechselt automatisch ins Projektverzeichnis und verwendet `venv`, falls diese
virtuelle Umgebung vorhanden ist. Andernfalls wird `python` aus dem PATH
verwendet. Python und die Projektabhängigkeiten müssen zuvor installiert sein.

Dann im Browser **http://127.0.0.1:8000** öffnen und **Daten aktualisieren** drücken.
Im vorhandenen `venv` geht der Start ohne Aktivierung mit:

```powershell
.\venv\Scripts\python.exe -m portfolio.web
```

Ein Klick liest nacheinander den Bestand und die offenen Orders ein. Über die
Reiter **Bestände** und **Offene Orders** wechselt man zwischen beiden Listen.
Der Abruf wartet auf vollständige Antworten und kann bei vielen Instrumenten etwas
dauern. Nicht mehrfach klicken. Bei Fehlern erscheint eine Meldung; technische
Details stehen im Terminal. Gespeicherte Daten können auch ohne IBKR-Verbindung
angesehen werden. `Strg+C` beendet die Anwendung.

Optionale Umgebungsvariablen:

| Variable | Standard | Bedeutung |
| --- | --- | --- |
| `IB_HOST` | `127.0.0.1` | Adresse von TWS/IB Gateway |
| `IB_PORT` | `7497` | Konfigurierter API-Port |
| `IB_CLIENT_ID` | `17` | Freie positive Client-ID; keine `0` |
| `PORTFOLIO_DB` | `data/portfolio.sqlite3` | Pfad zur lokalen Datenbank |

Der Webserver bindet ausschließlich an `127.0.0.1`. Mit
`python -m portfolio.web --port 8001` lässt sich sein Port ändern.
Der Flask-Entwicklungsserver ist für diese lokale erste Version vorgesehen.

## Daten und Grenzen

- Ein erfolgreicher Abruf ersetzt den gesamten aktuellen Bestand. Wiederholtes
  Einlesen erzeugt keine Duplikate.
- Ein fehlgeschlagener Abruf oder Schreibfehler erhält den vorherigen Stand.
- Ein erfolgreich gemeldetes leeres Depot wird als leer gespeichert.
- Genau ein zugängliches IBKR-Konto wird erwartet. Ein Wechsel gegenüber dem
  gespeicherten Konto wird abgelehnt; für Paper/Live getrennte Datenbankpfade nutzen.
- Geldbeträge werden als Dezimalzahlen gespeichert und nicht in EUR umgerechnet.
  Die Anzeige rundet auf vier Nachkommastellen; die Speicherung behält die von
  der Schnittstelle erhaltene Präzision.
- Bei Optionen zählt der Bestand Kontrakte. Der von IBKR je Kontrakt gelieferte
  durchschnittliche Einstand wird durch den Multiplikator geteilt, damit er mit
  dem Optionskurs vergleichbar ist. Der Multiplikator wird separat angezeigt.
- Kurse und Positionswerte stammen aus der IBKR-Kontobewertung. Es werden keine
  gesonderten Börsenkurse angefordert; Zeitpunkt und Aktualität der Bewertungskurse
  können vom Abrufzeitpunkt abweichen. Fehlende Werte erscheinen als „—“.
- Alphabetische Sortierung verwendet die von IBKR gelieferten Instrumentnamen;
  fehlt ein Name, wird das Symbol verwendet.
- Offene Orders werden bei jedem erfolgreichen Abruf vollständig ersetzt; eine
  leere Liste von IBKR leert die Ansicht. Schlägt nur der Abruf der offenen Orders
  fehl, wird der Bestand trotzdem gespeichert und die offenen Orders behalten den
  vorherigen Stand. Ein Hinweis zeigt dann beide Zeitpunkte an.
- Instrumente, die nur in einer offenen Order vorkommen, werden in die Liste der
  bekannten Instrumente aufgenommen und erscheinen unter *Bestände* mit Bestand `0`.
- Optionen mit Bestand `0` werden nach einem erfolgreichen Update entfernt,
  wenn weder eine offene Order noch eine gespeicherte Bewertung auf sie verweist.
  Bei einem fehlgeschlagenen Orderabruf bleiben die zuvor gespeicherten Orders
  und die von ihnen referenzierten Optionen erhalten.
- Kombi-Orders (z. B. Options-Spreads) werden nicht angezeigt; ihre Anzahl wird
  als Hinweis genannt. Orders anderer Konten werden ignoriert.
- Unbelegte oder mit `0` gemeldete Limit- und Stopppreise erscheinen als „—“.
- Optionen werden ihrer Aktie über den von IBKR gemeldeten Basiswert
  (Contract-ID) zugeordnet. Nach einem Update der Anwendung erscheinen bereits
  gespeicherte Optionen erst nach dem nächsten Klick auf *„Daten aktualisieren“*
  auf der Detailseite ihrer Aktie.
- Historie, ausgeführte Trades und Dividenden folgen später.

Die Datenbank enthält persönliche Kontodaten und ist von Git ausgeschlossen.
Für eine Sicherung die Anwendung beenden und `data/portfolio.sqlite3` kopieren.

## Tests

```text
python -m unittest discover -s tests -v
```

Die Tests verwenden temporäre Datenbanken und simulierte Brokerantworten; sie
benötigen weder Anmeldung noch ein echtes Konto. Ein echter Abruf muss zusätzlich
mit der eigenen TWS-/Gateway-Verbindung geprüft werden.

Technische Beschreibung: [Architecture](docs/architecture.md).
