"""Trennhinweise pro Absender: gelernte Seitenzahl hilft bei unsicheren Trennstellen."""
import shutil
from pathlib import Path

import pytest

from bob import db, rules, service
from bob.analysis import split
from tests.conftest import SAMPLE, make_letter_pdf


@pytest.fixture(autouse=True)
def fresh_rules():
    rules.reset_cache()
    yield
    rules.reset_cache()


# --------------------------------------------------------------------------- Bausteine

def test_typical_pages_needs_agreement():
    r = rules.Rules()
    r.learn({"sender": "Stadtwerke", "category": "Wohnen", "subject": "x"}, {}, set())
    for n in (2, 2):
        r.learn_pages("Stadtwerke", "Rechnung", n)
    rule = r.find("Stadtwerke")
    assert rule.typical_pages("Rechnung") is None           # erst zweimal gesehen
    r.learn_pages("Stadtwerke", "Rechnung", 2)
    assert rule.typical_pages("Rechnung") == 2
    r.learn_pages("Stadtwerke", "Rechnung", 3)               # 3 von 4 gleich: unter 80 %
    assert rule.typical_pages("Rechnung") is None
    for _ in range(12):
        r.learn_pages("Stadtwerke", "Rechnung", 1)
    assert rule.pages["Rechnung"] == [1] * rules.PAGES_KEEP  # nur die letzten zehn zählen
    assert rule.typical_pages("Rechnung") == 1
    assert rule.typical_pages("") is None


def test_pages_roundtrip_and_merge():
    r = rules.Rules()
    r.learn({"sender": "A", "subject": "x"}, {}, set())
    r.learn_pages("A", "", 2)
    back = rules.parse(rules.dump(r))
    assert back.find("A").pages == {"*": [2]}
    other = rules.parse(rules.dump(r))
    other.find("A").pages["*"] = [2, 2]
    merged = rules.merge(back, other)
    assert merged.find("A").typical_pages("") == 2
    assert rules.clean_pages({"x": [1, "2", -1, "a"], "y": "kaputt"}) == {"x": [1, 2]}


def entry(score, split_before, user=False):
    return {"blank": False, "rotate": 0, "split_before": split_before, "score": score,
            "unsure": abs(score) < split.UNSURE_BELOW, "reasons": [], **({"user": True} if user else {})}


def test_hint_splits_too_long_and_joins_too_short():
    first = {"blank": False, "rotate": 0, "split_before": True, "score": None, "unsure": False, "reasons": []}
    # 0 1 | 2 3 4 5: erstes Dokument zu kurz? nein, zu lang ist das zweite (4 statt 2)
    layout = [dict(first), entry(-1, False), entry(1, True), entry(-1, False), entry(-1, False), entry(-1, False)]
    changed = split.apply_length_hints(layout, lambda g: (2, "X: meist 2 Seiten"))
    assert split.groups(layout) == [[0, 1], [2, 3], [4, 5]]
    assert changed == [4]
    assert layout[4]["reasons"][-1] == "+1.5 X: meist 2 Seiten" and layout[4]["unsure"]

    # zu kurz: 0 | 1 2 -> unsichere Trennung vor 1 wird zurückgenommen
    layout = [dict(first), entry(1, True), entry(-1, False)]
    split.apply_length_hints(layout, lambda g: (3, "X: meist 3 Seiten"))
    assert split.groups(layout) == [[0, 1, 2]]


def test_hint_leaves_sure_and_user_boundaries_alone():
    first = {"blank": False, "rotate": 0, "split_before": True, "score": None, "unsure": False, "reasons": []}
    # Stelle nach der üblichen Länge ist sicher "Fortsetzung": das Dokument ist eben länger,
    # weiter hinten wird nicht geraten
    layout = [dict(first), entry(-5, False), entry(-1, False)]
    assert split.apply_length_hints(layout, lambda g: (1, "X")) == []
    # vom Nutzer gesetzt: bleibt
    layout = [dict(first), entry(-1, False, user=True), entry(-1, False)]
    assert split.apply_length_hints(layout, lambda g: (1, "X")) == []
    assert split.groups(layout) == [[0, 1, 2]]
    # ein zweiter Durchlauf ändert nichts mehr (jede Stelle nur einmal)
    layout = [dict(first), entry(-1, False), entry(-1, False)]
    assert split.apply_length_hints(layout, lambda g: (1, "X")) == [1, 2]
    assert split.apply_length_hints(layout, lambda g: (1, "X")) == []


