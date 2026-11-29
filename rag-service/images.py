"""Pulls the pictures out of a PDF so they can be embedded (multimodal Ask, see index_images.py).

Only pictures stored as images in the PDF are found. Diagrams drawn with lines inside the PDF
(vector graphics) are not. Small images (icons, logos, bullets) are skipped.
"""
import re
import shutil
from pathlib import Path

import pymupdf

MIN_W = 200
MIN_H = 150


def extract_pictures(pdf: str, book_id: str, out_dir: Path, min_w: int = MIN_W, min_h: int = MIN_H) -> list[dict]:
    """Saves each big enough picture as out_dir/<book_id>/p<page>-<n>.png and returns
    [{"page": 1-based page, "path": file, "caption": "Figure ..." text or ""}] in page order.
    The book's old pictures are deleted first."""
    folder = Path(out_dir) / book_id
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)

    found = []
    with pymupdf.open(pdf) as doc:
        for page in doc:
            for n, info in enumerate(page.get_images(full=True)):
                xref, width, height = info[0], info[2], info[3]
                if width < min_w or height < min_h:
                    continue
                pix = pymupdf.Pixmap(doc, xref)
                if pix.alpha:
                    pix = pymupdf.Pixmap(pix, 0)  # drop transparency
                if pix.colorspace is None or pix.colorspace.n != 3:
                    pix = pymupdf.Pixmap(pymupdf.csRGB, pix)  # CMYK or grey -> RGB
                path = folder / f"p{page.number + 1}-{n}.png"
                pix.save(path)
                found.append({"page": page.number + 1, "path": str(path), "caption": caption_for(page, xref)})
    return found


_CAPTION = re.compile(r"^(Figure|Fig\.)\s*\d", re.IGNORECASE)


def caption_for(page, xref: int) -> str:
    """The "Figure ..." text block closest to the picture (books put captions just under or over
    the figure); "" when the page has none."""
    blocks = [(pymupdf.Rect(b[:4]), " ".join(b[4].split())) for b in page.get_text("blocks") if b[6] == 0]
    captions = [(rect, text) for rect, text in blocks if _CAPTION.match(text)]
    if not captions:
        return ""
    rects = page.get_image_rects(xref)
    if not rects:
        return captions[0][1]
    picture = rects[0]

    def gap(rect: pymupdf.Rect) -> float:  # vertical distance between the block and the picture
        return max(rect.y0 - picture.y1, picture.y0 - rect.y1, 0)

    return min(captions, key=lambda c: gap(c[0]))[1]
