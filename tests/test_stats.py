from datetime import date

from fastapi.testclient import TestClient

from bob import stats
from bob.server import app

TODAY = date(2026, 12, 16)  # ein Mittwoch


def doc(pages, filed_at=None, edited=(), category="Arbeit", sender="Stadtwerke", hints=None):
    return {"pages": pages, "filed": "x.pdf" if filed_at else None, "filed_at": filed_at,
            "edited": list(edited), "category": category, "sender": sender, "hints": hints or {}}


def batch(status, docs, layout):
    return {"status": status, "docs": {str(i): d for i, d in enumerate(docs)}, "layout": layout}


def page(blank=False, user=False):
    return {"blank": blank, "user": user}


def test_empty():
    s = stats.compute([], TODAY)
    assert s["filed_docs"] == 0 and s["first_filed"] is None
    assert s["milestone"]["next"] == 1
    assert s["accuracy"]["total"] == 0


def test_counts_and_accuracy():
    done = batch("abgelegt", [
        doc([0, 1], "2026-12-14T10:00:00", edited=["subject"]),
        doc([3], "2026-12-15T10:00:00", hints={"sender": "KI"}),
        doc([4], "2026-12-15T11:00:00", category="Steuern", edited=["date", "sender"]),
    ], [page(), page(), page(blank=True), page(user=True), page()])
    older = batch("abgelegt", [doc([0], "2026-11-01T09:00:00")], [page()])
    open_ = batch("bereit", [doc([0], "2026-12-16T08:00:00"), doc([1]), doc([2])], [page(), page(), page()])
    s = stats.compute([done, older, open_], TODAY)

    assert s["filed_docs"] == 5
    assert s["filed_pages"] == 6
    assert s["blank_removed"] == 1
    assert s["first_filed"] == "2026-11-01"
    assert (s["open_docs"], s["open_batches"]) == (2, 1)
    assert s["week"] == {"this": 4, "last": 0}
    assert s["milestone"]["reached"] == 1 and s["milestone"]["next"] == 10
    acc = s["accuracy"]
    assert acc["fields"] == {"date": 4, "subject": 4, "category": 5, "sender": 4}
    assert acc["untouched"] == 3
    assert acc["ki_fields"] == 1
    # Stapel 1: 4 Inhaltsseiten, also 3 Entscheidungen, eine davon korrigiert; Stapel 2: keine
    assert acc["splits"] == {"total": 3, "kept": 2}
    assert s["categories"][0] == ("Arbeit", 4)


def test_api(folders):
    r = TestClient(app).get("/api/stats")
    assert r.status_code == 200
    assert r.json()["filed_docs"] == 0
