"""Writes the SigLIP reference the Rust parity test checks against
(src-tauri/src/rag/testdata/siglip/): three pictures drawn here (not taken from any book) and the
vectors this venv gives for them and for a few questions.

    python siglip_reference.py
"""
import json
from pathlib import Path

from PIL import Image, ImageDraw

import siglip

OUT = Path(__file__).parent.parent / "src-tauri" / "src" / "rag" / "testdata" / "siglip"


def draw() -> dict[str, Image.Image]:
    bars = Image.new("RGB", (640, 400), "white")  # wide, not 224: checks the resize
    d = ImageDraw.Draw(bars)
    for i, h in enumerate([120, 260, 180, 330, 90]):
        d.rectangle([60 + i * 110, 370 - h, 130 + i * 110, 370], fill=(40, 90, 200))
    d.line([40, 370, 620, 370], fill="black", width=3)

    pie = Image.new("RGB", (300, 300), "white")
    d = ImageDraw.Draw(pie)
    start = 0
    for share, colour in [(0.45, (220, 60, 60)), (0.30, (60, 170, 80)), (0.25, (240, 200, 40))]:
        d.pieslice([20, 20, 280, 280], start, start + share * 360, fill=colour)
        start += share * 360

    flow = Image.new("RGB", (500, 260), (245, 245, 240))  # boxes and arrows, a diagram
    d = ImageDraw.Draw(flow)
    for i in range(3):
        d.rectangle([20 + i * 165, 90, 140 + i * 165, 170], outline="black", width=3)
        if i < 2:
            d.line([140 + i * 165, 130, 185 + i * 165, 130], fill="black", width=3)
            d.polygon([(185 + i * 165, 122), (185 + i * 165, 138), (195 + i * 165, 130)], fill="black")
    return {"bars.png": bars, "pie.png": pie, "flow.png": flow}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    pictures = draw()
    for name, image in pictures.items():
        image.save(OUT / name)
    names = list(pictures)
    # Read back from disk, as the app will.
    images = [Image.open(OUT / n).convert("RGB") for n in names]
    texts = ["A bar chart comparing five values.",
             "What share of the pie is red?",
             "Figure 2-1. A pipeline: three steps connected by arrows!"]
    reference = {"model": siglip.MODEL_ID, "images": names, "image_vectors": siglip.embed_images(images),
                 "texts": texts, "text_vectors": siglip.embed_texts(texts)}
    (OUT / "reference.json").write_text(json.dumps(reference), encoding="utf-8")
    print(f"wrote {len(names)} pictures and reference.json to {OUT}")


if __name__ == "__main__":
    main()
