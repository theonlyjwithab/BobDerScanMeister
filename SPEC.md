# BobDerScanmeister – Spezifikation

Stand: 14.12.2026 · Status: **Entwurf zur Prüfung**

## 1. Ziel

Eingescannte Papierstapel (private Post) werden automatisch

1. in einzelne Dokumente **aufgeteilt**,
2. sinnvoll **benannt** (`YYMMDD Betreff.pdf`),
3. in eine Ordnerstruktur **einsortiert** (`<Archiv>/<Kategorie>/<Absender>/`).

Bevor etwas abgelegt wird, prüft der Nutzer jeden Vorschlag in einer Vorschau und korrigiert ihn bei Bedarf. Aus diesen Korrekturen lernt das Programm.

## 2. Rahmenbedingungen

| Punkt | Festlegung |
|---|---|
| Datenschutz | Dokumente sind vertraulich. **Alles läuft lokal**, kein Dokumentinhalt verlässt den PC. Keine Cloud-KI, keine Telemetrie. |
| Kosten | Nur kostenlose Komponenten. |
| Nutzer | Eine Person, ein Archiv. |
| Betriebssystem | Windows 11. |
| Installation | **Ein Installer, ein Startsymbol.** Alle Hilfsprogramme (OCR, KI) werden mitgeliefert. Auf weiteren PCs genauso einfach installierbar. |
| Referenz-Hardware | Intel Core Ultra 7 155H, 16 GB RAM, Intel Arc (integriert), ohne eigene Grafikkarte |
| Scanner | Plustek SmartOffice PS286 Plus (Software: DocAction), speichert in einen Ordner |
| Menge | Großer Altbestand (Hunderte Dokumente), danach laufend kleine Stapel |

## 3. Ablauf

```
Eingangsordner ──► Vorverarbeitung ──► Aufteilen ──► Erkennen ──► Prüf-Vorschau ──► Ablage
 (Scan-PDF)        Seiten, Drehung,     Trennstellen   Datum,        (Web-UI,          Archiv/Kategorie/Absender/
                   Leerseiten, OCR      finden         Absender,     Nutzer             YYMMDD Betreff.pdf
                                                       Kategorie,    bestätigt)              │
                                                       Betreff                               ▼
                                                                                      Regeln lernen,
                                                                                      Original → Verarbeitet/
```

Die Verarbeitung (alles bis zur Vorschau) läuft **im Hintergrund als Warteschlange**. Beim Altbestand verarbeitet der PC also z. B. über Nacht, und geprüft wird später in Ruhe.

## 4. Funktionen im Detail

### 4.1 Eingang

- Der **Eingangsordner** ist in den Einstellungen wählbar und wird überwacht. Neue Dateien werden erst verarbeitet, wenn der Scanner fertig geschrieben hat (die Dateigröße bleibt einige Sekunden gleich).
- Akzeptierte Formate: PDF (mit oder ohne Textebene), JPG, PNG, TIFF (auch mehrseitig).
- Eine Scan-Datei = ein Stapel, der ein oder mehrere Dokumente enthalten kann.

### 4.2 Vorverarbeitung

- **Drehung:** Seiten, die auf dem Kopf stehen oder quer liegen, werden erkannt und gerade gedreht.
- **Leerseiten:** Sie werden automatisch erkannt (kaum Tinte, kein erkannter Text) und als „entfernt“ markiert. In der Vorschau bleiben sie ausgegraut sichtbar und lassen sich per Klick zurückholen. Der Schwellwert ist einstellbar.
- **OCR:** Hat das PDF schon eine brauchbare Textebene, wird sie genutzt, sonst läuft eine eigene Texterkennung (Deutsch).

### 4.3 Aufteilen (Trennstellen finden)

Die Trennung erfolgt **automatisch anhand des Inhalts**, ohne Trennblätter. Zwischen zwei Seiten wird bewertet, wie wahrscheinlich dort ein neues Dokument beginnt. Hinweise darauf sind:

| Hinweis | Richtung |
|---|---|
| Seitennummerierung („Seite 1 von 3“, „2/3“) | stark |
| Anschriftenfeld/Briefkopf oben auf der Seite (DIN-5008-Layout) | spricht für neues Dokument |
| Anderer Absender, anderes Datum, andere Kunden-/Rechnungsnummer | spricht für neues Dokument |
| Grußformel / Unterschrift am Ende der Vorseite | spricht für Ende |
| Gleicher Kopf-/Fußbereich wie die Vorseite | spricht für Fortsetzung |
| Bekannte Regeln für einen Absender (z. B. „Sparkasse-Auszüge sind immer 1 Seite“) | stark |

