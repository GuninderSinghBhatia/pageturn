//! Keyword search (BM25) and Reciprocal Rank Fusion with vector search: a port of
//! rag-service/keyword_search.py, kept identical (same tokens, stopwords, formula, tie order).
//!
//! BM25 finds exact terms vector search can miss (names, numbers, jargon). Fusion ranks the
//! book both ways and adds 1/(RRF_K + rank) from each list, so the two score scales never need
//! matching. On the 25 eval questions (2026-11-30): vector 20/25, BM25 18/25, fusion 22/25.
use std::collections::HashMap;

const K1: f64 = 1.5;
const B: f64 = 0.75;
const RRF_K: f64 = 60.0;
/// Passages each search ranks before fusing.
pub const FUSION_POOL: usize = 20;

const STOPWORDS: &[&str] = &[
    "a", "about", "above", "after", "again", "against", "all", "am", "an", "and", "any", "are",
    "as", "at", "be", "because", "been", "before", "being", "below", "between", "both", "but",
    "by", "can", "could", "did", "do", "does", "doing", "down", "during", "each", "few", "for",
    "from", "further", "had", "has", "have", "having", "he", "her", "here", "hers", "herself",
    "him", "himself", "his", "how", "i", "if", "in", "into", "is", "it", "its", "itself", "just",
    "me", "more", "most", "my", "myself", "no", "nor", "not", "now", "of", "off", "on", "once",
    "only", "or", "other", "our", "ours", "ourselves", "out", "over", "own", "same", "she",
    "should", "so", "some", "such", "than", "that", "the", "their", "theirs", "them",
    "themselves", "then", "there", "these", "they", "this", "those", "through", "to", "too",
    "under", "until", "up", "very", "was", "we", "were", "what", "when", "where", "which",
    "while", "who", "whom", "why", "will", "with", "would", "you", "your", "yours", "yourself",
    "yourselves", "s", "t", "don",
];

/// Lowercase ASCII letter/digit runs, stopwords removed ("GPT-4's" -> gpt, 4).
pub fn tokens(text: &str) -> Vec<String> {
    text.to_lowercase()
        .split(|c: char| !(c.is_ascii_lowercase() || c.is_ascii_digit()))
        .filter(|w| !w.is_empty() && !STOPWORDS.contains(w))
        .map(str::to_string)
        .collect()
}

/// BM25 (Okapi) over one book's chunks, built once when the book is loaded.
pub struct Bm25 {
    /// Word -> (chunk, count in that chunk), chunks in order.
    postings: HashMap<String, Vec<(usize, u32)>>,
    idf: HashMap<String, f64>,
    lengths: Vec<f64>,
    avg_len: f64,
}

impl Bm25 {
    pub fn new<S: AsRef<str>>(docs: &[S]) -> Self {
        let mut postings: HashMap<String, Vec<(usize, u32)>> = HashMap::new();
        let mut lengths = Vec::with_capacity(docs.len());
        for (i, d) in docs.iter().enumerate() {
            let words = tokens(d.as_ref());
            lengths.push(words.len() as f64);
            let mut counts: HashMap<String, u32> = HashMap::new();
            for w in words {
                *counts.entry(w).or_default() += 1;
            }
            for (w, n) in counts {
                postings.entry(w).or_default().push((i, n));
            }
        }
        let n = docs.len() as f64;
        // The +1 inside the log keeps IDF positive even for words in most chunks (Lucene's form).
        let idf = postings
            .iter()
            .map(|(w, p)| {
                let f = p.len() as f64;
                (w.clone(), (1.0 + (n - f + 0.5) / (f + 0.5)).ln())
            })
            .collect();
        let avg_len = if docs.is_empty() { 0.0 } else { lengths.iter().sum::<f64>() / n };
        Bm25 { postings, idf, lengths, avg_len }
    }

    /// The k best (chunk, score), best first; chunks with no query word are left out.
    /// `allowed(i)` filters chunks (the Spoiler Shield's page limit).
    pub fn top(&self, query: &[String], k: usize, allowed: impl Fn(usize) -> bool) -> Vec<(usize, f64)> {
        // Sorted and unique: the same float sums as the Python version.
        let mut words: Vec<&String> = query.iter().collect();
        words.sort();
        words.dedup();
        let mut scores: HashMap<usize, f64> = HashMap::new();
        for w in words {
            let (Some(idf), Some(list)) = (self.idf.get(w), self.postings.get(w)) else { continue };
            for &(i, tf) in list {
                if !allowed(i) {
                    continue;
                }
                let tf = tf as f64;
                let norm = K1 * (1.0 - B + B * self.lengths[i] / self.avg_len);
                *scores.entry(i).or_default() += idf * tf * (K1 + 1.0) / (tf + norm);
            }
        }
        let mut ranked: Vec<(usize, f64)> = scores.into_iter().collect();
        // Ties by index, so Python and Rust return the same order.
        ranked.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(&b.0)));
        ranked.truncate(k);
        ranked
    }
}

