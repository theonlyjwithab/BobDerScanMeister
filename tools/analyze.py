"""Analysiert eine Scan-Datei und zeigt Leerseiten, Trennstellen und Datum (zum Einstellen der Regeln).

Aufruf: .venv\\Scripts\\python.exe -m tools.analyze <datei.pdf>
"""
import sys
import time

import pymupdf

from bob import config
from bob.analysis import fields, recognize, split
from bob.analysis.pages import analyze_document

sys.stdout.reconfigure(encoding="utf-8")
s = config.Settings()
t = time.time()
doc = pymupdf.open(sys.argv[1])
pages = analyze_document(doc, s.blank_ink_ratio, s.blank_margin)
print(f"{len(pages)} Seiten analysiert in {time.time() - t:.1f}s\n")
layout = split.propose(pages)
for p, l in zip(pages, layout):
    flag = "LEER" if p.blank else ("NEU " if l["split_before"] else "    ")
    unsure = "?" if l["unsure"] else " "
    print(f"S.{p.index + 1:>2} {flag}{unsure} ink={p.ink:.4f} stamp={p.stamp} pnum={p.pagenum} addr={p.address} rot={p.rotation}  {'; '.join(l['reasons'])}")
print()
for n, g in enumerate(split.groups(layout), 1):
    d, sc = fields.document_date([pages[i] for i in g])
    r = recognize.recognize([pages[i] for i in g], s.categories, {})
    unsure = f"  unsicher: {', '.join(r.unsure)}" if r.unsure else ""
    print(f"Dokument {n}: Seiten {[i + 1 for i in g]}  Datum {d} (Wert {sc:g})")
    print(f"   {d:%y%m%d} {r.subject}  ->  {r.category} / {r.sender}   [{r.hints}]{unsure}")
