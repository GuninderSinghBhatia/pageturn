from pathlib import Path

import pymupdf

from images import extract_pictures


def make_pdf(path: Path) -> None:
    """Page 1 holds a 300x200 picture, page 2 a 50x50 icon."""
    doc = pymupdf.open()
    for w, h in [(300, 200), (50, 50)]:
        page = doc.new_page()
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, w, h), False)
        pix.clear_with(200)
        page.insert_image(pymupdf.Rect(10, 10, 10 + w, 10 + h), pixmap=pix)
    doc.save(path)


def test_extract_keeps_big_pictures_and_skips_small_ones(tmp_path):
    pdf = tmp_path / "book.pdf"
    make_pdf(pdf)

    found = extract_pictures(str(pdf), "b", tmp_path / "out")

    assert [p["page"] for p in found] == [1]
    assert Path(found[0]["path"]).is_file()
    assert Path(found[0]["path"]).parent == tmp_path / "out" / "b"


def test_extract_finds_the_caption_nearest_the_picture(tmp_path):
    pdf = tmp_path / "book.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 300, 200), False)
    pix.clear_with(200)
    page.insert_image(pymupdf.Rect(10, 300, 310, 500), pixmap=pix)
    page.insert_text((10, 100), "Figure 1-1. A caption far above.")
    page.insert_text((10, 520), "Figure 1-2. The caption under it.")
    page.insert_text((10, 560), "Some body text.")
    doc.save(pdf)

    found = extract_pictures(str(pdf), "b", tmp_path / "out")

    assert found[0]["caption"] == "Figure 1-2. The caption under it."


def test_extract_caption_is_empty_without_one(tmp_path):
    pdf = tmp_path / "book.pdf"
    make_pdf(pdf)
    assert extract_pictures(str(pdf), "b", tmp_path / "out")[0]["caption"] == ""


def test_extract_clears_old_pictures(tmp_path):
    pdf = tmp_path / "book.pdf"
    make_pdf(pdf)
    stale = tmp_path / "out" / "b" / "old.png"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"x")

    extract_pictures(str(pdf), "b", tmp_path / "out")

    assert not stale.exists()
