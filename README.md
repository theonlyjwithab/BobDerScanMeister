# Bob der Scanmeister

Teilt eingescannte Papierstapel automatisch in einzelne Dokumente auf, schlägt Datum und Ablageort vor
und legt die Dokumente nach deiner Prüfung als `Archiv\Kategorie\Absender\YYMMDD Betreff.pdf` ab.
Alles läuft lokal, kein Dokument verlässt den PC. Anforderungen: siehe [SPEC.md](SPEC.md).

## Stand: Meilenstein 4 (Version 0.7.0)

**Aufteilen und Ablegen (Meilenstein 1)**
- Überwacht den Eingangsordner und liest neue Scans (PDF, JPG, PNG, TIFF) im Hintergrund ein
- Erkennt Leerseiten (Lochungen und Randstempel werden ignoriert) und auf dem Kopf stehende Seiten
- Findet Trennstellen automatisch: Seitennummerierung („Seite 1 von 3“), Anschriftenfeld,
  fortlaufende Randnummern, Grußformel. Jede Trennstelle hat eine Begründung, unsichere sind markiert
- Prüf-Vorschau im Browser: trennen ✂, zusammenführen, drehen ⟳, Leerseiten entfernen/zurückholen,
  Großansicht, Felder bearbeiten, Zielpfad live
- **Zoomen:** Die Touchpad-Geste (oder Strg+Mausrad) vergrößert über den Seiten und in der Großansicht nur das
  Dokument, nicht die ganze Oberfläche. Mit zwei Fingern wischen verschiebt den Ausschnitt
