"""Misst, ob Beispiele (Few-Shot) die KI-Vorschläge verbessern.

Aufruf: .venv\\Scripts\\python.exe -m tools.bench_fewshot <datei.pdf> [--cpu]

Richtwerte sind die Vorschläge der Regeln (am Beispiel-Stapel alle richtig). Je Dokument fragt
die KI dreimal: ohne Beispiele, mit den ähnlichsten anderen Dokumenten des Stapels ("gleich":
auch vom selben Absender) und nur mit Dokumenten anderer Absender ("fremd": der typische Fall,
denn bekannte Absender erkennen meist schon die Regeln). Schreibt nichts in Bobs Daten.
"""
import argparse
import os
import sys
import tempfile
import time

os.environ.setdefault("BOB_DATA_DIR", tempfile.mkdtemp(prefix="bob-bench-"))
os.environ.setdefault("BOB_LLM_PORT", "8798")  # stört kein laufendes Bob

import pymupdf  # noqa: E402

from bob import config, examples, similarity  # noqa: E402
from bob.analysis import ai, recognize, split  # noqa: E402
from bob.analysis.pages import analyze_document  # noqa: E402
from bob.llm import llm  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")
ap = argparse.ArgumentParser()
ap.add_argument("pdf")
ap.add_argument("--cpu", action="store_true")
args = ap.parse_args()

s = config.Settings(llm_gpu=not args.cpu)
config._cached = s
with pymupdf.open(args.pdf) as doc:
    pages = analyze_document(doc, s.blank_ink_ratio, s.blank_margin)
groups = split.groups(split.propose(pages))
docs = []
for g in groups:
    r = recognize.recognize([pages[i] for i in g], s.categories, {})
    text = "\n".join(pages[i].text for i in g[:2])
    docs.append({"text": text, "sender": r.sender, "category": r.category, "subject": r.subject,
                 "excerpt": examples.excerpt(pages[g[0]].text), "words": similarity.features(pages[g[0]].text)["words"]})


def norm(x):
    return " ".join(str(x).lower().split())


def score(res, truth):
    return {
        "absender": norm(res["sender"]) == norm(truth["sender"]),
        "kategorie": res["category"] == truth["category"],
        "betreff": norm(res["subject"]) == norm(truth["subject"]),
        "betreff_typ": norm(res["subject"]).split()[:1] == norm(truth["subject"]).split()[:1],
    }


modes = {"ohne": lambda i: [],
         "gleich": lambda i: examples.rank(docs[i]["text"], [d for j, d in enumerate(docs) if j != i]),
         "fremd": lambda i: examples.rank(docs[i]["text"], [d for d in docs if norm(d["sender"]) != norm(docs[i]["sender"])])}
totals = {m: {"absender": 0, "kategorie": 0, "betreff": 0, "betreff_typ": 0, "zeit": 0.0} for m in modes}
llm.start()
try:
    for i, d in enumerate(docs):
        print(f"\nDok {i + 1:>2} Richtwert: {d['subject']!r} | {d['category']} | {d['sender']!r}")
        for m, pick in modes.items():
            ex = pick(i)
            t = time.time()
            res = ai.suggest_fields(llm, d["text"], s.categories, [], {}, examples=ex)
            dt = time.time() - t
            sc = score(res, d)
            for k, v in sc.items():
                totals[m][k] += v
            totals[m]["zeit"] += dt
            marks = "".join("✓" if sc[k] else "✗" for k in ("absender", "kategorie", "betreff"))
            print(f"   {m:<6} {dt:4.1f}s {marks}  {res['subject']!r} | {res['category']} | {res['sender']!r}")
finally:
    llm.stop()
n = len(docs)
print(f"\n{'':8}Absender  Kategorie  Betreff  Betreff-Typ  Zeit/Dok")
for m, t in totals.items():
    print(f"{m:<8}{t['absender']:>4}/{n}  {t['kategorie']:>6}/{n}  {t['betreff']:>4}/{n}  {t['betreff_typ']:>7}/{n}  {t['zeit'] / n:6.1f}s")
