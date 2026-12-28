import shutil

import pymupdf
import pytest
from fastapi.testclient import TestClient

from bob import archive_index, db, rules, service
from bob.server import app
from tests.conftest import SAMPLE, follow_page, letter_first_page, make_letter_pdf


@pytest.fixture(autouse=True)
def fresh_rules():
    rules.reset_cache()
    yield
    rules.reset_cache()


def scan(inbox, name, sender, date, extra=()):
    return make_letter_pdf(inbox / name, [letter_first_page(sender, date) + list(extra)])


def file_first(batch_id, **fields):
    key = next(iter(db.get(batch_id)["docs"]))
    if fields:
        service.set_fields(batch_id, key, fields)
    return service.file_doc(batch_id, key)["docs"][key]


# --------------------------------------------------------------------------- Bausteine

def test_extract_identifiers():
    text = ("www.stadtwerke-muster.de · info@stadtwerke-muster.de · kunde@gmail.com\n"
            "IBAN DE89 3704 0044 0532 0130 00 · USt-IdNr. DE123456789 · Gläubiger-ID DE98ZZZ09999999999")
    ids = rules.extract_identifiers(text)
    assert "stadtwerke-muster.de" in ids
    assert "gmail.com" not in ids
    assert "DE89370400440532013000" in ids
    assert "DE123456789" in ids
    assert "DE98ZZZ09999999999" in ids


def test_templates():
    ctx = {"zeitraum": "2020-04", "jahr": "2020"}
    assert rules.make_template("Gehaltsabrechnung 2020-04", ctx) == "Gehaltsabrechnung {zeitraum}"
    assert rules.make_template("Steuer 2020", ctx) == "Steuer {jahr}"
    assert rules.fill_template("Gehaltsabrechnung {zeitraum}", {"zeitraum": "2021-07"}) == "Gehaltsabrechnung 2021-07"
    assert rules.fill_template("Abrechnung {zeitraum}", {"jahr": "2021"}) is None


def test_learn_alias_category_template_and_block_shared_identifier():
    r = rules.Rules()
    auto = {"raw_sender": "LfF", "doc_type": "Gehaltsabrechnung", "ctx": {"zeitraum": "2020-04", "jahr": "2020"}}
    final = {"sender": "Landesamt für Finanzen", "category": "Arbeit", "subject": "Gehalt 2020-04"}
    r.learn(final, auto, {"lff-rlp.de", "DE11111111111111111111"})
    rule = r.find("LfF")
    assert rule.name == "Landesamt für Finanzen" and rule.category == "Arbeit"
    assert rule.subjects["Gehaltsabrechnung"]["template"] == "Gehalt {zeitraum}"
    assert r.subject_for("LfF", "Gehaltsabrechnung", {"zeitraum": "2021-01"}) == "Gehalt 2021-01"
    # Unveränderter Betreff: keine Vorlage (sonst würde z. B. "Anmeldung" auch für eine "Abmeldung" gelten)
    r.learn({"sender": "LfF", "category": "Arbeit", "subject": "SV-Meldung Anmeldung"},
            {"raw_sender": "LfF", "doc_type": "SV-Meldung", "subject": "SV-Meldung Anmeldung", "ctx": {}}, set())
    assert "SV-Meldung" not in r.find("LfF").subjects
    # Dieselbe IBAN bei einem anderen Absender (die eigene): wird gesperrt
    r.learn({"sender": "Sparkasse", "category": "Finanzen", "subject": "Kontoauszug"}, {}, {"DE11111111111111111111"})
    assert "DE11111111111111111111" in r.blocked_identifiers
    assert r.find("Landesamt für Finanzen").identifiers == ["lff-rlp.de"]
    assert r.find("Sparkasse").identifiers == []


def test_rules_roundtrip_and_merge():
    r = rules.Rules()
    r.learn({"sender": "A", "category": "Wohnen", "subject": "X"}, {"raw_sender": "A GmbH"}, {"a.de"})
    again = rules.parse(rules.dump(r))
    assert again == r
    other = rules.Rules()
    other.learn({"sender": "A", "category": "Finanzen", "subject": "Y"}, {"raw_sender": "A AG"}, {"a-ag.de"})
    other.learn({"sender": "B", "category": "Arbeit", "subject": "Z"}, {}, set())
    merged = rules.merge(again, other)
    a = merged.find("A")
    assert a.category == "Finanzen" and set(a.aliases) == {"A GmbH", "A AG"} and set(a.identifiers) == {"a.de", "a-ag.de"}
    assert merged.find("B") is not None


# --------------------------------------------------------------------------- Lernen im Ablauf

