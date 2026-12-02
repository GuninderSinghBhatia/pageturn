//! A4: the Rust Ask must find the same pages as the Python rag-service before it ships.
//!
//! Both tests are ignored by default: they download the two models (about 180 MB, kept in
//! `target/ask-test-data`) and the second needs the eval book. Run them with
//!
//!     cargo test --lib rag::parity -- --ignored --nocapture
//!
//! `PAGETURN_EVAL_PDF` overrides the book's path (default: the one in `rag-service/docs`).
use super::{chunk, models, store};
use serde_json::Value;
use std::path::PathBuf;

fn manifest() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
}

fn test_data() -> PathBuf {
    manifest().join("target").join("ask-test-data")
}

/// Downloads (once) and loads both models.
fn load_models() -> (models::Embedder, models::Reranker) {
    let data_dir = test_data();
    let rt = tokio::runtime::Runtime::new().unwrap();
    let emb = rt.block_on(models::ensure(&data_dir, &models::EMBEDDER, &|_, _| {})).unwrap();
    let rr = rt.block_on(models::ensure(&data_dir, &models::RERANKER, &|_, _| {})).unwrap();
    (models::Embedder::load(&emb).unwrap(), models::Reranker::load(&rr).unwrap())
}

fn dot(a: &[f32], b: &[f32]) -> f32 {
    a.iter().zip(b).map(|(x, y)| x * y).sum()
}

/// Same sentences, same model: the vectors must be the same as sentence-transformers' (the
/// reference file was written by rag-service's venv).
#[test]
#[ignore = "downloads the Ask models"]
fn minilm_vectors_match_python() {
    let (embedder, _) = load_models();
    let reference: Value = serde_json::from_str(
        &std::fs::read_to_string(manifest().join("src/rag/testdata/minilm_reference.json")).unwrap(),
    )
    .unwrap();
    let texts: Vec<String> = serde_json::from_value(reference["texts"].clone()).unwrap();
    let want: Vec<Vec<f32>> = serde_json::from_value(reference["vectors"].clone()).unwrap();
    let got = embedder.embed(&texts).unwrap();
    for (i, (g, w)) in got.iter().zip(&want).enumerate() {
        let cos = dot(g, w);
        println!("sentence {i}: cosine with Python = {cos:.6}");
        assert!(cos > 0.999, "sentence {i} differs from Python (cosine {cos})");
    }
}

/// The 25 answerable eval questions on the whole book (no Spoiler Shield), scored like
/// `python -m evals.run_evals vector`: a hit is the expected page among the 3 returned chunks.
/// Also scores the self-mode search (8 candidates, cross-encoder keeps the best 3).
#[test]
#[ignore = "downloads the Ask models and reads the 991-page eval book"]
fn hit_at_3_matches_python() {
    let evals = eval_questions("questions.json");
    let (embedder, reranker) = load_models();
    let book = eval_book(&embedder);

    let (mut plain, mut graded, mut total) = (0, 0, 0);
    let (mut fused, mut fused_graded) = (0, 0);
    for q in evals["questions"].as_array().unwrap() {
        if q["answerable"] != true {
            continue;
        }
        total += 1;
        let question = q["question"].as_str().unwrap();
        let want = q["page"].as_i64().unwrap();
        let qv = embedder.embed(&[question.to_string()]).unwrap().remove(0);

        let top3: Vec<i64> = store::search(&book, &qv, 3, None)
            .iter()
            .map(|&(i, _)| book.chunks[i].page)
            .collect();
        let hit = top3.contains(&want);
        plain += hit as usize;

        let found: Vec<usize> = store::search(&book, &qv, 8, None).iter().map(|h| h.0).collect();
        let kept = graded_pages(&reranker, &book, question, &found);
        graded += kept.contains(&want) as usize;

        // Hybrid: vector + BM25 fused, alone (3) and as the grader's 8 candidates (what Ask uses).
        let fused3: Vec<i64> =
            store::hybrid_search(&book, &qv, question, 3, None, None).iter().map(|&i| book.chunks[i].page).collect();
        fused += fused3.contains(&want) as usize;
        let cand = store::hybrid_search(&book, &qv, question, 8, None, None);
        fused_graded += graded_pages(&reranker, &book, question, &cand).contains(&want) as usize;

        println!(
            "q{:>2} want p.{want:<4} vector {:?} {} | graded {:?}",
            q["id"],
            top3,
            if hit { "hit " } else { "MISS" },
            kept
        );
    }
    println!("hit@3 vector {plain}/{total}, graded {graded}/{total} (Python: vector 20/25, rerank 21/25)");
    println!("hit@3 hybrid {fused}/{total}, hybrid graded {fused_graded}/{total} (Python fusion: 22/25)");
    // Ask uses the graded search, so it must do at least as well as Python's. Plain search
    // (only used before the grader model is downloaded) may lose one near-tie: the two PDF
    // readers break a few lines differently, which can swap the 3rd result (2026-11-27: q4
    // gets p.192 where Python gets p.191).
    assert!(graded >= 21, "graded search finds fewer pages than Python's 21/25: {graded}/{total}");
    assert!(plain >= 19, "plain search is more than one below Python's 20/25: {plain}/{total}");
    // Ask's candidates now come from hybrid search (2026-11-30: hybrid graded 22/25).
    assert!(fused_graded >= 22, "hybrid + grader found fewer pages than 22/25: {fused_graded}/{total}");
}

