"""Programmsymbol, im Code gezeichnet (Taskleiste, Installer, Browser-Tab)."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

BLUE = (37, 99, 235, 255)
PAPER = (255, 255, 255, 255)
FOLD = (191, 219, 254, 255)
INK = (37, 99, 235, 255)
ACCENT = (249, 115, 22, 255)


def make(size: int = 256) -> Image.Image:
    """Blaues Quadrat mit einem Blatt Papier, Textzeilen und orangem Schnitt (= Aufteilen)."""
    s = 4  # überabtasten, dann verkleinern: glatte Kanten
    n = size * s
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, n - 1, n - 1), radius=n * 0.2, fill=BLUE)
    x0, y0, x1, y1 = n * 0.26, n * 0.16, n * 0.74, n * 0.84
    fold = n * 0.14
    d.polygon([(x0, y0), (x1 - fold, y0), (x1, y0 + fold), (x1, y1), (x0, y1)], fill=PAPER)
    d.polygon([(x1 - fold, y0), (x1 - fold, y0 + fold), (x1, y0 + fold)], fill=FOLD)
    lw = max(s, int(n * 0.035))
    for i, frac in enumerate((0.32, 0.42, 0.66, 0.76)):
        y = n * frac
        right = x1 - n * (0.08 if i % 2 == 0 else 0.16)
        d.line((x0 + n * 0.07, y, right, y), fill=INK, width=lw)
    y = n * 0.54
    dash = n * 0.06
    x = n * 0.16
    while x < n * 0.84:
        d.line((x, y, min(x + dash, n * 0.84), y), fill=ACCENT, width=int(lw * 1.4))
        x += dash * 1.7
    return img.resize((size, size), Image.LANCZOS)


def save_ico(path: str | Path) -> None:
    make(256).save(path, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


def save_png(path: str | Path, size: int = 64) -> None:
    make(size).save(path, format="PNG")
