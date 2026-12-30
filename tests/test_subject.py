"""Der Absender darf nicht als Betreff vorgeschlagen werden."""
import pymupdf
import pytest

from bob import config, db, rules, service
from bob.analysis import ai, recognize
from bob.analysis.pages import analyze_document
from tests.conftest import make_letter_pdf

CATS = config.DEFAULT_CATEGORIES


def letter(logo, sender="Telekom Deutschland GmbH", subject=(), body="anbei erhalten Sie weitere Informationen."):
    return [(330, 60, logo, 22),
            (60, 140, f"{sender} · Musterweg 1 · 12345 Musterstadt", 7),
            (60, 160, "Herrn"), (60, 172, "Max Mustermann"), (60, 184, "Beispielstr. 5"), (60, 196, "54321 Beispielstadt"),
            (400, 220, "Musterstadt, den 03.02.2025"),
            *subject,
            (60, 320, "Sehr geehrter Herr Mustermann,"), (60, 340, body), (60, 352, "Bitte lesen Sie alles in Ruhe durch.")]


def recognized(tmp_path, page, known=None, learned=None):
    s = config.Settings()
    with pymupdf.open(make_letter_pdf(tmp_path / "s.pdf", [page])) as doc:
        return recognize.recognize(analyze_document(doc, s.blank_ink_ratio, s.blank_margin), CATS, known or {}, learned)


@pytest.mark.parametrize("subject, sender, expected", [
    ("Telekom", "Telekom Deutschland GmbH", True),
    ("Ihre Telekom", "Telekom Deutschland GmbH", True),
    ("Telekom 2025", "Telekom", True),
    ("Te1ekom Deutschland", "Telekom Deutschland GmbH", True),
    ("Landesamt für Finanzen (LfF)", "Landesamt für Finanzen", True),
    ("LfF", "Landesamt für Finanzen", True),
    ("KIT", "Karlsruher Institut für Technologie", True),
    ("Schreiben der Stadtwerke", "Stadtwerke Köln", True),
    ("Telekom Mobilfunkrechnung", "Telekom", False),
    ("Mobilfunkrechnung", "Telekom", False),
    ("Miete 2025", "Mieterverein Köln", False),
    ("Brief", "Stadtwerke Köln", False),
    ("", "Telekom", False),
    ("Telekom", "", False),
])
def test_only_sender(subject, sender, expected):
    assert rules.only_sender(subject, [sender]) is expected


@pytest.mark.parametrize("logo", ["Telekom", "Telekom Deutschland", "Erleben, was verbindet"])
def test_logo_is_not_the_subject(tmp_path, logo):
    r = recognized(tmp_path, letter(logo))
    assert r.sender == "Telekom Deutschland GmbH"
    assert r.subject == "" and "subject" in r.unsure


def test_line_above_greeting_is_the_subject(tmp_path):
    r = recognized(tmp_path, letter("Telekom", subject=[(60, 290, "Umstellung Ihres Anschlusses auf Glasfaser")]))
    assert r.subject == "Umstellung Ihres Anschlusses auf Glasfaser" and r.hints["subject"] == "Betreffzeile"
    r = recognized(tmp_path, letter("Telekom", subject=[(60, 278, "Kundennummer: 4711 0815"),
                                                        (60, 290, "Änderung der Bankverbindung zum 1. März")]))
    assert r.subject == "Änderung der Bankverbindung"


def test_heading_below_address_is_still_used(tmp_path):
    r = recognized(tmp_path, letter("Telekom", subject=[(60, 250, "Wichtige Hinweise zum Umzug", 14)]))
    assert r.subject == "Wichtige Hinweise zum Umzug" and r.hints["subject"] == "Überschrift"


def test_letterhead_without_address(tmp_path):
    """Kein Anschriftenfeld: Absender mit Kürzel in Klammern oder über zwei Zeilen."""
    body = [(60, 300 + 12 * i, "Dies ist normaler Text im Dokument.") for i in range(6)]
    r = recognized(tmp_path, [(60, 60, "Landesamt für Finanzen (LfF)", 16), *body])
    assert r.sender == "Landesamt für Finanzen" and r.subject == ""
    r = recognized(tmp_path, [(60, 60, "Karlsruher Institut für", 16), (60, 78, "Technologie (KIT)", 16),
                              (60, 200, "Merkblatt zur Einschreibung", 14), *body])
    assert r.sender == "Karlsruher Institut für Technologie" and r.subject == "Merkblatt zur Einschreibung"


