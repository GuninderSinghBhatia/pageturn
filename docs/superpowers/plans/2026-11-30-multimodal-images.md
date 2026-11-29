# Multimodal Ask (picture index) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make a book's pictures searchable with Qwen3-VL-Embedding-2B and fuse them into Ask's retrieval as a new `multimodal` mode.

**Architecture:** Pictures are pulled out with PyMuPDF and embedded into their own Chroma collection, `book_images`. At question time the question is embedded by the same Qwen model. Each picture hit is turned into the best text chunk on its page, and that list is fused with vector + BM25 by Reciprocal Rank Fusion.

**Tech Stack:** Python 3.12, PyMuPDF, chromadb 1.5, sentence-transformers 6.2, torch 2.14.1+cu130, pytest.

**Spec:** `docs/superpowers/specs/2026-11-30-multimodal-images-design.md`

## Global Constraints

- Model id: `Qwen/Qwen3-VL-Embedding-2B`, loaded on `cuda` when `torch.cuda.is_available()`, else `cpu`.
- Small pictures are skipped: width < 200 or height < 150 px.
- Collection `book_images`; ids `<book_id>-img-<n>`; metadata `{book_id, page, kind: "image", path}`.
- Picture files: `rag-service/data/images/<book_id>/p<page>-<n>.png` (data/ is already gitignored).
- Pictures are embedded alone, without captions.
- The Qwen model loads lazily, only when mode `multimodal` runs. No other mode's import or speed changes.
- Not added to the background indexer (`indexer.py`). No app/Rust changes.

## Review Focus

- A book that has no picture index yet, in `multimodal` mode: behaves exactly like `fusion`, with no error (test in Task 3).
- Spoiler Shield: a picture past `max_page` must never come back (test in Task 3).
- A picture on a page with no text chunks (a full-page figure): that picture is dropped, no crash (test in Task 3).
- Re-running `index_images.py` on the same book: its old pictures are replaced, not duplicated (test in Task 2).
- The same image object used on several pages (a repeated header graphic): each page is kept separately; any that pass the size filter are fine (no test, accepted).

---

### Task 1: Extract pictures (`images.py`)

**Files:** Create `rag-service/images.py`, test `rag-service/tests/test_images.py`

**Interfaces:**
- Produces: `extract_pictures(pdf: str, book_id: str, out_dir: Path, min_w: int = 200, min_h: int = 150) -> list[dict]`. Each dict is `{"page": int (1-based), "path": str}`, in page order. It writes PNGs into `out_dir/<book_id>/` and clears that folder first.

- [ ] Test `test_extract_keeps_big_pictures_and_skips_small_ones`: build a 2-page PDF in `tmp_path` with pymupdf (page 1: a 300×200 pixmap image; page 2: a 50×50 one). Assert the result is `[{"page": 1, "path": <existing .png under tmp_path/"b">}]`.
- [ ] Run `pytest tests/test_images.py`. It should fail with an import error.
- [ ] Implement with `page.get_images(full=True)` and `doc.extract_image(xref)` (width/height from its result). Save with `pymupdf.Pixmap(doc, xref)`, converting CMYK/alpha to RGB first, then `.save(path)`.
- [ ] Run the test. It should pass.

### Task 2: Index pictures (`index_images.py`)

**Files:** Create `rag-service/index_images.py`, test `rag-service/tests/test_index_images.py`

**Interfaces:**
- Consumes: `images.extract_pictures`.
- Produces: `IMAGE_COLLECTION = "book_images"`, `MODEL_ID = "Qwen/Qwen3-VL-Embedding-2B"`, `load_model() -> SentenceTransformer`, and `index_images(book_id, pdf, collection, model, progress=None) -> int` (the number of pictures). It deletes the book's old rows, then upserts in batches of 8. The CLI is `python index_images.py [--book-id book1] [--pdf <default book>]` and prints the count and seconds taken.

- [ ] Test `test_index_images_replaces_old_rows`: monkeypatch `extract_pictures` to return 2 pictures, use `chromadb.EphemeralClient()` and a fake model (`encode` returns `np.ones((n, 4))`). Index twice and assert the collection count is 2, the ids are `["b-img-0", "b-img-1"]`, and the metadata has `kind == "image"`.
- [ ] Implement it, opening each picture as a `PIL.Image` before `model.encode([...])`. Run the test. It should pass.
- [ ] Real run: `python index_images.py`. Expect `book1: 161 pictures` and the time taken. Record the time.

### Task 3: `multimodal` retrieval mode (`ask.py`)

**Files:** Modify `rag-service/ask.py` (`retrieve`, `retrieve_keyword`), test `rag-service/tests/test_multimodal.py`

**Interfaces:**
- Consumes: `index_images.IMAGE_COLLECTION`, `index_images.load_model`.
- Produces: mode `"multimodal"` in `retrieve` (routed like `fusion`, and allowed for any book). Plus `picture_pages(question, book_id, max_page, n) -> list[int]` (pages of the closest pictures, best first, with repeats removed; `[]` when the book has no pictures). The query uses the instruction prompt the model card gives for text queries, if it gives one.
- Picture list → chunk list: for each page from `picture_pages`, take the chunk on that page that ranks highest in the vector or keyword pool lists. If none is there, take the page's first chunk (lowest index). Pages with no chunks are skipped. The resulting list of chunk indices is the third input to `ks.fuse`. Each returned item whose page came from a picture gets `metadata["image"] = path` (a copy of the metadata, so the cached BM25 metadata isn't changed).

- [ ] Tests (monkeypatch `picture_pages` and `keyword_index`; no real model):
  - `test_multimodal_without_pictures_equals_fusion`: `picture_pages` returns `[]`, so the result equals `retrieve(mode="fusion")`.
  - `test_picture_page_chunk_joins_fusion`: a picture page whose chunk is in no text list still gets into the top k when it is top in the picture list and the text lists don't agree.
  - `test_picture_page_without_chunks_is_skipped`.
  - `test_spoiler_filter_passed_to_picture_search`: `picture_pages` receives `max_page`. Its real query uses `book_where(book_id, max_page)`; cover that with an EphemeralClient check that a picture on page 50 isn't returned for `max_page=10`.
- [ ] Implement it, then run `pytest tests/`. Everything should pass, including the old tests.

### Task 4: Figure eval

**Files:** Create `rag-service/evals/image_questions.json`, modify `rag-service/evals/run_evals.py`

- [ ] Look at the extracted pictures. Write about 10 questions whose answer is visible in a figure and is *not* spelled out in that page's text (check with `page.get_text()`). Same shape as `questions.json`, all `answerable: true`.
- [ ] `run_evals.py`: optional third argument, the questions file name (default `questions.json`). Skip the off-topic block when the set has no unanswerable questions.
- [ ] Run `fusion` and `multimodal` on both sets (4 rows in `results.csv`, labelled `mm-…`). Text set: multimodal ≥ 88%. Report the figure-set numbers either way.
- [ ] Commit tasks 1–4 together on a branch `feat/multimodal-images`, with the spec and plan.