/// Reciprocal Rank Fusion: items best first by the sum of 1/(RRF_K + rank) over the lists (rank
/// starts at 1). Ties keep the order items were first seen in.
pub fn fuse(rankings: &[Vec<usize>], k: usize) -> Vec<usize> {
    fuse_weighted(rankings, &vec![1.0; rankings.len()], k)
}

/// `fuse` with a weight per list: each list adds weight/(RRF_K + rank) (Python's `fuse(...,
/// weights)`). Picture search counts its list double.
pub fn fuse_weighted(rankings: &[Vec<usize>], weights: &[f64], k: usize) -> Vec<usize> {
    let mut order: Vec<usize> = Vec::new();
    let mut scores: HashMap<usize, f64> = HashMap::new();
    for (ranking, weight) in rankings.iter().zip(weights) {
        for (rank, &item) in ranking.iter().enumerate() {
            if !scores.contains_key(&item) {
                order.push(item);
            }
            *scores.entry(item).or_default() += weight / (RRF_K + rank as f64 + 1.0);
        }
    }
    let mut ranked: Vec<(usize, usize)> = order.into_iter().enumerate().map(|(n, item)| (n, item)).collect();
    ranked.sort_by(|a, b| scores[&b.1].total_cmp(&scores[&a.1]).then(a.0.cmp(&b.0)));
    ranked.into_iter().map(|(_, item)| item).take(k).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn top_ids(docs: &[&str], q: &str, k: usize) -> Vec<usize> {
        Bm25::new(docs).top(&tokens(q), k, |_| true).into_iter().map(|h| h.0).collect()
    }

    #[test]
    fn tokens_lowercases_splits_and_drops_stopwords() {
        assert_eq!(tokens("What is a Tokenizer? It's GPT-4's!"), vec!["tokenizer", "gpt", "4"]);
    }

    #[test]
    fn bm25_ranks_the_passage_with_the_rare_word_first() {
        let docs = ["the cat sat on the mat", "a tokenizer splits words into tokens", "the dog sat"];
        assert_eq!(top_ids(&docs, "what does a tokenizer do", 3)[0], 1);
    }

    #[test]
    fn bm25_skips_passages_with_no_query_word() {
        assert_eq!(top_ids(&["alpha beta", "gamma delta"], "alpha", 5), vec![0]);
    }

    #[test]
    fn bm25_prefers_shorter_passage_for_the_same_count() {
        let long = format!("lora {}", "filler ".repeat(50));
        assert_eq!(top_ids(&[long.as_str(), "lora adapters"], "lora", 2)[0], 1);
    }

    #[test]
    fn bm25_allowed_filters_passages() {
        let hits = Bm25::new(&["lora one", "lora two"]).top(&tokens("lora"), 5, |i| i == 1);
        assert_eq!(hits.into_iter().map(|h| h.0).collect::<Vec<_>>(), vec![1]);
    }

    #[test]
    fn fuse_rewards_passages_found_by_both_lists() {
        assert_eq!(fuse(&[vec![1, 7, 3], vec![9, 7, 4]], 3)[0], 7);
    }

    #[test]
    fn a_heavier_list_wins_the_fusion() {
        // Items 0 and 9 both come first in one list: a tie, which item 0 wins by being seen
        // first, until the second list counts double.
        let lists = vec![vec![0, 1], vec![9]];
        assert_eq!(fuse_weighted(&lists, &[1.0, 1.0], 1), vec![0]);
        assert_eq!(fuse_weighted(&lists, &[1.0, 2.0], 1), vec![9]);
        assert_eq!(fuse(&lists, 3), fuse_weighted(&lists, &[1.0, 1.0], 3));
    }

    #[test]
    fn fuse_keeps_order_for_a_single_list() {
        assert_eq!(fuse(&[vec![5, 2, 8]], 3), vec![5, 2, 8]);
    }
}