def test_learned_spelling_is_not_the_subject(tmp_path):
    learned = rules.Rules(senders=[rules.SenderRule("Rundfunk", aliases=["ARD ZDF Beitragsservice"])])
    body = [(60, 300 + 12 * i, "Dies ist normaler Text im Dokument.") for i in range(6)]
    r = recognized(tmp_path, [(60, 60, "ARD ZDF Beitragsservice", 16), *body], learned=learned)
    assert r.sender == "Rundfunk" and r.subject == ""


def test_sender_is_not_learned_as_template_and_old_ones_are_ignored():
    r = rules.Rules()
    auto = {"raw_sender": "Telekom Deutschland GmbH", "subject": "", "doc_type": "Rechnung", "ctx": {}}
    r.learn({"sender": "Telekom", "category": "Wohnen", "subject": "Telekom"}, auto, set())
    assert r.senders[0].subjects == {}
    r.senders[0].subjects["Rechnung"] = {"template": "Telekom", "count": 4}
    assert r.subject_for("Telekom", "Rechnung", {}) is None
    r.learn({"sender": "Telekom", "category": "Wohnen", "subject": "Mobilfunk"}, auto, set())
    assert r.subject_for("Telekom", "Rechnung", {}) == "Mobilfunk"


def batch(folders, page):
    batch_id = service.register(make_letter_pdf(folders[0] / "s.pdf", [page]))
    service.analyze(batch_id)
    return batch_id


@pytest.fixture
def ki(monkeypatch):
    answer = {"sender": "", "category": "", "subject": ""}
    monkeypatch.setattr(service, "ki_active", lambda: True)
    monkeypatch.setattr(ai, "suggest_fields", lambda *a, **k: dict(answer))
    return answer


def test_ki_answer_with_sender_as_subject_is_dropped(folders, ki):
    ki.update(sender="Telekom", subject="Telekom")
    b = batch(folders, letter("Telekom", subject=[(60, 290, "Umstellung auf Glasfaser")]))
    service.ki_step(b)
    d = db.get(b)["docs"]["0"]
    assert d["subject"] == "Umstellung auf Glasfaser" and d["ki"] == "fertig"


def test_ki_subject_with_topic_is_used(folders, ki):
    ki.update(subject="Telekom Glasfaseranschluss")
    b = batch(folders, letter("Telekom"))
    service.ki_step(b)
    assert db.get(b)["docs"]["0"]["subject"] == "Telekom Glasfaseranschluss"


def test_subject_is_replaced_when_user_enters_that_sender(folders):
    body = [(60, 300 + 12 * i, "Dies ist normaler Text im Dokument.") for i in range(6)]
    b = batch(folders, [(60, 60, "Seite für Mitglieder"), (60, 180, "Gartenfreunde Nord", 16),
                        (60, 220, "Einladung zum Sommerfest", 14), *body])
    assert db.get(b)["docs"]["0"]["subject"] == "Gartenfreunde Nord"
    d = service.set_fields(b, "0", {"sender": "Gartenfreunde Nord"})["docs"]["0"]
    assert d["subject"] == "Einladung zum Sommerfest" and "subject" in d["unsure"]


def test_users_own_subject_stays(folders):
    b = batch(folders, letter("Telekom"))
    service.set_fields(b, "0", {"subject": "Telekom"})
    d = service.set_fields(b, "0", {"sender": "Telekom"})["docs"]["0"]
    assert d["subject"] == "Telekom"


def test_examples_do_not_show_sender_as_subject():
    ex = {"excerpt": "Text", "sender": "Telekom", "category": "Wohnen", "subject": "Telekom"}
    assert "betreff" not in ai.examples_block([ex])
    assert "betreff: 'Mobilfunk'" in ai.examples_block([{**ex, "subject": "Mobilfunk"}])