def test_correction_is_learned_and_applied_to_next_scan(folders):
    inbox, arch = folders
    b1 = service.register(scan(inbox, "1.pdf", "Stadtwerke Musterstadt", "03.02.2025",
                               [(60, 800, "www.stadtwerke-muster.de")]))
    service.analyze(b1)
    assert db.get(b1)["docs"]["0"]["sender"] == "Stadtwerke Musterstadt"
    file_first(b1, sender="Stadtwerke", category="Wohnen", subject="Rechnung Strom")

    learned = rules.load().find("Stadtwerke")
    assert learned.aliases == ["Stadtwerke Musterstadt"]
    assert learned.identifiers == ["stadtwerke-muster.de"]
    assert learned.category == "Wohnen"

    # Nächster Brief: gleiche Schreibweise -> gelernter Name, Kategorie und Betreff-Vorlage
    b2 = service.register(scan(inbox, "2.pdf", "Stadtwerke Musterstadt", "03.03.2025"))
    service.analyze(b2)
    d = db.get(b2)["docs"]["0"]
    assert (d["sender"], d["category"], d["subject"]) == ("Stadtwerke", "Wohnen", "Rechnung Strom")
    assert d["hints"]["sender"] == "gelernter Absender"
    assert d["hints"]["category"] == "gelernt"
    assert d["hints"]["subject"] == "gelernte Vorlage"
    assert not d["unsure"]


def test_identifier_recognizes_sender_without_name(folders):
    inbox, _ = folders
    b1 = service.register(scan(inbox, "1.pdf", "Hausverwaltung Sonnenschein", "03.02.2025",
                               [(60, 800, "www.sonnenschein-hv.de")]))
    service.analyze(b1)
    file_first(b1, category="Wohnen", subject="Brief")
    # Brief ohne Briefkopf und Rücksendezeile, nur mit der Webadresse in der Fußzeile
    pdf = make_letter_pdf(inbox / "2.pdf", [[(60, 160, "Herrn"), (60, 172, "Max Mustermann"), (60, 196, "54321 Ort"),
                                            (60, 300, "anbei die Unterlagen."), (60, 800, "www.sonnenschein-hv.de")]])
    b2 = service.register(pdf)
    service.analyze(b2)
    d = db.get(b2)["docs"]["0"]
    assert d["sender"] == "Hausverwaltung Sonnenschein"
    assert d["hints"]["sender"] == "Merkmal sonnenschein-hv.de"


def test_open_docs_follow_a_correction(folders):
    inbox, _ = folders
    b1 = service.register(scan(inbox, "1.pdf", "LfF", "03.02.2025"))
    b2 = service.register(scan(inbox, "2.pdf", "LfF", "04.02.2025"))
    service.analyze(b1)
    service.analyze(b2)
    service.set_fields(b2, "0", {"subject": "Mein eigener Betreff"})
    file_first(b1, sender="Landesamt für Finanzen", category="Arbeit", subject="Brief")
    d = db.get(b2)["docs"]["0"]
    assert d["sender"] == "Landesamt für Finanzen"          # automatisch nachgezogen
    assert d["category"] == "Arbeit"
    assert d["subject"] == "Mein eigener Betreff"           # selbst Geändertes bleibt


def test_renaming_rule_via_api_keeps_old_name_as_alias(folders):
    inbox, _ = folders
    b1 = service.register(scan(inbox, "1.pdf", "Stadtwerke", "03.02.2025"))
    service.analyze(b1)
    file_first(b1, category="Wohnen", subject="Brief")
    client = TestClient(app)
    rule = client.get("/api/rules").json()["senders"][0]
    res = client.put("/api/rules/senders/Stadtwerke", json={**rule, "name": "Stadtwerke Muster"})
    assert res.status_code == 200
    assert client.get("/api/rules/export").text.count("Stadtwerke Muster") == 1
    imported = client.post("/api/rules/import", json={"yaml": "senders:\n- name: Neu\n  category: Arbeit\n"}).json()
    assert {s["name"] for s in imported["senders"]} == {"Stadtwerke Muster", "Neu"}
    assert client.post("/api/rules/import", json={"yaml": "[kaputt"}).status_code == 422
    assert client.delete("/api/rules/senders/Neu").status_code == 200
    assert [s["name"] for s in client.get("/api/rules").json()["senders"]] == ["Stadtwerke Muster"]


# --------------------------------------------------------------------------- Dubletten