Bei **unsicheren Stellen** entscheidet die lokale KI anhand des Textes beider Seiten. Jede Trennstelle bekommt einen Sicherheitswert. Unsichere Stellen werden in der Vorschau hervorgehoben.

### 4.4 Erkennen

Pro Dokument werden ermittelt:

| Feld | Herkunft | Rückfall |
|---|---|---|
| **Dokumentdatum** | Datum im Brief (bevorzugt oben rechts, nach „Datum:“, „vom“ usw.; Geburtsdaten, Zeiträume u. Ä. werden ignoriert). Nur Monat und Jahr („02/2023“) oder nur das Jahr wird so übernommen | Scan-Datum, **auffällig markiert**; ebenso ein Datum, das nur irgendwo im Text steht oder neben einem fast gleich deutlichen anderen |
| **Absender** | Regeln (Name, IBAN, USt-ID, E-Mail-Domain, Telefonnummer), sonst KI | „Unbekannt“, markiert |
| **Kategorie** | Regel „Absender → Kategorie“, sonst KI (Auswahl nur aus der Kategorienliste) | „Sonstiges“ |
| **Betreff** | Regel/Vorlage für den Absender, sonst KI. **2–5 Wörter**, z. B. „Stromabrechnung 2026“ | – (muss eingegeben werden) |

Grundsatz: **Regeln zuerst, KI nur wenn nötig.** Regeln sind schneller, kostenlos, nachvollziehbar und mit der Zeit zuverlässiger.

**Kassenbons und Quittungen** (Belege ohne Briefkopf): Absender = **Händler**, Betreff = **teuerster Artikel**. Beispiel: `Einkäufe/MediaMarkt/261214 Waschmaschine.pdf`. Das Datum kommt vom Bon.

**Absender-Namen werden vereinheitlicht** (Alias-Liste), damit z. B. „Sparkasse KölnBonn“ und „Sparkasse Köln Bonn“ im selben Ordner landen.

### 4.5 Benennung und Ordner

- Dateiname: `YYMMDD Betreff.pdf`, z. B. `261214 Projekt.pdf` für einen Brief vom 14.12.2026. Ohne Tag bzw. Monat im Dokument: `2612 Projekt.pdf`, `26 Projekt.pdf`.
- Ordner: `<Archiv>/<Kategorie>/<Absender>/`
- Unzulässige Zeichen (`\ / : * ? " < > |`) werden entfernt. Umlaute bleiben erhalten.
- **Es wird nie etwas überschrieben.** Gibt es den Namen schon, wird `(2)`, `(3)` … angehängt.

### 4.6 Kategorien (Startliste)

Die Liste ist in der Vorschau jederzeit erweiterbar (neue Kategorie anlegen).

| Kategorie | Beispiele |
|---|---|
| Finanzen | Bank, Versicherung, Steuer, Rente, Kredite |
| Wohnen | Miete/Eigentum, Strom/Gas/Wasser, Internet/Telefon, Rundfunk |
| Gesundheit | Arzt, Krankenkasse, Apotheke |
| Behörden | Ämter, Ausweise, Meldewesen |
| Arbeit | Arbeitgeber, Gehalt, Zeugnisse |
| Fahrzeug | Kfz-Versicherung, Werkstatt, Zulassung |
| Einkäufe | Kaufbelege, Garantien |
| Sonstiges | alles, was nirgends passt |

Entschieden: **grobe Kategorien.** Bank, Versicherung, Steuer usw. bekommen keine eigene Kategorie, die Unterscheidung steckt im Absender-Ordner (z. B. `Finanzen/Allianz`, `Finanzen/Sparkasse`).

### 4.7 Prüf-Vorschau (Web-Oberfläche)

Sie läuft im Browser unter `http://127.0.0.1:<port>` und ist **nur auf diesem PC erreichbar**.

- **Warteschlange:** Liste aller verarbeiteten Stapel mit Status (in Arbeit / bereit zur Prüfung / abgelegt / Fehler).
- **Seitenleiste:** Vorschaubilder aller Seiten eines Stapels. Zwischen den Seiten liegen Trennmarker, die sich **per Klick setzen oder entfernen** lassen. Leerseiten sind ausgegraut und zurückholbar. Seiten lassen sich drehen.
- **Pro Dokument:** Felder für Datum (auch nur Monat und Jahr oder nur Jahr), Betreff, Kategorie (Auswahlliste, neu anlegen möglich) und Absender (mit Autovervollständigung, neu anlegen möglich), dazu eine Live-Vorschau des Zielpfads.
- Unsichere Felder und Trennstellen sind **farbig markiert**.
- **Dubletten-Warnung**, wenn das Dokument wohl schon im Archiv liegt (blockiert nicht).
- Aktionen: *Ablegen*, *Alle ablegen*, *Stapel verwerfen*.
- **Tastaturkürzel** für schnelles Durcharbeiten des Altbestands (z. B. Enter = bestätigen und weiter).
- **Einstellungen:** Eingangsordner, Archivordner, Leerseiten-Schwelle, Kategorien, Regeln ansehen und bearbeiten, Aufbewahrung der Originale.

