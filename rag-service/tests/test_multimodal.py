"""Mode "multimodal": fusion (vector + BM25) plus a third list made from the closest pictures."""
import chromadb
import numpy as np
import pytest

import ask
import keyword_search as ks

# Chunk index i lives on page PAGES[i]; page 9 has a picture and no matching words.
PAGES = [1, 2, 3, 4, 9]
DOCS = ["lora adapters", "lora rank", "quantization", "tokenizer", "plain words"]


@pytest.fixture
def book(monkeypatch):
    ids = [f"b-{i}" for i in range(len(DOCS))]
    metas = [{"book_id": "b", "page": p} for p in PAGES]
    monkeypatch.setattr(ask, "keyword_index", lambda book_id: (len(ids), ids, DOCS, metas, ks.Bm25(DOCS)))

    class FakeCollection:  # vector search: always returns chunks 2, 3 in that order
        def query(self, **kw):
            return {"ids": [["b-2", "b-3"]]}

    monkeypatch.setattr(ask, "collection", FakeCollection())
    monkeypatch.setattr(ask.model, "encode", lambda *a, **kw: np.zeros(4))
    return metas


def test_multimodal_without_pictures_equals_fusion(book, monkeypatch):
    monkeypatch.setattr(ask, "picture_pages", lambda *a: [])
    assert ask.retrieve("lora", mode="multimodal", book_id="b") == ask.retrieve("lora", mode="fusion", book_id="b")


def test_picture_page_chunk_joins_fusion(book, monkeypatch):
    monkeypatch.setattr(ask, "picture_pages", lambda *a: [(9, "p9.png")])
    found = ask.retrieve("lora", mode="multimodal", k=5, book_id="b")
    picture = [f for f in found if f["metadata"]["page"] == 9]
    assert picture and picture[0]["metadata"]["image"] == "p9.png"
    assert "image" not in book[4]  # the cached metadata is not changed


def test_picture_page_without_chunks_is_skipped(book, monkeypatch):
    monkeypatch.setattr(ask, "picture_pages", lambda *a: [(77, "p77.png")])
    found = ask.retrieve("lora", mode="multimodal", k=5, book_id="b")
    assert all(f["metadata"]["page"] != 77 for f in found)


def test_picture_pages_respects_the_spoiler_shield(monkeypatch):
    pictures = chromadb.EphemeralClient().get_or_create_collection("t_pictures")
    pictures.upsert(ids=["b-img-0", "b-img-1"], embeddings=[[1.0, 0.0], [0.9, 0.1]],
                    metadatas=[{"book_id": "b", "page": 5, "path": "p5.png"},
                               {"book_id": "b", "page": 50, "path": "p50.png"}])
    monkeypatch.setattr(ask, "_pictures", lambda: pictures)
    monkeypatch.setattr(ask, "_picture_model", lambda: type("M", (), {"encode": lambda s, q, **kw: [1.0, 0.0]})())

    assert ask.picture_pages("q", "b", 10, 5) == [(5, "p5.png")]
    assert [p for p, _ in ask.picture_pages("q", "b", None, 5)] == [5, 50]
    assert ask.picture_pages("q", "other-book", None, 5) == []