def test_duplicate_warning_after_filing(folders):
    inbox, _ = folders
    letter = letter_first_page("Stadtwerke", "03.02.2025") + [
        (60, 400, "Kundennummer 4711 0815 · Rechnungsnummer 2025-00042 · Zählernummer 99887766"),
        (60, 420, "Verbrauch 3.214 kWh · Betrag 1.024,17 EUR · Abschlag 85,00 EUR ab 01.04.2025")]
    b1 = service.register(make_letter_pdf(inbox / "1.pdf", [letter]))
    service.analyze(b1)
    assert db.get(b1)["docs"]["0"]["duplicates"] == []
    file_first(b1, category="Wohnen", subject="Rechnung")
    # Dasselbe Papier noch einmal gescannt (andere Datei)
    again = [(x, y + 0.5, t) for x, y, t in letter]
    b2 = service.register(make_letter_pdf(inbox / "2.pdf", [again]))
    service.analyze(b2)
    dups = db.get(b2)["docs"]["0"]["duplicates"]
    assert len(dups) == 1 and dups[0]["path"].endswith("250203 Rechnung.pdf")
    # Anderer Brief desselben Absenders: keine Dublette
    other = letter_first_page("Stadtwerke", "03.03.2025") + [
        (60, 400, "Kundennummer 4711 0815 · Rechnungsnummer 2025-00077 · Zählernummer 99887766"),
        (60, 420, "Verbrauch 2.877 kWh · Betrag 911,40 EUR · Abschlag 79,00 EUR ab 01.05.2025")]
    b3 = service.register(make_letter_pdf(inbox / "3.pdf", [other]))
    service.analyze(b3)
    assert db.get(b3)["docs"]["0"]["duplicates"] == []


def test_archive_index_picks_up_external_files(folders, tmp_path):
    _, arch = folders
    (arch / "Finanzen" / "Bank").mkdir(parents=True)
    pdf = make_letter_pdf(arch / "Finanzen" / "Bank" / "alt.pdf", [follow_page()])
    assert archive_index.refresh(str(arch)) == 1
    assert archive_index.refresh(str(arch)) == 0      # unverändert: nicht erneut gelesen
    assert archive_index.count() == 1
    pdf.unlink()
    archive_index.refresh(str(arch))
    assert archive_index.count() == 0


@pytest.mark.skipif(not SAMPLE.exists(), reason="echter Beispiel-Scan fehlt")
def test_real_sample_no_false_duplicates_and_rescan_detected(folders):
    """Die 7 fast gleichen Lohnsteuerbescheinigungen sind keine Dubletten voneinander,
    derselbe Stapel ein zweites Mal eingelesen dagegen schon."""
    inbox, _ = folders
    shutil.copy(SAMPLE, inbox / "a.pdf")
    b1 = service.register(inbox / "a.pdf")
    service.analyze(b1)
    for key in db.get(b1)["docs"]:
        service.file_doc(b1, key)
    shutil.copy(SAMPLE, inbox / "b.pdf")
    b2 = service.register(inbox / "b.pdf")
    service.analyze(b2)
    docs = db.get(b2)["docs"]
    filed = {k: d["filed"] for k, d in db.get(b1)["docs"].items()}
    for key, d in docs.items():
        assert [x["path"] for x in d["duplicates"]][:1] == [filed[key]], key
    # Gelernt: alle Absender mit ihrer Kategorie
    assert {r.name for r in rules.load().senders} == {"Landesamt für Finanzen", "Karlsruher Institut für Technologie"}
    with pymupdf.open(filed["0"]) as doc:
        assert doc.page_count == 1


# --------------------------------------------------------------------------- Neue Analyse nach dem Ablegen

def batch_of(inbox, *first_pages):
    b = service.register(make_letter_pdf(inbox / "stapel.pdf", list(first_pages)))
    service.analyze(b)
    assert len(db.get(b)["docs"]) == len(first_pages)
    return b


def lff(day):
    return letter_first_page("LfF", f"{day:02d}.02.2025", "Seite 1 von 1")


def file_with(b, key, **fields):
    service.set_fields(b, key, fields)
    service.file_doc(b, key)


def test_correction_wins_over_earlier_uncorrected_filing(folders):
    inbox, _ = folders
    b = batch_of(inbox, lff(3), lff(4), lff(5))
    file_with(b, "0", category="Arbeit")                    # Absender "LfF" übersehen
    file_with(b, "1", sender="Landesamt für Finanzen")
    d = db.get(b)["docs"]["2"]
    assert (d["sender"], d["category"]) == ("Landesamt für Finanzen", "Arbeit")
    assert "sender" not in d["unsure"]
    assert [(r.name, r.aliases, r.count) for r in rules.load().senders] == [("Landesamt für Finanzen", ["LfF"], 2)]


