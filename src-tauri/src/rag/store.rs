//! Where Ask's index lives: tables in the app's own SQLite file (migrations 006, 007), plus an
//! in-memory copy of the open book's vectors for search. A book has a few thousand chunks, so
//! comparing the question with every chunk takes milliseconds; no vector index is needed.
use super::{keyword, pictures};
use rusqlite::{params, Connection, OptionalExtension};
use std::collections::HashMap;
use std::sync::{Arc, Mutex, OnceLock};

pub const DIM: usize = 384;
/// SigLIP's vector size (picture search).
pub const PICTURE_DIM: usize = 768;

#[derive(Debug, Clone, PartialEq)]
pub struct Chunk {
    pub page: i64,
    pub text: String,
}

/// One book's chunks, their vectors row by row (`vecs` holds DIM floats per chunk), the
/// keyword index over their text, and its pictures' pages and SigLIP vectors (PICTURE_DIM each).
pub struct BookIndex {
    pub chunks: Vec<Chunk>,
    pub vecs: Vec<f32>,
    pub bm25: keyword::Bm25,
    pub picture_pages: Vec<i64>,
    pub picture_vecs: Vec<f32>,
}

impl BookIndex {
    pub fn new(chunks: Vec<Chunk>, vecs: Vec<f32>) -> Self {
        let texts: Vec<&str> = chunks.iter().map(|c| c.text.as_str()).collect();
        let bm25 = keyword::Bm25::new(&texts);
        BookIndex { chunks, vecs, bm25, picture_pages: Vec::new(), picture_vecs: Vec::new() }
    }

    pub fn with_pictures(mut self, pages: Vec<i64>, vecs: Vec<f32>) -> Self {
        self.picture_pages = pages;
        self.picture_vecs = vecs;
        self
    }

    pub fn has_pictures(&self) -> bool {
        !self.picture_pages.is_empty()
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct Indexed {
    pub state: String,
    pub chunks: i64,
    pub path: String,
    pub model: String,
    pub error: Option<String>,
    /// SigLIP's name once the book's pictures are indexed, else None.
    pub picture_model: Option<String>,
    pub pictures: Option<i64>,
}

fn now() -> i64 {
    chrono::Utc::now().timestamp_millis()
}

pub fn to_blob(v: &[f32]) -> Vec<u8> {
    v.iter().flat_map(|x| x.to_le_bytes()).collect()
}

pub fn from_blob(b: &[u8]) -> Vec<f32> {
    b.chunks_exact(4)
        .map(|c| f32::from_le_bytes([c[0], c[1], c[2], c[3]]))
        .collect()
}

pub fn indexed(c: &Connection, book_id: &str) -> rusqlite::Result<Option<Indexed>> {
    c.query_row(
        "SELECT state, chunks, path, model, error, picture_model, pictures FROM ask_books WHERE book_id = ?1",
        [book_id],
        |r| {
            Ok(Indexed {
                state: r.get(0)?,
                chunks: r.get(1)?,
                path: r.get(2)?,
                model: r.get(3)?,
                error: r.get(4)?,
                picture_model: r.get(5)?,
                pictures: r.get(6)?,
            })
        },
    )
    .optional()
}

/// Replaces the book's chunks in one transaction (a crash never leaves half a book). Its
/// pictures are dropped too: they are indexed again after the text.
pub fn save_book(
    c: &mut Connection,
    book_id: &str,
    path: &str,
    model: &str,
    chunks: &[Chunk],
    vecs: &[Vec<f32>],
) -> rusqlite::Result<()> {
    let tx = c.transaction()?;
    tx.execute("DELETE FROM ask_chunks WHERE book_id = ?1", [book_id])?;
    tx.execute("DELETE FROM ask_pictures WHERE book_id = ?1", [book_id])?;
    {
        let mut ins = tx.prepare(
            "INSERT INTO ask_chunks (book_id, idx, page, text, vec) VALUES (?1, ?2, ?3, ?4, ?5)",
        )?;
        for (i, (ch, v)) in chunks.iter().zip(vecs).enumerate() {
            ins.execute(params![book_id, i as i64, ch.page, ch.text, to_blob(v)])?;
        }
    }
    tx.execute(
        "INSERT OR REPLACE INTO ask_books (book_id, state, chunks, path, model, error, updated_at)
         VALUES (?1, 'done', ?2, ?3, ?4, NULL, ?5)",
        params![book_id, chunks.len() as i64, path, model, now()],
    )?;
    tx.commit()?;
    forget(book_id);
    Ok(())
}

/// Replaces the book's pictures (page and SigLIP vector each) and marks them indexed with
/// `model`. The text index must be saved first.
pub fn save_pictures(
    c: &mut Connection,
    book_id: &str,
    model: &str,
    pages: &[i64],
    vecs: &[Vec<f32>],
) -> rusqlite::Result<()> {
    let tx = c.transaction()?;
    tx.execute("DELETE FROM ask_pictures WHERE book_id = ?1", [book_id])?;
    {
        let mut ins =
            tx.prepare("INSERT INTO ask_pictures (book_id, idx, page, vec) VALUES (?1, ?2, ?3, ?4)")?;
        for (i, (page, v)) in pages.iter().zip(vecs).enumerate() {
            ins.execute(params![book_id, i as i64, page, to_blob(v)])?;
        }
    }
    tx.execute(
        "UPDATE ask_books SET pictures = ?2, picture_model = ?3 WHERE book_id = ?1",
        params![book_id, pages.len() as i64, model],
    )?;
    tx.commit()?;
    forget(book_id);
    Ok(())
}

pub fn save_failure(
    c: &Connection,
    book_id: &str,
    path: &str,
    model: &str,
    error: &str,
) -> rusqlite::Result<()> {
    c.execute(
        "INSERT OR REPLACE INTO ask_books (book_id, state, chunks, path, model, error, updated_at)
         VALUES (?1, 'failed', 0, ?2, ?3, ?4, ?5)",
        params![book_id, path, model, error, now()],
    )?;
    Ok(())
}

fn load(c: &Connection, book_id: &str) -> rusqlite::Result<BookIndex> {
    let mut stmt =
        c.prepare("SELECT page, text, vec FROM ask_chunks WHERE book_id = ?1 ORDER BY idx")?;
    let mut chunks = Vec::new();
    let mut vecs = Vec::new();
    let rows = stmt.query_map([book_id], |r| {
        Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?, r.get::<_, Vec<u8>>(2)?))
    })?;
    for row in rows {
        let (page, text, blob) = row?;
        let v = from_blob(&blob);
        if v.len() != DIM {
            continue; // written by another model: ignored until the book is indexed again
        }
        chunks.push(Chunk { page, text });
        vecs.extend(v);
    }
    let mut stmt = c.prepare("SELECT page, vec FROM ask_pictures WHERE book_id = ?1 ORDER BY idx")?;
    let mut pages = Vec::new();
    let mut pvecs = Vec::new();
    let rows = stmt.query_map([book_id], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, Vec<u8>>(1)?)))?;
    for row in rows {
        let (page, blob) = row?;
        let v = from_blob(&blob);
        if v.len() == PICTURE_DIM {
            pages.push(page);
            pvecs.extend(v);
        }
    }
    Ok(BookIndex::new(chunks, vecs).with_pictures(pages, pvecs))
}

