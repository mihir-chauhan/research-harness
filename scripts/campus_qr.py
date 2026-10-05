#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["segno>=1.6", "pillow>=10.1"]
# ///
"""Printable, numbered QR codes for campus placements (docs/CAMPUS.md).

    uv run scripts/campus_qr.py --base https://mihir-chauhan.github.io/stemma --count 24 --out qr

Writes one PNG per code (qr-001.png ...) and sheet.pdf (US Letter, 12 per page, cut lines, the number
under each code). Code n encodes <base>/q/?c=NNN, which the site logs as a scan of placement n.
Change --base when the site moves to its own domain and print again; old prints keep working for as
long as the old address forwards."""
from __future__ import annotations

import argparse
from pathlib import Path

import segno
from PIL import Image, ImageDraw, ImageFont

DPI = 300
PAGE = (int(8.5 * DPI), 11 * DPI)
COLS, ROWS = 3, 4
MARGIN = int(0.4 * DPI)


def url_for(base: str, n: int) -> str:
    return f"{base.rstrip('/')}/q/?c={n:03d}"


def font(size: int) -> ImageFont.ImageFont:
    for name in ("/System/Library/Fonts/Helvetica.ttc", "/System/Library/Fonts/Supplemental/Arial Bold.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def tile(base: str, n: int, caption: str, w: int, h: int) -> Image.Image:
    """One sticker: caption on top, the code, its number underneath."""
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    cap_f, num_f = font(int(h * 0.062)), font(int(h * 0.075))
    side = min(int(w * 0.84), int(h * 0.70))
    qr = segno.make(url_for(base, n), error="q")              # 25% damage tolerance: posters get scuffed
    border = 2
    modules = qr.symbol_size(border=border)[0]
    scale = max(1, side // modules)
    qr_img = Image.new("RGB", (modules * scale, modules * scale), "white")
    qd = ImageDraw.Draw(qr_img)
    for y, row in enumerate(qr.matrix):
        for x, dark in enumerate(row):
            if dark:
                qd.rectangle([(x + border) * scale, (y + border) * scale, (x + border + 1) * scale - 1, (y + border + 1) * scale - 1], fill="black")
    top = int(h * 0.045)
    if caption:
        d.text((w / 2, top), caption, font=cap_f, fill="black", anchor="ma")
        top += int(h * 0.085)
    img.paste(qr_img, ((w - qr_img.width) // 2, top))
    d.text((w / 2, top + qr_img.height + int(h * 0.012)), f"#{n:03d}", font=num_f, fill="black", anchor="ma")
    return img


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base", required=True, help="site address the codes point at, e.g. https://mihir-chauhan.github.io/stemma")
    ap.add_argument("--count", type=int, default=24, help="how many codes (default 24)")
    ap.add_argument("--start", type=int, default=1, help="first number (default 1)")
    ap.add_argument("--caption", default="Stemma. Research has changed.", help="line above each code ('' for none)")
    ap.add_argument("--out", default="qr", help="output folder")
    a = ap.parse_args()
    if not a.base.startswith(("https://", "http://")):
        ap.error("--base must start with https://")
    if a.count < 1 or a.start < 1 or a.start + a.count - 1 > 999:
        ap.error("numbers must stay within 1..999")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cw, ch = (PAGE[0] - 2 * MARGIN) // COLS, (PAGE[1] - 2 * MARGIN) // ROWS
    numbers = list(range(a.start, a.start + a.count))
    pages: list[Image.Image] = []
    for i, n in enumerate(numbers):
        t = tile(a.base, n, a.caption, cw, ch)
        t.save(out / f"qr-{n:03d}.png", dpi=(DPI, DPI))
        slot = i % (COLS * ROWS)
        if slot == 0:
            page = Image.new("RGB", PAGE, "white")
            d = ImageDraw.Draw(page)
            for c in range(COLS + 1):                          # cut lines
                d.line([(MARGIN + c * cw, MARGIN), (MARGIN + c * cw, MARGIN + ROWS * ch)], fill="#bbbbbb", width=2)
            for r in range(ROWS + 1):
                d.line([(MARGIN, MARGIN + r * ch), (MARGIN + COLS * cw, MARGIN + r * ch)], fill="#bbbbbb", width=2)
            pages.append(page)
        pages[-1].paste(t.crop((4, 4, cw - 4, ch - 4)), (MARGIN + (slot % COLS) * cw + 4, MARGIN + (slot // COLS) * ch + 4))
    pages[0].save(out / "sheet.pdf", save_all=True, append_images=pages[1:], resolution=DPI)
    print(f"{len(numbers)} codes -> {out}/qr-{numbers[0]:03d}.png .. qr-{numbers[-1]:03d}.png, {out}/sheet.pdf ({len(pages)} page(s))")
    print(f"first code opens {url_for(a.base, numbers[0])}")


if __name__ == "__main__":
    main()
