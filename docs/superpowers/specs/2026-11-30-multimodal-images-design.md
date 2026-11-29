# Multimodal Ask: embed the book's pictures (rag-service)

Date: 2026-11-30. Status: draft for approval. Builder: Claude (the user chose "I build it").

## Why

Ask only reads a book's text. Charts, diagrams and screenshots are skipped, so a question whose
answer sits in a figure can only be answered if the nearby paragraphs happen to describe it.
The goal is to make the pictures searchable with an open-source Qwen model, and to measure what that
adds. This is a learning project, so the eval numbers (for the resume bullet) matter as much as the
feature.

## Goals

- Pull out each real picture in a PDF, embed it with **Qwen3-VL-Embedding-2B**, and store the vectors in a
  Chroma collection of their own.
- A new retrieval mode, `multimodal`. It runs today's `fusion` (vector + BM25) and adds a third
  ranked list: the pictures closest to the question. Reciprocal Rank Fusion merges all three.
- An eval with questions answered by figures, so "fusion" and "multimodal" can be compared. The
  existing 25 text questions must not get worse (fusion = 88% hit@3 today).

## Non-goals

- No change to the Tauri app or its Rust RAG. The 2B model (about 4 GB) can't go in the 163 MB installer.
- No vision model for the answer. Groq's gpt-oss models are text-only, so the answer uses the text
  that comes with a picture hit (see below), not the picture itself.
- Showing figures in the Ask drawer is a later step.
- Line-drawn diagrams and tables (vector graphics, not images stored as pictures in the PDF) are
  out of scope. That would be approach C, whole-page screenshots.

## Approaches considered

- **A. Picture-only Qwen index, fused with the existing text search (picked).** It's the smallest
  change, the text index stays untouched, and the difference in the eval is caused by the pictures alone.
- B. Re-embed everything (text + pictures) with Qwen into one index. Rejected: indexing gets slow,
  and a change in score can't be put down to pictures or to the new text model.
- C. Embed screenshots of every page (991 images). Rejected for now: it costs 6x more images. It's
  the follow-up if line-drawn figures turn out to matter.

## Design

**Extracting pictures** (`images.py`). PyMuPDF `page.get_images()` and `extract_image`. Small
pictures are dropped: anything under 200×150 px (logos, icons, bullets). The test book has 161
pictures on 161 of its 991 pages. Each one is saved to
`data/images/<book_id>/p<page>-<n>.png` (gitignored). Its metadata is
`{book_id, page, kind: "image", path}`.

**Embedding** (`index_images.py`, a CLI like `index_book.py`). It loads
`SentenceTransformer("Qwen/Qwen3-VL-Embedding-2B")` on CUDA when available, otherwise on CPU. It
embeds each picture on its own (no caption: the caption is already in the text index, and leaving
it out keeps the test about what the image adds). The vectors are stored in the Chroma collection
`book_images`, with ids `<book_id>-img-<n>`. Re-running replaces that book's pictures. Not part of
the automatic background indexer for now (too heavy for every import).

**Searching** (`ask.retrieve(..., mode="multimodal")`). The question is embedded as text by the same
Qwen model and finds the top `FUSION_POOL` pictures, with the same book and Spoiler Shield
(`page <= max_page`) filter. The model is loaded only the first time this mode runs.

**What a picture hit becomes.** The answer model can't see images, so a picture hit becomes a
passage made of that page's text chunks. It joins the fusion as the best text chunk on the
picture's page: the chunk that scores highest for the question, or the page's first chunk. Its
metadata gets `image: <path>`. So RRF fuses three lists of the same kind of item (text chunks),
and the rest of the pipeline (Self-RAG grading, citations, Spoiler Shield) works unchanged.

**Setup.** The venv has CPU-only torch 2.15. The plan installs the CUDA build so the RTX 4060 does
the embedding. sentence-transformers 6.2 is already new enough to load the model.

## Eval

- New `evals/image_questions.json`: about 10 questions whose answer is visible in a figure and *not*
  spelled out in the surrounding text. Each figure is checked by eye.
- `python -m evals.run_evals multimodal`: same hit@3 on the 25 text questions, plus hit@3 on the
  figure questions, against `fusion` on both sets. Both go in `results.csv`.
- Success: figure questions clearly better than fusion. Text questions stay at 88% or better.

## Left to the builder

The exact size cutoff for small pictures, how to time the embedding step, the test layout (pytest,
following `tests/`), and whether `FUSION_POOL` for pictures should be smaller than 20 (there are only 161).