### 4.8 Ablage

- Pro Dokument wird ein PDF mit genau seinen Seiten geschrieben, **durchsuchbar**: Eine unsichtbare Textebene liegt über dem unveränderten Scan-Bild, damit die Windows-Suche die Dokumente findet.
- PDF-Metadaten: Titel = Betreff, Autor = Absender, Datum = Dokumentdatum, Stichwörter = Kategorie.
- Die Datei wird erst unter einem temporären Namen geschrieben und dann umbenannt, damit bei Abstürzen keine halben Dateien entstehen.
- **Originale:** Wenn ein Stapel vollständig abgelegt ist, wird die Scan-Datei nach `<Eingang>/Verarbeitet/YYYY-MM/` verschoben. Optional werden Originale nach X Tagen automatisch gelöscht (Standard: **aus**).

- **Rückgängig:** Jede Ablage lässt sich zurücknehmen, solange die Scan-Datei noch da ist. Das PDF wird aus dem
  Archiv genommen (seit dem Ablegen verändert: nach `Verworfen/` verschoben statt gelöscht), das Dokument ist mit
  seinen Feldern wieder offen, das Original kommt zurück in den Eingang. Gelerntes wird mit zurückgenommen; was
  spätere Ablagen bestätigt haben, bleibt.

### 4.9 Lernen aus Korrekturen

Beim Ablegen speichert das Programm, was der Nutzer bestätigt oder korrigiert hat, und bildet daraus Regeln:

- **Absender-Erkennung:** typische Merkmale aus dem Text (Name, IBAN, Kundennummer, Domain …) → Absender
- **Absender → Kategorie**
- **Absender + Stichwörter → Betreff-Vorlage**, z. B. Stadtwerke + „Jahresabrechnung“ → „Stromabrechnung {Jahr}“
- **Absender + Dokumenttyp → wo das Datum steht**, wenn der Nutzer es im Scan markiert hat: die Beschriftung
  davor oder darüber („erstellt am“), die Stelle auf der Seite nur zum Auswählen bei mehreren Treffern.
  Ohne Beschriftung zählt die Stelle allein, das Datum bleibt dann zur Kontrolle markiert
- **Trennhinweise pro Absender**: typische Seitenzahl je Absender und Dokumenttyp
- Bestätigte Beispiele dienen der KI zusätzlich als Vorlage (Few-Shot): die 3 ähnlichsten abgelegten Dokumente.

Nach dem Ablegen werden alle offenen Dokumente mit den neuen Regeln neu vorgeschlagen. Wurde etwas korrigiert,
prüft die KI die noch unsicheren Dokumente des Stapels erneut.

Die Regeln liegen in einer lesbaren Datei (YAML), sind in der Oberfläche einsehbar, bearbeitbar und löschbar und lassen sich **exportieren und importieren**, z. B. für einen zweiten PC.

### 4.10 Dubletten

- Exakte Dubletten werden über einen Datei- bzw. Seiten-Hash erkannt.
- Inhaltliche Dubletten (dasselbe Papier erneut gescannt) werden über die Ähnlichkeit des OCR-Texts mit einem Archiv-Index erkannt.
- Ergebnis ist **nur eine Warnung** in der Vorschau. Der Nutzer entscheidet.

## 5. Technik

