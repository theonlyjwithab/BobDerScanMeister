"""Einmal zusammenführen: ähnliche Seiten dahinter im Stapel folgen."""
import random

import pytest
from fastapi.testclient import TestClient

from bob import db, rules, service
from bob.server import app
from tests.conftest import letter_first_page, make_letter_pdf

SHOPS = ("Bäckerei Schmidt", "Supermarkt Nord", "Tankstelle Süd", "Apotheke Markt", "Buchhandlung Lesezeichen",
         "Stadtwerke Abschlag", "Versicherung Beitrag", "Gehalt Arbeitgeber", "Miete Hausverwaltung", "Sportverein",
         "Mobilfunk Rechnung", "Streaming Abonnement", "Baumarkt Hammer", "Drogerie Sauber", "Restaurant Krone")


@pytest.fixture(autouse=True)
def fresh_rules():
    rules.reset_cache()
    yield
    rules.reset_cache()


def bookings(seed, n, y=300):
    rnd = random.Random(seed)
    return [(60, y + 15 * i, f"{rnd.randint(1, 28):02}.03. {s} {rnd.randint(1, 900)},{rnd.randint(10, 99)}")
            for i, s in enumerate(rnd.sample(SHOPS, n))]


def front(n):
    """Mit Anschriftenfeld: Vorderseiten werden sicher getrennt."""
    return [(60, 60, "Sparkasse Musterstadt"), (400, 60, f"Kontoauszug {n}/2022"), (60, 160, "Herrn"),
            (60, 172, "Max Mustermann"), (60, 184, "Beispielstr. 5"), (60, 196, "54321 Beispielstadt"),
            (60, 270, "Buchungstag Wertstellung Verwendungszweck Betrag"), *bookings(n, 4 + n % 5),
            (60, 700, "Alter Kontostand Neuer Kontostand")]


def back(n):
    """Rückseite, die Bob fälschlich für einen Anfang hält (Seite 1 von 1)."""
    return [(60, 60, "Übertrag von der Vorderseite"), (60, 90, "Fortsetzung Umsätze"), *bookings(n + 100, 3 + n % 4, 120),
            (60, 600, "Bitte prüfen Sie den Auszug, Einwendungen innerhalb von sechs Wochen."),
            (60, 620, "Guthaben sind als Einlagen nach dem Einlagensicherungsgesetz entschädigungsfähig."),
            (270, 820, "Seite 1 von 1")]


def scan(inbox, pages):
    b = service.register(make_letter_pdf(inbox / "scan.pdf", pages))
    service.analyze(b)
    return b


def change(b, **splits):
    layout = [{k: l[k] for k in ("blank", "rotate", "split_before")} for l in db.get(b)["layout"]]
    for i, v in splits.items():
        layout[int(i[1:])]["split_before"] = v
    r = TestClient(app).put(f"/api/batches/{b}/layout", json={"layout": layout})
    assert r.status_code == 200
    return r.json()


def groups(b):
    return [d["pages"] for d in db.get(b)["docs"].values()]


def test_one_merge_joins_all_following_statements(folders):
    inbox, _ = folders
    b = scan(inbox, [p for n in range(1, 11) for p in (front(n), back(n))])
    assert groups(b) == [[i] for i in range(20)]
    res = change(b, p1=False)
    assert res["auto_joined"] == list(range(3, 20, 2))
    assert groups(b) == [[i, i + 1] for i in range(0, 20, 2)]
    assert res["layout"][3]["unsure"] and res["layout"][3]["reasons"][-1] == "wie von dir zusammengeführt"

    # Rückgängig in der Meldung: nur die eigene Zusammenführung bleibt, und nichts wird erneut übertragen
    res = change(b, **{f"p{i}": True for i in res["auto_joined"]})
    assert res["auto_joined"] == [] and groups(b) == [[0, 1]] + [[i] for i in range(2, 20)]
    # eigene Trennungen bleiben auch beim nächsten Zusammenführen
    assert change(b, p3=False)["auto_joined"] == []


def test_missing_back_and_other_letters_stay_separate(folders):
    inbox, _ = folders
    b = scan(inbox, [front(1), back(1), front(2), front(3), back(3), letter_first_page("Stadtwerke", "03.02.2025"),
                     back(4), front(5), letter_first_page("Finanzamt", "03.04.2025"), front(6), back(6)])
    change(b, p1=False)
    assert groups(b) == [[0, 1], [2], [3, 4], [5], [6], [7], [8], [9, 10]]


def test_only_pages_behind_and_only_untouched_ones(folders):
    inbox, _ = folders
    b = scan(inbox, [p for n in range(1, 6) for p in (front(n), back(n))])
    service.set_fields(b, "4", {"subject": "Von mir"})
    service.set_fields(b, "6", {"sender": "Sparkasse", "subject": "Auszug", "category": "Finanzen", "date": "2022-04-01"})
    service.file_doc(b, "6")
    assert change(b, p3=False)["auto_joined"] == [9]
    assert groups(b) == [[0], [1], [2, 3], [4], [5], [6], [7], [8, 9]]


def test_splitting_or_removing_pages_teaches_nothing(folders):
    inbox, _ = folders
    b = scan(inbox, [p for n in range(1, 4) for p in (front(n), back(n))])
    layout = db.get(b)["layout"]
    layout[1].update(blank=True, split_before=False)
    assert service.set_layout(b, layout)["auto_joined"] == []


def test_three_page_documents(folders):
    inbox, _ = folders
    third = [(60, 60, "Allgemeine Hinweise zum Zahlungsverkehr"), (60, 80, "Rechtsbehelf, Ombudsmann und Datenschutz"),
             (60, 100, "Weitere Auskünfte erteilt Ihnen gerne unsere Filiale."), (270, 820, "Seite 1 von 1")]
    b = scan(inbox, [p for n in range(1, 4) for p in (front(n), back(n), third)])
    assert change(b, p1=False)["auto_joined"] == [4, 7]
    assert change(b, p2=False)["auto_joined"] == [5, 8]
    assert groups(b) == [[0, 1, 2], [3, 4, 5], [6, 7, 8]]


def test_filed_example_counts_when_analyzing_again(folders):
    inbox, _ = folders
    b = scan(inbox, [p for n in range(1, 5) for p in (front(n), back(n))])
    change(b, p1=False)
    service.set_fields(b, "0", {"sender": "Sparkasse", "subject": "Auszug", "category": "Finanzen", "date": "2022-04-01"})
    service.file_doc(b, "0")
    service.reanalyze(b)
    service.analyze(b)
    assert groups(b) == [[0, 1], [2, 3], [4, 5], [6, 7]]


def test_waiting_ki_is_not_asked_again(folders, monkeypatch):
    inbox, _ = folders
    b = scan(inbox, [p for n in range(1, 4) for p in (front(n), back(n))])
    layout = db.get(b)["layout"]
    layout[3]["ki"] = layout[5]["ki"] = "wartet"
    db.update(b, layout=layout, ki_pending=2)
    res = change(b, p1=False)
    assert res["ki_pending"] == 0 and res["layout"][3]["ki"] is None