- Ablage überschreibt nie (`(2)`, `(3)` …). Die Textebene des Scanners bleibt erhalten (durchsuchbar)
- **Ablegen rückgängig machen:** „Rückgängig“ in der Meldung nach dem Ablegen oder am abgelegten Dokument
  (fertige Stapel findest du über „Erledigte anzeigen“). Das PDF verschwindet aus dem Archiv, das Dokument ist mit
  deinen Angaben wieder offen. Auch was Bob daraus gelernt hat, wird zurückgenommen, außer du hast die Regel
  inzwischen von Hand geändert. Ein nach dem Ablegen verändertes PDF kommt nach `Eingang\Verworfen\YYYY-MM\`
- **Neu analysieren** geht auch, wenn aus dem Stapel schon etwas abgelegt ist: Abgelegte Dokumente bleiben, wie sie
  sind, die offenen werden neu getrennt und bekommen neue Vorschläge (eigene Korrekturen daran gehen verloren).
  Auch Bobs eigene Texterkennung liest die offenen Seiten dabei neu. „Alles neu analysieren“ in der Warteschlange
  macht das für alle offenen Stapel auf einmal
- Ist das letzte Dokument abgelegt, schließt sich der Stapel. Die Warteschlange zeigt eine Erfolgsmeldung mit Spruch,
  „Rückgängig“ und dem Sprung zum nächsten Stapel; sie bleibt stehen, bis du weitergehst
- Original wandert nach `Eingang\Verarbeitet\YYYY-MM\`, sobald alle Dokumente abgelegt sind

**Vorschläge (Meilenstein 2)**
- **Datum:** „Ort, den …“, „Datum:“, Infoblock oben rechts; Geburtsdaten und Zeiträume werden ignoriert.
  Steht nur „02/2023“, „03.2026“ oder „2026“ da, bleibt es dabei, auch im Dateinamen (`2302 …`, `26 …`).
  Findet Bob kein Datum oder ist es nicht eindeutig, ist das Feld farbig markiert wie die anderen unsicheren Felder
- **Datum im Scan markieren:** Nimmt Bob das falsche Datum, ziehst du mit „Im Scan markieren“ einen Rahmen
  um das richtige. Beim Ablegen merkt er sich je Absender und Dokumenttyp den Text davor oder darüber
  („erstellt am“) und findet das Datum im nächsten Brief dort wieder, auch wenn der Scan verrutscht ist
- **Absender:** bekannte Absender aus dem Archiv > Rücksendezeile über dem Anschriftenfeld > Briefkopf
- **Betreff:** Dokumenttypen mit Vorlage (z. B. „Lohnsteuerbescheinigung 2023“, „Bezügemitteilung
  2020-04“, „Einkommensteuerbescheid 2024“), bei Kassenbons der teuerste Artikel, sonst die
  Betreffzeile über der Anrede oder die Überschrift. Der Absender selbst (auch Teile, Abkürzung, gelernte
  Schreibweisen) wird nie vorgeschlagen; findet sich nichts anderes, bleibt das Feld leer
- **Kategorie:** Ordner des bekannten Absenders im Archiv > Dokumenttyp > Stichwörter
- Unter jedem Feld steht, woher der Vorschlag kommt; unsichere Felder sind orange markiert
- **Lokale KI** (llama.cpp + Qwen3.5-4B, komplett offline) ergänzt nur, was die Regeln unsicher lassen,
  und gibt bei unsicheren Trennstellen eine zusätzliche Stimme ab. Sie läuft im Hintergrund
  (ca. 12 s pro Dokument), überschreibt nie, was du selbst geändert hast, und beendet sich nach
  10 Minuten Leerlauf

**Lernen und Altbestand (Meilenstein 3)**
- **Lernt beim Ablegen** aus deinen Korrekturen: Schreibweisen eines Absenders („LfF“ → „Landesamt für
  Finanzen“), Merkmale aus Briefkopf/Fußzeile (Webadresse, IBAN, USt-IdNr., Gläubiger-ID), Kategorie
  je Absender und – wenn du den Betreff änderst – eine Betreff-Vorlage je Dokumenttyp
  („Gehalt {zeitraum}“). Ein Merkmal, das bei zwei Absendern auftaucht (z. B. die eigene IBAN), wird gesperrt
- **Trennhinweise:** Bob merkt sich, wie viele Seiten die Dokumente eines Absenders haben
  („Bezügemitteilung meist 2 Seiten“). Ab 3 gleichen Ablagen hilft das bei unsicheren Trennstellen
  (in neuen und noch offenen Stapeln); die Stelle bleibt zur Kontrolle markiert
- **Zusammenführen gilt weiter:** Führst du Seiten zusammen, z. B. Vorder- und Rückseite eines Kontoauszugs, macht
  Bob das bei ähnlichen Seiten dahinter im Stapel genauso (mit „Rückgängig“ in der Meldung). Abgelegtes und was du
  selbst bearbeitet oder getrennt hast, bleibt. Die Stellen bleiben zur Kontrolle markiert
- **Beispiele für die KI:** Die KI bekommt die drei ähnlichsten schon abgelegten Dokumente als Vorbild
  mit und übernimmt so deine Schreibweisen und Betreff-Muster (am Beispiel-Stapel: Absender 12 statt 9
  von 12 richtig, Art des Betreffs 12 statt 7). Gespeichert wird nur der Anfang der ersten Seite, lokal
- Nach jeder Ablage bekommen **alle offenen Dokumente** die verbesserten Vorschläge; was du selbst
  geändert hast, bleibt unangetastet. Hast du etwas korrigiert, prüft die KI die noch unsicheren
  Dokumente des Stapels erneut, mit dem eben abgelegten als Beispiel
- Zeigen andere offene Dokumente denselben falschen Absender, bekommen sie deine Korrektur auch dann, wenn
  Bob unsicher ist (z. B. bei Vorschlägen der KI). Sie bleiben dann zur Kontrolle markiert
- Hast du einen Absender erst ein paar Mal unkorrigiert abgelegt und änderst ihn dann, gilt der neue Name
  (bis zu 4 Ablagen; danach änderst du ihn im Regel-Editor)
- **Regel-Editor** in den Einstellungen (eingeklappt, „Gelernte Regeln“ anklicken): ansehen, umbenennen, Kategorie ändern, Einträge löschen,
  Export/Import (YAML) für einen zweiten PC. Die Regeln liegen in `%LOCALAPPDATA%\BobDerScanmeister\rules.yaml`
- **Dubletten:** Archiv-Index über alle PDFs im Archiv (auch von Hand abgelegte), Vergleich über die
  Zahlen im Dokument. Warnung, wenn ein Dokument wohl schon abgelegt ist
- **Tastatur:** ⏎ Ablegen · Alt+↓/↑ nächstes/voriges Dokument · Alt+M zusammenführen · Alt+V Großansicht ·
  Alt+A alle ablegen

**Texterkennung und Installer (Meilenstein 4)**
- **Eigene Texterkennung** für Scans ohne Textebene (Bilder, PDFs von anderen Scannern): Tesseract
  steckt schon in PyMuPDF, mitgeliefert wird nur das Sprachpaket Deutsch. Ca. 3–7 s pro Seite.
  Gedreht eingelegte Seiten werden erkannt (Bob probiert die Leserichtung aus). Der erkannte Text
  liegt unsichtbar über dem Bild, die abgelegten PDFs sind also durchsuchbar. Das Original bleibt unverändert
- **Symbol im Infobereich** der Taskleiste (Öffnen / Beenden), kein Konsolenfenster. Ein zweiter Start
  öffnet nur den Browser. Auf Wunsch Autostart im Hintergrund beim Anmelden
- **Erster Start** führt direkt zu den Einstellungen; die Ordnerauswahl öffnet sich direkt in der Seite
  (Schnellzugriff, Laufwerke, neuer Ordner)
- **Installer** mit allem drin: Python, Bob, llama.cpp, KI-Modell, Sprachpaket, C++-Laufzeit.
  Installiert ohne Administratorrechte nach `%LOCALAPPDATA%\Programs\BobDerScanmeister`.
  Deinstallieren und Updates lassen Einstellungen, Regeln und Datenbank in
  `%LOCALAPPDATA%\BobDerScanmeister` stehen

## Starten (Entwicklung)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m bob
```