| Baustein | Wahl | Begründung |
|---|---|---|
| Sprache | Python (eingebettet mitgeliefert) | auf dem PC vorhanden, gute PDF/OCR-Bibliotheken |
| Web-Oberfläche | FastAPI-Backend und schlanker HTML/JS-Client | läuft lokal, keine Installation im Browser |
| PDF | PyMuPDF | Seiten rendern, aufteilen, Textebene einfügen |
| OCR | Tesseract, eingebaut in PyMuPDF, mit Sprachpaket `deu` (tessdata_fast) | kein eigenes Programm nötig. `fast` ist 4× schneller als `best` bei gleicher Qualität am Beispiel-Scan (7 s statt 32 s für eine volle Seite). Der Text kommt unsichtbar über das Bild, die Leserichtung wird durch Ausprobieren gefunden |
| Lokale KI | **llama.cpp** (`llama-server`, Vulkan-Build für Intel Arc), mitgeliefert | wie Ollama, aber ohne separate Installation |
| KI-Modell | Qwen3.5-4B, GGUF Q4_K_M (siehe 8) | passt in 16 GB RAM, gutes Deutsch |
| KI-Eingabe | nur **Text** (OCR-Ergebnis), keine Bilder | Bild-Modelle sind auf dieser Hardware zu langsam |
| KI-Ausgabe | strukturiertes JSON (per Grammatik erzwungen) | zuverlässig auswertbar |
| Datenhaltung | SQLite (Warteschlange, Archiv-Index, Dubletten), YAML (Regeln, Einstellungen) | einfach, lokal, ohne Server |
| Paketierung | Installer (Inno Setup ≥ 6.5.2) mit eingebettetem Python 3.13, Sprachpaket, llama-server, C++-Laufzeit **und KI-Modell** (ca. 2,9 GB, eine Setup-Datei). Ohne Administratorrechte, Benutzerdaten bleiben bei Deinstallation. Startsymbol startet den Dienst und öffnet den Browser, ein Tray-Symbol zum Öffnen/Beenden, optional Autostart | „Ein Programm installieren, eins starten“. Komplett offline |

**Gemessene Geschwindigkeit** (Referenz-Hardware): Analyse eines Stapels mit Textebene ca. 0,4 s pro Seite, eigene OCR ca. 3–7 s pro Seite (nur ohne Textebene), KI ca. 6–12 s pro Dokument, nur wenn Regeln nicht reichen. Mit wachsenden Regeln wird es schneller.

**Datenschutz technisch:** Der Server lauscht nur auf `127.0.0.1`. Das Programm greift **nie aufs Netzwerk zu**, denn das KI-Modell ist im Installer enthalten. Logs enthalten keinen Dokumenttext.

## 6. Empfohlene Scanner-Einstellungen (DocAction)

Geprüft am Beispiel-Scan vom 15.12.2026. Der Scanner liefert bereits:

- **PDF**, eine Datei pro Stapel, 300 dpi, Graustufen (JPEG 2000)
- **Duplex**: Leere Rückseiten sind enthalten und werden von BobDerScanmeister entfernt. Lochungen und
  Randstempel auf Rückseiten werden dabei ignoriert.
- **Textebene per OCR** (ABBYY FineReader Engine in DocAction). Sie wird direkt genutzt und bleibt in den
  abgelegten PDFs erhalten. Eine eigene Texterkennung ist nur für Bilder/PDFs ohne Text nötig.

Diese Einstellungen also so lassen und als Zielordner den Eingangsordner eintragen.

## 7. Nicht im Umfang (Version 1)

- Volltextsuche in der Oberfläche (die Windows-Suche findet die Dokumente über die Textebene)
- Erkennung von Fristen und Beträgen
- Mehrere Nutzer oder getrennte Archive pro Person
- Zugriff von Handy oder Tablet, E-Mail-Eingang, Cloud-Anbindung
- Dokumente, die über mehrere Scan-Dateien verteilt sind

## 8. Offene Punkte

Keine offenen Punkte.

Entschieden am 14.12.2026:

- Kategorien: **grob** (siehe 4.6)
- KI-Modell: **im Installer enthalten** (siehe 5)
- Kassenbons: Absender = **Händler**, Betreff = **teuerster Artikel** (siehe 4.4)
- Scanner-Ausgabe: bleibt wie eingestellt (siehe 6), geklärt am 15.12.2026
- Dubletten (4.10): Vergleich über die Menge der Zahlen im Dokument (Jaccard ≥ 0,75), Rückfall über Wörter
  (≥ 0,92). Am Beispiel-Stapel: verschiedene Dokumente höchstens 0,55, derselbe Brief mit 10 % OCR-Fehlern
  mindestens 0,88. Ein Datei-Hash ist nicht nötig: identische Dateien erkennt schon der Stapel-Hash
- Lernen (4.9): Betreff-Vorlagen werden nur gelernt, wenn der Nutzer den Betreff geändert hat
- Absender ist kein Betreff (29.12.2026): Nennt ein Vorschlag nur den Absender, wird er verworfen, egal ob er aus
  Überschrift, KI oder einer gelernten Vorlage stammt; lieber bleibt das Feld leer. Von Hand eingetragen geht es weiterhin
