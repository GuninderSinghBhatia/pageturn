"""Keyword search (BM25) and fusion with vector search (Reciprocal Rank Fusion).

bm25:   scores passages by the question's words. A word counts more when it is rare in the book
        (IDF) and when it appears often in a passage, with diminishing returns (k1), and less in
        long passages (b). Finds exact terms vector search can miss: names, numbers, jargon.
fusion: vector and BM25 each rank FUSION_POOL passages; a passage scores 1/(RRF_K + rank) in each
        list it appears in, summed. Ranks, not raw scores, so the two scales never need matching.

Written by hand, not with a library, so the app's Rust port (src-tauri/src/rag/keyword.rs) can
match it exactly: same tokens, same stopwords, same formula.
"""
import math
import re
from collections import Counter

K1 = 1.5
B = 0.75
RRF_K = 60
FUSION_POOL = 20

# Question words and glue words: they match almost every passage, so they only add noise.
STOPWORDS = frozenset("""
a about above after again against all am an and any are as at be because been before being below
between both but by can could did do does doing down during each few for from further had has have
having he her here hers herself him himself his how i if in into is it its itself just me more most
my myself no nor not now of off on once only or other our ours ourselves out over own same she
should so some such than that the their theirs them themselves then there these they this those
through to too under until up very was we were what when where which while who whom why will with
would you your yours yourself yourselves s t don
""".split())

_WORD = re.compile(r"[a-z0-9]+")


def tokens(text: str) -> list[str]:
    """Lowercase letter/digit runs, stopwords removed ("GPT-4's" -> gpt, 4)."""
    return [w for w in _WORD.findall(text.lower()) if w not in STOPWORDS]


class Bm25:
    """BM25 (Okapi) over a fixed list of passages."""

    def __init__(self, docs: list[str]):
        self.counts = [Counter(tokens(d)) for d in docs]
        self.lengths = [sum(c.values()) for c in self.counts]
        self.avg_len = (sum(self.lengths) / len(docs)) if docs else 0.0
        df = Counter(w for c in self.counts for w in c)
        n = len(docs)
        # The +1 inside the log keeps IDF positive even for words in most passages (Lucene's form).
        self.idf = {w: math.log(1 + (n - f + 0.5) / (f + 0.5)) for w, f in df.items()}
        # Word -> passages containing it, so a query only touches passages that can score.
        self.postings: dict[str, list[int]] = {}
        for i, c in enumerate(self.counts):
            for w in c:
                self.postings.setdefault(w, []).append(i)

    def top(self, query: list[str], k: int, allowed=None) -> list[tuple[int, float]]:
        """The k best (passage index, score), best first; passages with no query word are left
        out. allowed(i) -> bool filters passages (the Spoiler Shield's page limit)."""
        scores: dict[int, float] = {}
        for w in sorted(set(query)):  # sorted: same float sums as the Rust port
            idf = self.idf.get(w)
            if idf is None:
                continue
            for i in self.postings[w]:
                if allowed is not None and not allowed(i):
                    continue
                tf = self.counts[i][w]
                norm = K1 * (1 - B + B * self.lengths[i] / self.avg_len)
                scores[i] = scores.get(i, 0.0) + idf * tf * (K1 + 1) / (tf + norm)
        # Ties by index, so Python and Rust return the same order.
        return sorted(scores.items(), key=lambda s: (-s[1], s[0]))[:k]


def fuse(rankings: list[list], k: int, weights: list[float] | None = None) -> list:
    """Reciprocal Rank Fusion: items best first by the sum of weight/(RRF_K + rank) over the lists
    (rank starts at 1; every weight is 1 unless given). Ties keep the order items were first seen in."""
    scores: dict = {}
    for ranking, weight in zip(rankings, weights or [1.0] * len(rankings)):
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + weight / (RRF_K + rank)
    order = {item: n for n, item in enumerate(scores)}
    return sorted(scores, key=lambda item: (-scores[item], order[item]))[:k]
