"""Pulls the pictures out of a PDF so they can be embedded (multimodal Ask, see index_images.py).

Only pictures stored as images in the PDF are found. Diagrams drawn with lines inside the PDF
(vector graphics) are not. Small images (icons, logos, bullets) are skipped.
"""
import shutil
from pathlib import Path

import pymupdf

MIN_W = 200
MIN_H = 150


def extract_pictures(pdf: str, book_id: str, out_dir: Path, min_w: int = MIN_W, min_h: int = MIN_H) -> list[dict]:
    """Saves each big enough picture as out_dir/<book_id>/p<page>-<n>.png and returns
    [{"page": 1-based page, "path": file}] in page order. The book's old pictures are deleted first."""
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
                found.append({"page": page.number + 1, "path": str(path)})
    return found