fn cache() -> &'static Mutex<HashMap<String, Arc<BookIndex>>> {
    static C: OnceLock<Mutex<HashMap<String, Arc<BookIndex>>>> = OnceLock::new();
    C.get_or_init(|| Mutex::new(HashMap::new()))
}

/// Drops the cached copy (after indexing again, or when a book is removed).
pub fn forget(book_id: &str) {
    cache().lock().unwrap_or_else(|e| e.into_inner()).remove(book_id);
}

/// The book's index, read from SQLite once and then kept in memory. Only the last few books
/// asked about stay cached.
pub fn book(c: &Connection, book_id: &str) -> rusqlite::Result<Arc<BookIndex>> {
    if let Some(b) = cache().lock().unwrap_or_else(|e| e.into_inner()).get(book_id) {
        return Ok(b.clone());
    }
    let b = Arc::new(load(c, book_id)?);
    let mut map = cache().lock().unwrap_or_else(|e| e.into_inner());
    if map.len() >= 3 {
        map.clear();
    }
    map.insert(book_id.to_string(), b.clone());
    Ok(b)
}

/// Indices of the `k` chunks most similar to `query` (a unit vector), best first, among
/// chunks on pages up to `max_page`.
pub fn search(book: &BookIndex, query: &[f32], k: usize, max_page: Option<i64>) -> Vec<(usize, f32)> {
    let mut scored: Vec<(usize, f32)> = book
        .chunks
        .iter()
        .enumerate()
        .filter(|(_, c)| max_page.map_or(true, |m| c.page <= m))
        .map(|(i, _)| {
            let v = &book.vecs[i * DIM..(i + 1) * DIM];
            (i, v.iter().zip(query).map(|(a, b)| a * b).sum())
        })
        .collect();
    scored.sort_by(|a, b| b.1.total_cmp(&a.1));
    scored.truncate(k);
    scored
}

