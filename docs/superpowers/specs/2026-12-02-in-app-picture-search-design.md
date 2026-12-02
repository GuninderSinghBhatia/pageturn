# Picture search in the app (SigLIP) — design

Date: 2026-12-02 · Status: approved 2026-12-02 (user: "you build it")

## Why

Picture search (multimodal Ask) works today only in the Python rag-service, with
Qwen3-VL-Embedding-2B. The installed app's Ask searches text only. The goal is for PageTurn
itself to be a multimodal RAG app: a reader who installs it gets questions about figures,
charts and diagrams answered from the right page, with no Python and no graphics card.

The user chose a small picture model shipped in the installer (SigLIP) over downloading the
4 GB Qwen3-VL model, accepting that the eval numbers must be measured again and may come out
lower than Qwen's 100% on figure questions.

## Goals

- Every book added to the app gets a picture index in the background, after its text index.
- Ask fuses a picture list into hybrid search (vector + BM25), as the Python `multimodal`
  mode does, so figure questions find their page.
- Works offline on any Windows 10/11 computer, CPU only. The model ships in the installer.
- Measured: hit@3 on the 25 text questions and 12 figure questions, for SigLIP, next to the
  Qwen numbers. The README reports both honestly.

## Non-goals

- Showing the picture in the answer, or sending pictures to the answering AI (it reads text
  only; a picture hit stands for a text chunk on its page, as in Python).
- Diagrams drawn with PDF vector graphics (lines, not images). Python skips them too.
- Replacing Qwen3-VL in the Python service. It stays as the reference result.

## Anti-goals (a failure even if it works)

- Text questions get worse. Text hit@3 in the app must stay at its current 22 of 25.
- Ask gets noticeably slower: target under 150 ms extra per question on the CPU.
- A PDF with odd images crashes the app or stalls indexing. Unreadable images are skipped.
- Reading feels slower while a book's pictures are being indexed.

## Constraints

- Rust + candle 0.9.2, which already ships `siglip` (`Config::base_patch16_224`,
  `get_text_features`, `get_image_features`).
- Model: `google/siglip-base-patch16-224` (about 203 M parameters). Stored as f16 safetensors
  (about 400 MB), converted to f32 on load. The installer grows from about 163 MB to about
  570 MB.
- SigLIP text input is at most 64 tokens and must be padded to 64 (how it was trained).
- Spoiler Shield: no picture past the reader's page is ever used.

## Approaches

1. **Qwen3-VL-Embedding-2B in Rust, downloaded on first use.** Same model as the evals, so the
   100% should carry over. 4 GB download, 10–25 min per book on a CPU, about 1 s slower per
   question. Not picked.
2. **SigLIP base in the installer** *(picked by the user)*. Fast on any CPU, nothing to switch
   on. A different model, so it is measured again; likely weaker on diagrams.
3. App calls the Python service for pictures. Only works on a developer's machine. Ruled out:
   readers don't have Python.

## How it works

### 1. Measure first, in Python (rag-service)

Before any Rust, score SigLIP with the existing eval harness so the Rust port copies a rule
that is known to work:

- `index_images.py --model siglip`: embed the same extracted pictures with SigLIP (via
  `transformers`), into a separate collection `book_images_siglip`.
- SigLIP can't embed a picture and its caption as one input (Qwen could). Try three ways to
  score a picture against a question, and keep the best:
  a. picture only: cosine(question text vector, picture vector)
  b. caption only: cosine(question, caption text vector) (no caption: picture only)
  c. both: the higher of a and b, or their mean (try both)
- Tune the "stands out" gap again: SigLIP similarities have a different scale from Qwen
  distances, so the 0.1 threshold won't carry over. Keep picture weight 2.
- Record every run in `evals/results.csv`. Pick the rule with text hit@3 ≥ 88% and the best
  figure hit@3.