# --------------------------------------------------------------------------- Ablauf

def statement(n):
    """Verbrauchsabrechnung ohne Anschriftenfeld und ohne Seitenzahlen: Trennung ist unsicher."""
    first = [(60, 60, "Stadtwerke Musterstadt"), (60, 120, "Verbrauchsabrechnung"),
             (60, 160, f"Abrechnungszeitraum {n}. Quartal, Zählernummer 4711-{n}"),
             (60, 800, "Stadtwerke Musterstadt GmbH · www.stadtwerke-muster.de")]
    follow = [(60, 100, "Weitere Erläuterungen zu den Positionen der Abrechnung."),
              (60, 120, "Die Beträge wurden wie vereinbart berechnet.")]
    return [first, follow]


def test_learned_page_count_splits_open_and_new_batches(folders):
    inbox, arch = folders
    # Altbestand: ein Stapel mit zwei Abrechnungen à 2 Seiten, vor dem Lernen eingelesen
    old = service.register(make_letter_pdf(inbox / "alt.pdf", statement(1) + statement(2)))
    service.analyze(old)
    assert len(db.get(old)["docs"]) == 1                     # ohne Wissen: ein Dokument mit 4 Seiten

    fields = {"sender": "Stadtwerke Musterstadt", "category": "Wohnen", "subject": "Verbrauchsabrechnung"}
    for n in range(3):
        b = service.register(make_letter_pdf(inbox / f"s{n}.pdf", statement(n + 3)))
        service.analyze(b)
        key = next(iter(db.get(b)["docs"]))
        service.set_fields(b, key, {**fields, "date": "2025-01-0" + str(n + 1)})
        service.file_doc(b, key)

    rule = rules.load().find("Stadtwerke Musterstadt")
    assert rule.typical_pages(next(iter(rule.pages))) == 2

    # der offene Stapel wurde nach dem Lernen neu aufgeteilt
    b = db.get(old)
    assert [d["pages"] for d in b["docs"].values()] == [[0, 1], [2, 3]]
    assert any("meist 2 Seiten" in r for r in b["layout"][2]["reasons"])
    assert b["layout"][2]["unsure"]                          # bleibt zur Kontrolle markiert

    # ein neuer Stapel wird gleich richtig aufgeteilt
    new = service.register(make_letter_pdf(inbox / "neu.pdf", statement(7) + statement(8) + statement(9)))
    service.analyze(new)
    assert [d["pages"] for d in db.get(new)["docs"].values()] == [[0, 1], [2, 3], [4, 5]]


@pytest.mark.skipif(not SAMPLE.exists(), reason="Beispiel-Scan fehlt (testdaten/)")
def test_real_sample_still_splits_right_after_learning(folders):
    inbox, _arch = folders
    expected = [[0], [2], [4], [6], [8], [10], [12], [14], [16], [18, 19], [20], [22, 23, 24]]
    first = service.register(Path(shutil.copy(SAMPLE, inbox / "a.pdf")))
    service.analyze(first)
    assert [d["pages"] for d in db.get(first)["docs"].values()] == expected
    for key in list(db.get(first)["docs"]):
        service.file_doc(first, key)
    learned = rules.load()
    assert any(r.typical_pages(t) for r in learned.senders for t in r.pages)

    again = service.register(Path(shutil.copy(SAMPLE, inbox / "b.pdf")))
    service.analyze(again)
    b = db.get(again)
    assert [d["pages"] for d in b["docs"].values()] == expected
