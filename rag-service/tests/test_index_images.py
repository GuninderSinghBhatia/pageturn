import chromadb
import numpy as np
from PIL import Image

import index_images


def test_index_images_replaces_old_rows(tmp_path, monkeypatch):
    paths = []
    for n in range(2):
        path = tmp_path / f"p{n + 1}-0.png"
        Image.new("RGB", (4, 4)).save(path)
        paths.append({"page": n + 1, "path": str(path)})
    monkeypatch.setattr(index_images, "extract_pictures", lambda pdf, book_id, out_dir: paths)
    collection = chromadb.EphemeralClient().get_or_create_collection("t_book_images")
    model = type("Fake", (), {"encode": lambda self, images, **kw: np.ones((len(images), 4))})()

    assert index_images.index_images("b", "x.pdf", collection, model) == 2
    index_images.index_images("b", "x.pdf", collection, model)

    got = collection.get(include=["metadatas"])
    assert collection.count() == 2
    assert sorted(got["ids"]) == ["b-img-0", "b-img-1"]
    assert all(m["kind"] == "image" and m["book_id"] == "b" for m in got["metadatas"])