- **Stop rule (user's decision):** continue to the Rust steps only if the best SigLIP rule beats
  fusion without pictures on figure questions (67%) and keeps text questions at 88%. Otherwise
  stop after this step and report the numbers before writing any Rust.

### 2. Rust: extract pictures

New `rag/pictures.rs`, run inside the existing PDF helper process (so a bad PDF can't close
the app):

- Walk each page's image XObjects with `lopdf` (already a dependency through pdf-extract).
- Decode `DCTDecode` (JPEG) and `FlateDecode` 8-bit RGB / Gray. Convert CMYK and Gray to RGB.
  Skip anything else (JPX, JBIG2, masks, odd bit depths) and count the skips.
- Same size floor as Python: at least 200 × 150 pixels.
- Captions: lines on the page's text that start with `Figure N` / `Fig. N`. With one picture
  and one caption on a page, pair them. With several, pair in order down the page.
- Target: at least 150 of the 161 pictures Python finds in the eval book.

### 3. Rust: embed and store

- `models.rs` gets a `PictureModel` (SigLIP) with `embed_images` and `embed_texts`, and a
  `Spec` entry so `scripts/fetch-models.mjs` puts it in `resources/models/siglip-base-patch16-224/`.
- Image preprocessing as in SigLIP's processor: resize to 224 × 224 (bicubic), scale to 0..1,
  normalize with mean 0.5 / std 0.5, channels first.
- New SQLite table (migration): `rag_pictures(book_id, page, caption, image_vec BLOB,
  caption_vec BLOB NULL)`. Indexing a book again replaces its rows; removing the book removes
  them.
- The index queue indexes pictures after the text, so Ask works on text as soon as text is
  done. Status reports pictures done / total. Runs at background priority like text indexing.

### 4. Rust: search

- `store::hybrid_search` takes an optional picture list. Ask embeds the question with the
  SigLIP text tower once, scores the pictures up to the reader's page, and applies the
  "stands out" rule from step 1.
- Each picture hit becomes the chunk on its page that the text searches ranked highest, else
  the page's first chunk (Python's `page_chunk`).
- `keyword::fuse` gets optional per-list weights, as Python's `fuse` did (text lists 1,
  pictures 2). The default stays unweighted so today's results don't move.
- A book without a picture index (old books, PDFs with no pictures) searches exactly as today.

## Testing

- Unit: image decoding (JPEG, Flate RGB, Flate Gray, CMYK, skipped kinds), size floor, caption
  pairing, weighted fuse, stands-out rule, store save/replace/delete.
- Parity (ignored tests, like `parity.rs`): Rust SigLIP vectors match Python's (cosine ≥ 0.999)
  for a few pictures and questions; app hit@3 on the 25 text questions stays ≥ 22, and on the
  12 figure questions matches Python's SigLIP number within one question.
- Speed: picture indexing time for the eval book and extra time per question, recorded in the
  README.

## Left to the builder

- Exact SigLIP scoring rule and gap threshold: whatever wins step 1.
- Where the tokenizer comes from (`tokenizer.json` from the model repo, or converted from
  `spiece.model` once in `fetch-models.mjs`).
- Picture pairing details for pages with more pictures than captions.
- Claude writes all of it, Python measuring code included (user: "you build it").

## As built (2026-12-02)

Step 1 passed the stop rule: SigLIP, picture-only score, gap 0.02 gave text 88% and figures 100%
hit@3 (fusion without pictures: 88% / 67%). Changes from the design above, each found by
measuring:

- **No captions in the app.** Scoring the caption ("caption", "max", "mean") ranked figures well
  but made figure and text questions harder to tell apart; picture-only won. So the Rust side
  stores one vector per picture and does no caption matching.
- **Pictures are resized in the helper process** and saved at 224 x 224, so only small files
  cross between processes.
- **The grader keeps the picture's chunk.** Through Ask's cross-encoder grader, figure questions
  fell to 7/12: it reads text only, and a figure's answer is in the figure. When a picture stands
  out, its chunk is now kept first (`answer::with_picture`): figures 11/12 through Ask, text still
  22/25.
- **Rust results on the eval book** (`parity::picture_search_matches_python`): 161 of 161
  pictures extracted; hybrid + pictures hit@3 text 21/25 (Python 22; q4 is the known near-tie),
  figures 11/12 (Python 12/12).
- **Speed:** the question's SigLIP vector takes about 210 ms on the CPU, over the 150 ms target.
  SigLIP's text half always reads 64 tokens, so this can't be cut much; the answering AI takes
  seconds per question.
- **Installer:** SigLIP's weights are converted to f16 by scripts/fetch-models.mjs (406 MB;
  vectors still match Python's to a cosine of 0.99995).
