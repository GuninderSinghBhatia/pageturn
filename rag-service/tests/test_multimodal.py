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
    monkeypatch.setattr(ask, "picture_pages", lambda *a: [(9, "p9.png", 0.3), (1, "p1.png", 0.6)])
    found = ask.retrieve("lora", mode="multimodal", k=5, book_id="b")
    picture = [f for f in found if f["metadata"]["page"] == 9]
    assert picture and picture[0]["metadata"]["image"] == "p9.png"
    assert "image" not in book[4]  # the cached metadata is not changed


def test_picture_page_without_chunks_is_skipped(book, monkeypatch):
    monkeypatch.setattr(ask, "picture_pages", lambda *a: [(77, "p77.png", 0.3), (1, "p1.png", 0.6)])
    found = ask.retrieve("lora", mode="multimodal", k=5, book_id="b")
    assert all(f["metadata"]["page"] != 77 for f in found)


def test_picture_pages_respects_the_spoiler_shield(monkeypatch):
    pictures = chromadb.EphemeralClient().get_or_create_collection("t_pictures")
    pictures.upsert(ids=["b-img-0", "b-img-1"], embeddings=[[1.0, 0.0], [0.9, 0.1]],
                    metadatas=[{"book_id": "b", "page": 5, "path": "p5.png"},
                               {"book_id": "b", "page": 50, "path": "p50.png"}])
    monkeypatch.setattr(ask, "_pictures", lambda: pictures)
    monkeypatch.setattr(ask, "_picture_model", lambda: type("M", (), {"encode": lambda s, q, **kw: [1.0, 0.0]})())

    assert [(p, f) for p, f, _ in ask.picture_pages("q", "b", 10, 5)] == [(5, "p5.png")]
    assert [p for p, _, _ in ask.picture_pages("q", "b", None, 5)] == [5, 50]
    assert ask.picture_pages("q", "other-book", None, 5) == []


def test_pictures_that_do_not_stand_out_are_left_out(book, monkeypatch):
    # The best picture is barely closer than the next one: a text question, so plain fusion.
    monkeypatch.setattr(ask, "picture_pages", lambda *a: [(9, "p9.png", 0.50), (1, "p1.png", 0.52)])
    assert ask.retrieve("lora", mode="multimodal", k=5, book_id="b") == ask.retrieve("lora", mode="fusion", k=5, book_id="b")


def test_stands_out():
    assert ask.stands_out([(1, "a", 0.30), (2, "b", 0.50)])
    assert not ask.stands_out([(1, "a", 0.50), (2, "b", 0.52)])
    assert not ask.stands_out([(1, "a", 0.30)])  # one picture: nothing to compare with
    assert not ask.stands_out([])


# --- SigLIP (RAG_PICTURE_MODEL=siglip) --------------------------------------------------------------
def test_combine_picks_image_caption_max_or_mean():
    assert ask.combine(0.2, 0.6, "image") == 0.2
    assert ask.combine(0.2, 0.6, "caption") == 0.6
    assert ask.combine(0.2, 0.6, "max") == 0.6
    assert ask.combine(0.2, 0.6, "mean") == pytest.approx(0.4)
    assert ask.combine(0.2, None, "caption") == 0.2  # no caption: the image's score


def test_siglip_picture_pages_scores_captions_and_keeps_the_spoiler_shield(monkeypatch):
    import index_images
    import siglip

    client = chromadb.EphemeralClient()
    images = client.get_or_create_collection("t_siglip_images")
    captions = client.get_or_create_collection("t_siglip_captions")
    metas = [{"book_id": "b", "page": 5, "path": "p5.png"}, {"book_id": "b", "page": 8, "path": "p8.png"},
             {"book_id": "b", "page": 50, "path": "p50.png"}]
    images.upsert(ids=["i0", "i1", "i2"], embeddings=[[1.0, 0.0], [0.0, 1.0], [1.0, 0.0]], metadatas=metas)
    captions.upsert(ids=["i1"], embeddings=[[1.0, 0.0]], metadatas=[metas[1]])  # p8's caption matches
    by_name = {index_images.SIGLIP_IMAGES: images, index_images.SIGLIP_CAPTIONS: captions}
    monkeypatch.setattr(index_images, "image_collection", lambda name=None: by_name[name])
    monkeypatch.setattr(siglip, "embed_texts", lambda texts: [[1.0, 0.0]])
    monkeypatch.setenv("RAG_PICTURE_MODEL", "siglip")

    monkeypatch.setenv("RAG_PICTURE_SCORE", "image")
    assert [p for p, _, _ in ask.picture_pages("q", "b", 10, 5)] == [5, 8]
    monkeypatch.setenv("RAG_PICTURE_SCORE", "max")
    found = ask.picture_pages("q", "b", 10, 5)
    assert sorted(p for p, _, _ in found) == [5, 8] and all(d == pytest.approx(0.0) for _, _, d in found)
    assert ask.picture_pages("q", "other-book", None, 5) == []


def test_siglip_has_its_own_gap(monkeypatch):
    found = [(9, "p9.png", 0.80), (1, "p1.png", 0.825)]  # gap 0.025: SigLIP yes, Qwen no
    monkeypatch.delenv("RAG_PICTURE_GAP", raising=False)
    monkeypatch.setenv("RAG_PICTURE_MODEL", "qwen")
    assert not ask.stands_out(found)
    monkeypatch.setenv("RAG_PICTURE_MODEL", "siglip")
    assert ask.stands_out(found)