- Trennhinweise (4.9, 16.12.2026): Bob merkt sich die Seitenzahlen der letzten 10 abgelegten Dokumente
  je Absender und Dokumenttyp. Sind mindestens 3 davon da und 80 % gleich lang, gibt das bei
  **unsicheren** Trennstellen eine Stimme von ±1,5: Ist ein Dokument länger als üblich, spricht das
  für eine Trennung nach der üblichen Länge, ist es kürzer, für die Fortsetzung. Sichere und vom Nutzer
  gesetzte Stellen bleiben, die Stelle bleibt zur Kontrolle markiert. Gilt für neue Stapel und für
  offene Stapel, aus denen noch nichts abgelegt ist. Am Beispiel-Stapel ändert sich nach dem Lernen
  nichts an der (richtigen) Aufteilung
- Zusammenführen übertragen (4.9, 29.12.2026): Führt der Nutzer Seiten zusammen, gilt das sofort für ähnliche Seiten
  dahinter im selben Stapel (gemeinsame Wortteile je Seite, nie länger als das Vorbild). Abgelegtes, bearbeitete Dokumente
  und eigene Trennungen bleiben. Für neue Stapel lernt Bob weiterhin die Seitenzahl beim Ablegen
- Beispiele für die KI (4.9, 16.12.2026): Beim Ablegen speichert Bob den Anfang der ersten Seite (450 Zeichen)
  mit Absender, Kategorie und Betreff (die neuesten 500, nur in der lokalen Datenbank). Die KI bekommt die
  3 ähnlichsten (Wort-Überschneidung) mit. Gemessen am Beispiel-Stapel (`tools.bench_fewshot`), je 12 Dokumente:
  ohne Beispiele Absender 9, Kategorie 10, Betreff-Art 7 richtig; mit Beispielen vom selben Absender 12/12/12;
  nur mit Beispielen anderer Absender 10/10/11. Kosten: ca. 40 % mehr Zeit je KI-Anfrage. Weil die KI nur im
  Hintergrund und nur für Unsicheres läuft, ist das eingeschaltet
- KI-Modell: **Qwen3.5-4B** (Q4_K_M, 2,7 GB, Apache-2.0) mit llama.cpp-Vulkan, gemessen am 15.12.2026 auf der
  Referenz-Hardware: ca. 12 s pro Dokument mit integrierter Grafik, 17 s nur CPU. Die Regeln waren am
  Beispiel-Stapel genauer als die KI, deshalb gilt: Regeln zuerst, KI nur für Unsicheres. Bei
  Trennstellen ist die KI nur eine zusätzliche Stimme (±2,5), weil sie gleichartige Dokumente
  (z. B. zwei Lohnsteuerbescheinigungen) nicht zuverlässig trennt
- OCR (16.12.2026): Tesseract aus PyMuPDF mit tessdata_fast. Bei Seiten ohne Text legt Bob eine
  Arbeitskopie mit unsichtbarer Textebene an (das Original im Eingang bleibt unverändert); die Ablage
  übernimmt diese Textebene. Gedrehte Seiten: Erkennung in allen vier Richtungen, bis der Text
  plausibel ist (Anteil echter Wörter ≥ 0,6; auf dem Kopf liegt er bei etwa 0,3)
- OCR (29.12.2026): Erkannte Zeilen kommen am Stück in die Textebene, mit eingebetteter Schrift (ca. 35 KB je PDF),
  damit auch „€“ erhalten bleibt. An nachgebauten Scans gemessen und verworfen: 400 statt 300 dpi beim Lesen
  (40 % langsamer, kaum besser), `best` statt `fast` (nicht besser), Kontrast anheben (deutlich schlechter).

## 9. Meilensteine

| # | Inhalt | Ergebnis |
|---|---|---|
| M1 | Eingang, Vorverarbeitung (Drehung, Leerseiten, OCR), Aufteilen nach Regeln, Web-Vorschau mit Trennmarkern, Ablage, Original verschieben | Stapel lassen sich von Hand korrigiert aufteilen und ablegen |
| M2 | Erkennung von Datum, Absender, Kategorie, Betreff (Regeln + lokale KI), KI bei unsicheren Trennstellen | Vorschläge sind vorausgefüllt |
| M3 | Lernen aus Korrekturen, Regel-Editor, Export/Import, Dubletten-Erkennung, durchsuchbare PDFs, Tastaturkürzel | Altbestand zügig abarbeitbar |
| M4 | Installer mit allen Komponenten inkl. KI-Modell, Ersteinrichtung (Ordner wählen), Tray-Symbol | Auf jedem Windows-PC installierbar |

Getestet wird durchgehend mit den echten Beispiel-Scans in `testdaten/`. Sie bleiben lokal und werden nie eingecheckt.
