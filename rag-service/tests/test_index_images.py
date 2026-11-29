import chromadb
import numpy as np
from PIL import Image

import index_images


def test_index_images_replaces_old_rows(tmp_path, monkeypatch):
    paths = []
    for n in range(2):
        path = tmp_path / f"p{n + 1}-0.png"
        Image.new("RGB", (4, 4)).save(path)
        paths.append({"page": n + 1, "path": str(path), "caption": "Figure 1-1. x" if n == 0 else ""})
    monkeypatch.setattr(index_images, "extract_pictures", lambda pdf, book_id, out_dir: paths)
    collection = chromadb.EphemeralClient().get_or_create_collection("t_book_images")
    model = type("Fake", (), {"encode": lambda self, images, **kw: np.ones((len(images), 4))})()

    assert index_images.index_images("b", "x.pdf", collection, model) == 2
    index_images.index_images("b", "x.pdf", collection, model)

    got = collection.get(include=["metadatas"])
    assert collection.count() == 2
    assert sorted(got["ids"]) == ["b-img-0", "b-img-1"]
    assert all(m["kind"] == "image" and m["book_id"] == "b" for m in got["metadatas"])


def test_picture_input_mixes_caption_and_image(tmp_path):
    path = tmp_path / "p.png"
    Image.new("RGB", (4, 4)).save(path)
    with_caption = index_images.picture_input({"path": str(path), "caption": "Figure 1-1. x"}, captions=True)
    assert with_caption["text"] == "Figure 1-1. x" and isinstance(with_caption["image"], Image.Image)
    assert isinstance(index_images.picture_input({"path": str(path), "caption": ""}, captions=True), Image.Image)
    assert isinstance(index_images.picture_input({"path": str(path), "caption": "x"}, captions=False), Image.Image)
