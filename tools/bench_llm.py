"""Misst Qualität und Tempo der lokalen KI an einer Scan-Datei (ohne Hilfe der Regeln).

Aufruf: .venv\\Scripts\\python.exe -m tools.bench_llm <datei.pdf> [--cpu]
"""
import argparse
import os
import sys
import tempfile
import time

os.environ.setdefault("BOB_DATA_DIR", tempfile.mkdtemp(prefix="bob-bench-"))
os.environ.setdefault("BOB_LLM_PORT", "8798")  # stört kein laufendes Bob

import pymupdf  # noqa: E402

from bob import config  # noqa: E402
from bob.analysis import ai, recognize, split  # noqa: E402
from bob.analysis.pages import analyze_document  # noqa: E402
from bob.llm import llm  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")
ap = argparse.ArgumentParser()
ap.add_argument("pdf")
ap.add_argument("--cpu", action="store_true")
args = ap.parse_args()

s = config.Settings(llm_gpu=not args.cpu)
config._cached = s  # nur für diesen Lauf, nichts wird gespeichert
with pymupdf.open(args.pdf) as doc:
    pages = analyze_document(doc, s.blank_ink_ratio, s.blank_margin)
groups = split.groups(split.propose(pages))

t = time.time()
llm.start()
print(f"KI gestartet in {time.time() - t:.1f}s ({'CPU' if args.cpu else 'Vulkan/GPU'})")
times = []
try:
    for n, g in enumerate(groups, 1):
        r = recognize.recognize([pages[i] for i in g], s.categories, {})
        t = time.time()
        res = ai.suggest_fields(llm, pages[g[0]].text, s.categories, [], {})
        dt = time.time() - t
        times.append(dt)
        print(f"Dok {n:>2} {dt:5.1f}s  KI: {res['subject']!r} | {res['category']} | {res['sender']!r}")
        print(f"            Regel: {r.subject!r} | {r.category} | {r.sender!r}")
    t = time.time()
    same = ai.same_document(llm, pages[18].text, pages[19].text)
    print(f"Trennstelle S.19/20 (gleiches Dokument erwartet): {same}  {time.time() - t:.1f}s")
    t = time.time()
    same = ai.same_document(llm, pages[0].text, pages[2].text)
    print(f"Trennstelle S.1/3 (neues Dokument erwartet): {not same}  {time.time() - t:.1f}s")
finally:
    llm.stop()
print(f"Schnitt: {sum(times) / len(times):.1f}s pro Dokument")