def test_established_or_merely_mentioned_sender_is_not_taken_over():
    r = rules.Rules(senders=[rules.SenderRule("Sparkasse", count=rules.ESTABLISHED), rules.SenderRule("ADAC", count=1)])
    r.learn({"sender": "Deka"}, {"raw_sender": "Sparkasse"}, set(), renamed=True)
    r.learn({"sender": "Autohaus"}, {"raw_sender": "ADAC"}, set())   # nur im Text erwähnt, kein Briefkopf
    assert r.find("Sparkasse").name == "Sparkasse" and r.find("ADAC").name == "ADAC"


def test_correction_from_letterhead_only_is_applied(folders):
    """Zweizeiliger Briefkopf ohne Rücksendezeile: der Name steht so nicht am Stück im Text."""
    def page(day):
        return [(60, 50, "Institut für"), (400, 56, "Zimmer"), (60, 62, "Beispiele Musterstadt"),
                (400, 200, f"Musterstadt, den {day:02d}.02.2025"), (60, 300, "Ihre Unterlagen"),
                (60, 320, "Sehr geehrter Herr Mustermann,"), (270, 820, "Seite 1 von 1")]
    inbox, _ = folders
    b = batch_of(inbox, page(3), page(4))
    file_with(b, "0", sender="IBM", category="Arbeit", subject="Brief")
    d = db.get(b)["docs"]["1"]
    assert d["sender"] == "IBM" and "sender" not in d["unsure"]


def test_ki_checks_unsure_docs_again_after_correction(folders, monkeypatch):
    inbox, _ = folders
    asked = []

    def suggest(_llm, _text, _cats, _known, by_rules, examples=None):
        asked.append((by_rules, len(examples)))
        return {"sender": "", "category": "", "subject": "KI-Betreff"}
    monkeypatch.setattr(service, "ki_active", lambda: True)
    monkeypatch.setattr(service.ai, "suggest_fields", suggest)
    b = batch_of(inbox, lff(3), lff(4))
    while db.get(b)["ki_pending"]:
        service.ki_step(b)
    assert db.get(b)["docs"]["1"]["subject"] == "KI-Betreff"
    asked.clear()
    file_with(b, "0", sender="Landesamt", category="Arbeit")
    assert db.get(b)["ki_pending"] == 1
    service.ki_step(b)
    d = db.get(b)["docs"]["1"]
    assert asked[0][1] == 1 and "subject" not in asked[0][0]
    assert "subject" in d["unsure"] and d["hints"]["subject"] == "KI"   # bestätigt sich nicht selbst


def test_misread_name_is_the_same_sender(folders):
    inbox, _ = folders
    pages = [letter_first_page(n, f"0{i}.02.2025", "Seite 1 von 1") for i, n in
             enumerate(("Deutsche Telekom GmbH", "Deutsche Te1ekom GmbH", "Deutsche TelekomGmbH", "Volksbank Aalen"), 3)]
    b = batch_of(inbox, *pages)
    file_with(b, "0", sender="Telekom", category="Wohnen")
    docs = db.get(b)["docs"]
    assert [docs[k]["sender"] for k in "123"] == ["Telekom", "Telekom", "Volksbank Aalen"]
    r = rules.Rules(senders=[rules.SenderRule("Volksbank Aalen")])
    assert r.find("Volksbank Ahlen") is None


def test_wrong_ki_sender_is_corrected_in_other_docs(folders, monkeypatch):
    """Kein Absender lesbar, die KI rät überall denselben falschen Namen."""
    def page(day):
        return [(400, 200, f"Musterstadt, den {day:02d}.02.2025"), (60, 300, "anbei die Unterlagen zu dem Vorgang."),
                (60, 320, "Sehr geehrter Herr Mustermann,"), (270, 820, "Seite 1 von 1")]
    inbox, _ = folders
    monkeypatch.setattr(service, "ki_active", lambda: True)
    monkeypatch.setattr(service.ai, "suggest_fields", lambda *a, **k: {
        "sender": "Falsch AG", "category": "Finanzen", "subject": "Brief"})
    b = batch_of(inbox, page(3), page(4), page(5))
    while db.get(b)["ki_pending"]:
        service.ki_step(b)
    assert {d["sender"] for d in db.get(b)["docs"].values()} == {"Falsch AG"}
    service.set_fields(b, "2", {"sender": "Eigener Name"})
    file_with(b, "0", sender="Richtig", category="Wohnen")
    while db.get(b)["ki_pending"]:                          # die KI rät erneut dasselbe
        service.ki_step(b)
    docs = db.get(b)["docs"]
    assert docs["1"]["sender"] == "Richtig" and "sender" in docs["1"]["unsure"]
    assert docs["2"]["sender"] == "Eigener Name"
    assert rules.load().find("Falsch AG") is None           # Rateversuch der KI wird keine Schreibweise