Für die lokale KI und die Texterkennung einmalig die mitgelieferten Bausteine laden (llama.cpp,
KI-Modell und Sprachpaket Deutsch, ca. 2,8 GB, nach `vendor\`). Ohne sie arbeitet Bob nur mit
den festen Regeln und der Textebene des Scanners:

```powershell
.\.venv\Scripts\python.exe -m tools.fetch_vendor
```

Der Browser öffnet `http://127.0.0.1:8765/`. Beim ersten Start in den **Einstellungen**
Eingangs- und Archivordner wählen. Beenden mit Strg+C im Terminal
(oder mit `--tray` starten: dann über das Symbol in der Taskleiste).

Programmdaten (Datenbank, Vorschaubilder, Einstellungen, Log) liegen in
`%LOCALAPPDATA%\BobDerScanmeister`.

## Installer bauen

Voraussetzungen: die Bausteine in `vendor\` (siehe oben, `tools.fetch_vendor`) und
[Inno Setup](https://jrsoftware.org/isdl.php) ab Version 6.5.2 (große Setup-Dateien bis knapp 4 GB).

```powershell
.\.venv\Scripts\python.exe -m tools.build_installer
```

Das Skript lädt das offizielle Python 3.13 „embeddable“ von python.org, installiert die fest
gepinnten Pakete aus `installer\requirements.txt`, kopiert Bob und `vendor\` nach `build\app`,
macht einen Selbsttest mit der mitgelieferten Umgebung und baut
`dist\BobDerScanmeister-Setup-<Version>.exe` (ca. 2,9 GB). Mit `--no-setup` entsteht nur der
Programmordner; der läuft auch direkt: `build\app\python\pythonw.exe -m bob --tray`.

Auf dem anderen PC die Setup-Datei starten, Ordner wählen, fertig. Regeln vom ersten PC
mitnehmen: Einstellungen → Regeln → Export, auf dem anderen PC Import.

Lizenzhinweise der mitgelieferten Fremdprogramme stehen nach der Installation im Ordner `Lizenzen`.
PyMuPDF steht unter AGPL-3.0; für die private Nutzung ist das kein Problem, bei Weitergabe an
andere muss der Quelltext (dieses Projekt) mitgegeben werden.

## Updates verschicken

Ein installiertes Bob spielt Update-Dateien (`.bobupdate`, ein paar hundert KB) selbst ein:
Einstellungen → Programm → **Update-Datei wählen …** → **Jetzt installieren**. Bob prüft die
Signatur, tauscht nur seinen eigenen Code aus (`bob\`), startet neu und kehrt von selbst zur alten
Fassung zurück, wenn die neue nicht hochkommt. Einstellungen, Regeln und Datenbank bleiben, wie sie sind.

**Einmalig, vor dem ersten Setup, das weitergegeben wird:**

```powershell
.\.venv\Scripts\python.exe -m tools.build_update --init-key
```

Legt den geheimen Signaturschlüssel unter `%USERPROFILE%\.bobderscanmeister\update-signing-key.pem`
an (anderer Ort: Umgebungsvariable `BOB_UPDATE_KEY`) und trägt den öffentlichen Schlüssel in
`bob\update_key.py` ein. **Den geheimen Schlüssel sichern** (z. B. auf einem USB-Stick) und nie
weitergeben: Ohne ihn nehmen verschenkte Installationen keine Updates mehr an, mit ihm könnte jeder
Updates für sie bauen. `tools.build_installer` baut ohne eingetragenen Schlüssel kein Setup.

**Für jedes Update:**

1. Versionsnummer in `bob\__init__.py` erhöhen (einzige Stelle, z. B. `0.7.1`)
2. Tests laufen lassen
3. Update-Datei bauen:

   ```powershell
   .\.venv\Scripts\python.exe -m tools.build_update --notes "Neue Statistik-Seite, schnelleres Ablegen"
   ```

4. `dist\Bob-Update-<Version>.bobupdate` per Mail schicken. Der Text aus `--notes` wird vor dem
   Installieren angezeigt.

Grenzen: Ändern sich Pakete in `installer\requirements.txt`, das KI-Modell oder llama.cpp, lehnt das
installierte Bob die Update-Datei mit einem Hinweis ab; dann braucht es das vollständige Setup (das
ebenfalls über die bestehende Installation drüber installiert). Mit `--min-version` lässt sich festlegen,
welche Version mindestens installiert sein muss. Die Datenbank sollte nur so erweitert werden, dass
auch die Vorversion damit noch läuft (neue Spalten, keine umbenannten), denn bei einem fehlgeschlagenen
Update läuft wieder die alte Fassung.

**Hilfe aus der Ferne:** Einstellungen → Programm → **Protokoll speichern** erzeugt
`Bob-Protokoll-<Datum>.zip` mit Protokollen, Einstellungen und Systemangaben (keine Dokumente, keine
Datenbank; die Protokolle nennen aber Dateinamen und Ordner abgelegter Dokumente). Das Protokoll
eines Updates steht darin als `update.log`.

## Scanner (Plustek PS286 Plus / DocAction)

Als Zielordner den Eingangsordner eintragen, Ausgabe **PDF** mit einer Datei pro Stapel.
DocAction macht die Texterkennung schon selbst (ABBYY), die nutzt Bob direkt. Bobs eigene
Texterkennung springt nur bei Seiten ohne Text ein.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest
```

Die Tests mit echten Scans laufen nur, wenn `testdaten\` vorhanden ist. Der Ordner ist vertraulich
und wird nie eingecheckt (`.gitignore`).

Analyse einer einzelnen Datei auf der Konsole (zum Einstellen der Regeln), und Qualität/Tempo
der KI messen:

```powershell
.\.venv\Scripts\python.exe -m tools.analyze testdaten\datei.pdf
.\.venv\Scripts\python.exe -m tools.bench_llm testdaten\datei.pdf [--cpu]
.\.venv\Scripts\python.exe -m tools.bench_fewshot testdaten\datei.pdf   # KI mit/ohne Beispiele
```

Die Messwerkzeuge nutzen einen eigenen Datenordner und eigenen KI-Port, ein laufendes Bob stört nicht.

Die Tests starten nie die echte KI (sie nutzen eine Attrappe).