/// The `k` best chunks for a question by vector and keyword search together (Reciprocal Rank
/// Fusion), best first, among chunks on pages up to `max_page`. `query` is the question's vector.
/// `picture_query` (the question's SigLIP vector) adds the book's pictures as a third list when
/// one clearly stands out (a figure question; see pictures.rs); each picture stands for a chunk
/// on its page.
pub fn hybrid_search(
    book: &BookIndex,
    query: &[f32],
    text: &str,
    k: usize,
    max_page: Option<i64>,
    picture_query: Option<&[f32]>,
) -> Vec<usize> {
    search_all(book, query, text, k, max_page, picture_query).chunks
}

/// What `search_all` found: the fused chunks, best first, and the chunk standing for the best
/// picture when the picture list joined (Ask keeps it past the grader, which reads text only).
pub struct Found {
    pub chunks: Vec<usize>,
    pub picture: Option<usize>,
}

/// `hybrid_search`, also telling which chunk the best picture brought in.
pub fn search_all(
    book: &BookIndex,
    query: &[f32],
    text: &str,
    k: usize,
    max_page: Option<i64>,
    picture_query: Option<&[f32]>,
) -> Found {
    let pool = keyword::FUSION_POOL;
    let vector: Vec<usize> = search(book, query, pool, max_page).into_iter().map(|h| h.0).collect();
    let allowed = |i: usize| max_page.map_or(true, |m| book.chunks[i].page <= m);
    let words: Vec<usize> =
        book.bm25.top(&keyword::tokens(text), pool, allowed).into_iter().map(|h| h.0).collect();
    let picture_hits = picture_query.map(|q| picture_chunks(book, q, max_page, &vector, &words)).unwrap_or_default();
    let Some(&picture) = picture_hits.first() else {
        return Found { chunks: keyword::fuse(&[vector, words], k), picture: None };
    };
    let chunks = keyword::fuse_weighted(&[vector, words, picture_hits], &[1.0, 1.0, pictures::WEIGHT], k);
    Found { chunks, picture: Some(picture) }
}

/// The picture list for hybrid search: chunks standing for the closest pictures, best first;
/// empty unless the closest picture stands out.
fn picture_chunks(book: &BookIndex, q: &[f32], max_page: Option<i64>, vector: &[usize], words: &[usize]) -> Vec<usize> {
    if !book.has_pictures() || q.len() != PICTURE_DIM {
        return Vec::new();
    }
    let found = pictures::closest(&book.picture_vecs, &book.picture_pages, q, pictures::POOL, max_page);
    if !pictures::stands_out(&found) {
        return Vec::new();
    }
    let chunk_pages: Vec<i64> = book.chunks.iter().map(|c| c.page).collect();
    let ranked: Vec<usize> = vector.iter().chain(words).copied().collect();
    let mut hits = Vec::new();
    for (i, _) in found {
        if let Some(c) = pictures::page_chunk(book.picture_pages[i], &chunk_pages, &ranked) {
            if !hits.contains(&c) {
                hits.push(c);
            }
        }
    }
    hits
}