fn eval_questions(file: &str) -> Value {
    let path = manifest().join("../rag-service/evals").join(file);
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn eval_pdf() -> PathBuf {
    std::env::var("PAGETURN_EVAL_PDF").map(PathBuf::from).unwrap_or_else(|_| {
        manifest()
            .join("../rag-service/docs/_OceanofPDF.com_AI_Engineering_Building_Applications_-_Chip_Huyen.pdf")
    })
}

/// The grader's pick among `cand` (score above 0, best 3), as pages: what Ask answers from.
fn graded_pages(reranker: &models::Reranker, book: &store::BookIndex, question: &str, cand: &[usize]) -> Vec<i64> {
    graded_chunks(reranker, book, question, cand).iter().map(|&i| book.chunks[i].page).collect()
}

fn graded_chunks(reranker: &models::Reranker, book: &store::BookIndex, question: &str, cand: &[usize]) -> Vec<usize> {
    let texts: Vec<String> = cand.iter().map(|&i| book.chunks[i].text.clone()).collect();
    let mut scored: Vec<(f32, usize)> = reranker.score(question, &texts).unwrap().into_iter().zip(cand.iter().copied()).collect();
    scored.sort_by(|a, b| b.0.total_cmp(&a.0));
    scored.iter().filter(|s| s.0 > 0.0).take(3).map(|s| s.1).collect()
}

/// The eval book's text index, built as the app builds it.
fn eval_book(embedder: &models::Embedder) -> store::BookIndex {
    let pdf = eval_pdf();
    let started = std::time::Instant::now();
    // Same as the app's PDF helper (pdf.rs).
    let pages: Vec<String> = pdf_extract::extract_text_by_pages(&pdf)
        .expect("could not read the eval PDF")
        .iter()
        .map(|p| super::pdf::tidy(p))
        .collect();
    // For comparing with PyMuPDF's text of the same pages.
    std::fs::write(
        test_data().join("eval_pages.json"),
        serde_json::to_string(&pages).unwrap(),
    )
    .unwrap();
    let mut chunks = Vec::new();
    for (i, text) in pages.iter().enumerate() {
        for c in chunk::split_text(text) {
            chunks.push(store::Chunk { page: i as i64 + 1, text: c });
        }
    }
    let read_s = started.elapsed().as_secs_f32();
    let texts: Vec<String> = chunks.iter().map(|c| c.text.clone()).collect();
    let vecs: Vec<f32> = embedder.embed_all(&texts, &|_| {}).unwrap().into_iter().flatten().collect();
    println!(
        "{} pages, {} chunks (Python: 2,990); read {read_s:.1} s, embedded in {:.1} s",
        pages.len(),
        chunks.len(),
        started.elapsed().as_secs_f32() - read_s
    );
    store::BookIndex::new(chunks, vecs)
}

/// Picture search end to end in Rust (extraction, SigLIP, the picture list in hybrid search) on
/// the eval book, scored like `RAG_PICTURE_MODEL=siglip python -m evals.run_evals multimodal`:
/// Python got text 22/25 and figures 12/12 (2026-12-02).
#[test]
#[ignore = "needs the Ask and SigLIP models and the 991-page eval book"]
fn picture_search_matches_python() {
    let (embedder, reranker) = load_models();
    let rt = tokio::runtime::Runtime::new().unwrap();
    let dir = rt.block_on(models::ensure(&test_data(), &models::PICTURES, &|_, _| {})).unwrap();
    let siglip = models::PictureModel::load(&dir).unwrap();
    let text_book = eval_book(&embedder);

    let started = std::time::Instant::now();
    let out = test_data().join("eval_pictures");
    let _ = std::fs::remove_dir_all(&out);
    std::fs::create_dir_all(&out).unwrap();
    let doc = pdf_extract::Document::load(eval_pdf()).unwrap();
    let (found, skipped) = super::pictures::save_all(&doc, &out);
    let read_s = started.elapsed().as_secs_f32();
    let images: Vec<image::RgbImage> = found.iter().map(|(_, f)| image::open(f).unwrap().to_rgb8()).collect();
    let vecs = siglip.embed_images(&images, &|_| {}).unwrap();
    println!(
        "{} pictures ({skipped} skipped; Python: 161), read {read_s:.1} s, embedded in {:.1} s",
        found.len(),
        started.elapsed().as_secs_f32() - read_s
    );
    let book = text_book.with_pictures(found.iter().map(|p| p.0).collect(), vecs.into_iter().flatten().collect());

    let mut query_ms = Vec::new();
    for (file, python) in [("questions.json", 22), ("image_questions.json", 12)] {
        let (mut hits, mut graded, mut total) = (0, 0, 0);
        for q in eval_questions(file)["questions"].as_array().unwrap() {
            if q["answerable"] != true {
                continue;
            }
            total += 1;
            let question = q["question"].as_str().unwrap();
            let want = q["page"].as_i64().unwrap();
            let qv = embedder.embed(&[question.to_string()]).unwrap().remove(0);
            let t = std::time::Instant::now();
            let pq = siglip.embed_texts(&[question.to_string()]).unwrap().remove(0);
            query_ms.push(t.elapsed().as_secs_f64() * 1000.0);
            let top3: Vec<i64> = store::hybrid_search(&book, &qv, question, 3, None, Some(&pq))
                .iter()
                .map(|&i| book.chunks[i].page)
                .collect();
            hits += top3.contains(&want) as usize;
            // What Ask answers from: the grader's pick, plus the standing-out picture's chunk.
            let found = store::search_all(&book, &qv, question, 8, None, Some(&pq));
            let kept: Vec<usize> = graded_chunks(&reranker, &book, question, &found.chunks);
            let kept = super::answer::with_picture(kept, found.picture);
            graded += kept.iter().any(|&i| book.chunks[i].page == want) as usize;
            println!("q{:>3} want p.{want:<4} {:?} {}", q["id"], top3, if top3.contains(&want) { "hit" } else { "MISS" });
        }
        println!("{file}: hit@3 {hits}/{total} (Python: {python}/{total}), through Ask's grader {graded}/{total}");
        assert!(hits + 1 >= python, "{file}: {hits}/{total} is more than one below Python's {python}");
        if file == "questions.json" {
            assert!(graded >= 22, "Ask's text search got worse with pictures: {graded}/25");
        } else {
            assert!(graded + 1 >= python, "figure questions through Ask's grader: {graded}/{total}");
        }
    }
    query_ms.sort_by(f64::total_cmp);
    println!("SigLIP question vector: median {:.0} ms", query_ms[query_ms.len() / 2]);
    assert!(found.len() >= 150, "found {} pictures, Python finds 161", found.len());
}

/// Embedding speed: batch by batch in book order (the old way) vs `embed_all` with several
/// worker counts, on the first 768 chunks of the eval book (needs `eval_pages.json`, written by
/// `hit_at_3_matches_python`). Run in a release build to get real numbers:
///
///     cargo test --release --lib rag::parity::embedding_speed -- --ignored --nocapture
#[test]
#[ignore = "benchmark; needs the Ask models and eval_pages.json"]
fn embedding_speed() {
    let (embedder, _) = load_models();
    let pages: Vec<String> = serde_json::from_str(
        &std::fs::read_to_string(test_data().join("eval_pages.json")).expect("run hit_at_3 first"),
    )
    .unwrap();
    let texts: Vec<String> = pages.iter().flat_map(|p| chunk::split_text(p)).take(768).collect();

    let t = std::time::Instant::now();
    let mut old = Vec::new();
    for batch in texts.chunks(32) {
        old.extend(embedder.embed(batch).unwrap());
    }
    let base = t.elapsed().as_secs_f32();
    println!("old loop (book order, one batch at a time): {base:.1} s");

    for (batch, workers) in [(32, 1), (32, 2), (32, 4), (32, 6), (32, 8), (16, 6), (64, 4)] {
        let t = std::time::Instant::now();
        let new = embedder.embed_all_with(&texts, batch, workers, &|_| {}).unwrap();
        let s = t.elapsed().as_secs_f32();
        let worst = old.iter().zip(&new).map(|(a, b)| dot(a, b)).fold(1.0f32, f32::min);
        println!("sorted, batch {batch:>2}, {workers} workers: {s:5.1} s ({:.1}x), lowest cosine vs old {worst:.6}", base / s);
        assert!(worst > 0.9999, "embed_all changed the vectors");
    }
}

/// A5 by hand: the in-app Self-RAG answering through a real AI provider, the reader's Claude
/// plan (their installed Claude Code CLI), on the eval book. Spends a few dozen plan messages.
///
///     cargo test --release --lib rag::parity::a5_with_claude_plan -- --ignored --nocapture
#[test]
#[ignore = "uses the Claude plan through the installed Claude Code CLI"]
fn a5_with_claude_plan() {
    use crate::state::AppState;
    use std::sync::Mutex;

    let (embedder, _) = load_models();
    let pages: Vec<String> = serde_json::from_str(
        &std::fs::read_to_string(test_data().join("eval_pages.json")).expect("run hit_at_3 first"),
    )
    .unwrap();
    let mut chunks = Vec::new();
    for (i, text) in pages.iter().enumerate() {
        for c in chunk::split_text(text) {
            chunks.push(store::Chunk { page: i as i64 + 1, text: c });
        }
    }
    let texts: Vec<String> = chunks.iter().map(|c| c.text.clone()).collect();
    let vecs = embedder.embed_all(&texts, &|_| {}).unwrap();

    let mut conn = crate::db::open_in_memory().unwrap();
    conn.execute("INSERT INTO books (id, path, added_at) VALUES ('eval', 'eval.pdf', 1)", [])
        .unwrap();
    conn.execute("INSERT INTO settings (key, value_json) VALUES ('aiProvider', '\"claude\"')", [])
        .unwrap();
    store::save_book(&mut conn, "eval", "eval.pdf", models::EMBEDDER.name, &chunks, &vecs).unwrap();
    let state = AppState { db: Mutex::new(conn), data_dir: test_data() };

    let end = 10_000;
    let cases: [(&str, i64, &str); 7] = [
        ("What does a tokenizer do to a word like \"cooking\"?", end, "answer citing p.36"),
        ("What is the difference between greedy sampling and sampling with temperature?", end, "answer near p.191"),
        ("What is LoRA and why is it cheaper than full finetuning?", end, "answer near p.604"),
        ("Who won the 2018 FIFA World Cup?", end, "refusal, no pages"),
        ("thanks!", end, "chat reply, no pages"),
        ("What is LoRA and why is it cheaper than full finetuning?", 300, "You haven't got there yet."),
        ("What is a tokenizer?", 300, "answer, every page <= 300"),
    ];
    let rt = tokio::runtime::Runtime::new().unwrap();
    for (question, page, expect) in cases {
        let t = std::time::Instant::now();
        let reply = rt.block_on(super::answer::ask(&state, "eval", question, page));
        let answer = reply["answer"].as_str().unwrap_or("").replace('\n', " ");
        println!(
            "\nQ ({expect}; reader at p.{page}): {question}\n  {:.1}s ok={} pages={} checks={}\n  A: {}",
            t.elapsed().as_secs_f32(),
            reply["ok"],
            reply["pages"],
            reply["checks"],
            answer.chars().take(400).collect::<String>()
        );
        assert_eq!(reply["ok"], true, "error: {reply}");
        let leaked = reply["pages"].as_array().unwrap().iter().any(|p| p.as_i64().unwrap() > page);
        assert!(!leaked, "cited a page past the reader: {reply}");
    }
}

/// SigLIP in Rust must give Python's vectors (testdata/siglip/reference.json, written by
/// rag-service/siglip_reference.py) for the same pictures and texts.
#[test]
#[ignore = "downloads the SigLIP picture model (about 800 MB)"]
fn siglip_vectors_match_python() {
    let data_dir = test_data();
    let rt = tokio::runtime::Runtime::new().unwrap();
    let downloaded = rt.block_on(models::ensure(&data_dir, &models::PICTURES, &|_, _| {})).unwrap();
    // The installer's f16 copy too, when scripts/fetch-models.mjs has made it.
    let shipped = manifest().join("../resources/models").join(models::PICTURES.name);
    for dir in [downloaded, shipped].into_iter().filter(|d| d.join("model.safetensors").exists()) {
        println!("{}", dir.display());
        check_siglip(&models::PictureModel::load(&dir).unwrap());
    }
}

fn check_siglip(model: &models::PictureModel) {
    let folder = manifest().join("src/rag/testdata/siglip");
    let reference: Value =
        serde_json::from_str(&std::fs::read_to_string(folder.join("reference.json")).unwrap()).unwrap();

    let names: Vec<String> = serde_json::from_value(reference["images"].clone()).unwrap();
    let images: Vec<image::RgbImage> =
        names.iter().map(|n| image::open(folder.join(n)).unwrap().to_rgb8()).collect();
    let want: Vec<Vec<f32>> = serde_json::from_value(reference["image_vectors"].clone()).unwrap();
    let got = model.embed_images(&images, &|_| {}).unwrap();
    for (n, (g, w)) in names.iter().zip(got.iter().zip(&want)) {
        let cos = dot(g, w);
        println!("picture {n}: cosine with Python = {cos:.6}");
        assert!(cos > 0.995, "picture {n} differs from Python (cosine {cos})");
    }

    let texts: Vec<String> = serde_json::from_value(reference["texts"].clone()).unwrap();
    let want: Vec<Vec<f32>> = serde_json::from_value(reference["text_vectors"].clone()).unwrap();
    let got = model.embed_texts(&texts).unwrap();
    for (i, (g, w)) in got.iter().zip(&want).enumerate() {
        let cos = dot(g, w);
        println!("text {i}: cosine with Python = {cos:.6}");
        assert!(cos > 0.999, "text {i} differs from Python (cosine {cos})");
    }
}