/// Chunks up to `max_page` whose text contains `name` exactly (Who is this?), in page order.
pub fn mentions(book: &BookIndex, name: &str, max_page: i64) -> Vec<usize> {
    book.chunks
        .iter()
        .enumerate()
        .filter(|(_, c)| c.page <= max_page && c.text.contains(name))
        .map(|(i, _)| i)
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn unit(at: usize) -> Vec<f32> {
        let mut v = vec![0.0; DIM];
        v[at] = 1.0;
        v
    }

    fn db_with_book() -> Connection {
        let c = crate::db::open_in_memory().unwrap();
        c.execute("INSERT INTO books (id, path, added_at) VALUES ('b', 'x.pdf', 1)", [])
            .unwrap();
        c
    }

    fn chunks() -> Vec<Chunk> {
        [(1, "LoRA trains few weights"), (5, "QLoRA quantizes"), (9, "RLHF uses LoRA")]
            .iter()
            .map(|(p, t)| Chunk { page: *p, text: t.to_string() })
            .collect()
    }

    #[test]
    fn saves_loads_and_searches_a_book() {
        let mut c = db_with_book();
        save_book(&mut c, "b", "x.pdf", "m", &chunks(), &[unit(0), unit(1), unit(2)]).unwrap();
        assert_eq!(indexed(&c, "b").unwrap().unwrap().chunks, 3);
        let b = book(&c, "b").unwrap();
        let q: Vec<f32> = (0..DIM).map(|i| if i == 2 { 0.9 } else if i == 0 { 0.4 } else { 0.0 }).collect();
        let hits = search(&b, &q, 2, None);
        assert_eq!(hits.iter().map(|h| h.0).collect::<Vec<_>>(), vec![2, 0]);
        // Spoiler Shield: page 9 is past the reader.
        assert_eq!(search(&b, &q, 2, Some(5))[0].0, 0);
        assert_eq!(mentions(&b, "LoRA", 5), vec![0, 1]);
        // Fusion: "QLoRA" is only found by its word (the vector points elsewhere), and still
        // makes the top 2; the Spoiler Shield applies to the keyword side too.
        assert!(hybrid_search(&b, &q, "QLoRA", 2, None, None).contains(&1));
        assert!(!hybrid_search(&b, &q, "RLHF", 3, Some(5), None).contains(&2));
        forget("b");
    }

    fn picture(at: usize, lean: f32) -> Vec<f32> {
        let mut v = vec![0.0; PICTURE_DIM];
        v[at] = 1.0 - lean;
        v[at + 1] = lean;
        v
    }

    #[test]
    fn pictures_are_saved_searched_and_dropped_when_the_text_is_indexed_again() {
        let mut c = db_with_book();
        save_book(&mut c, "b", "x.pdf", "m", &chunks(), &[unit(0), unit(1), unit(2)]).unwrap();
        assert_eq!(indexed(&c, "b").unwrap().unwrap().picture_model, None);
        // Picture on page 5 matches the question; the one on page 1 doesn't.
        save_pictures(&mut c, "b", "siglip", &[1, 5], &[picture(10, 0.0), picture(0, 0.0)]).unwrap();
        let i = indexed(&c, "b").unwrap().unwrap();
        assert_eq!((i.picture_model.as_deref(), i.pictures), (Some("siglip"), Some(2)));

        let b = book(&c, "b").unwrap();
        assert_eq!(b.picture_pages, vec![1, 5]);
        // A text query pointing at chunk 0, a picture query at page 5's picture: with pictures,
        // page 5's chunk (1) comes first; without, chunk 0 does.
        let q = unit(0);
        let pq = picture(0, 0.0);
        assert_eq!(hybrid_search(&b, &q, "nothing", 1, None, None), vec![0]);
        assert_eq!(hybrid_search(&b, &q, "nothing", 1, None, Some(&pq)), vec![1]);
        assert_eq!(search_all(&b, &q, "nothing", 3, None, Some(&pq)).picture, Some(1));
        assert_eq!(search_all(&b, &q, "nothing", 3, None, None).picture, None);
        // Spoiler Shield: at page 3 the page-5 picture is out, and so is the picture list
        // (one picture left can't stand out).
        assert_eq!(hybrid_search(&b, &q, "nothing", 1, Some(3), Some(&pq)), vec![0]);
        // A picture query that matches both pictures about equally: no picture list.
        let unsure: Vec<f32> = (0..PICTURE_DIM).map(|i| if i == 0 || i == 10 { 0.7071 } else { 0.0 }).collect();
        assert_eq!(hybrid_search(&b, &q, "nothing", 1, None, Some(&unsure)), vec![0]);

        save_book(&mut c, "b", "x.pdf", "m", &chunks(), &[unit(0), unit(1), unit(2)]).unwrap();
        assert_eq!(indexed(&c, "b").unwrap().unwrap().picture_model, None);
        assert!(!book(&c, "b").unwrap().has_pictures());
        forget("b");
    }

    #[test]
    fn indexing_again_replaces_the_old_chunks() {
        let mut c = db_with_book();
        save_book(&mut c, "b", "x.pdf", "m", &chunks(), &[unit(0), unit(1), unit(2)]).unwrap();
        save_book(&mut c, "b", "x.pdf", "m", &chunks()[..1], &[unit(0)]).unwrap();
        assert_eq!(book(&c, "b").unwrap().chunks.len(), 1);
        forget("b");
    }

    #[test]
    fn removing_the_book_removes_its_index() {
        let mut c = db_with_book();
        save_book(&mut c, "b", "x.pdf", "m", &chunks(), &[unit(0), unit(1), unit(2)]).unwrap();
        c.execute("DELETE FROM books WHERE id = 'b'", []).unwrap();
        let n: i64 = c.query_row("SELECT count(*) FROM ask_chunks", [], |r| r.get(0)).unwrap();
        assert_eq!(n, 0);
        assert!(indexed(&c, "b").unwrap().is_none());
    }

    #[test]
    fn blobs_round_trip() {
        let v = vec![0.5f32, -1.25, 3.0];
        assert_eq!(from_blob(&to_blob(&v)), v);
    }
}
