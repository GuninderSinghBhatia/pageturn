from dotenv import load_dotenv
import chromadb
from sentence_transformers import SentenceTransformer
load_dotenv()
import os
from pathlib import Path
from desktop_model import llm
from tree import invoke_paced
from typing import List

# Anchored to this file, so the same index is used wherever the service is started from.
client = chromadb.PersistentClient(path=str(Path(__file__).parent / "data" / "chroma"))
collection = client.get_or_create_collection("books")

model = SentenceTransformer("all-MiniLM-L6-v2")

# --- One index per book --------------------------------------------------------------------------
# Every chunk carries a book_id; each search is filtered to one book. The app sends its own id for
# the open book (a content hash). data/books.json maps app ids to index ids for books indexed under
# another name (the first book was indexed as "book1"). A request without a book id means "book1",
# so older clients keep working.
DEFAULT_BOOK = "book1"
BOOKS_FILE = Path(__file__).parent / "data" / "books.json"


def book_aliases() -> dict:
    """App book id -> index book id, from data/books.json (empty when the file is missing)."""
    if not BOOKS_FILE.exists():
        return {}
    import json

    return json.loads(BOOKS_FILE.read_text(encoding="utf-8"))


def resolve_book(app_book_id: str | None) -> str | None:
    """The index id for the app's book, or None when that book has not been indexed."""
    if not app_book_id:
        return DEFAULT_BOOK
    book = book_aliases().get(app_book_id, app_book_id)
    found = collection.get(where={"book_id": book}, limit=1, include=[])
    return book if found["ids"] else None


def book_where(book_id: str | None, max_page: int | None = None) -> dict | None:
    """Chroma filter for one book and, for the Spoiler Shield, pages up to max_page."""
    parts = []
    if book_id:
        parts.append({"book_id": book_id})
    if max_page is not None:
        parts.append({"page": {"$lte": max_page}})
    if not parts:
        return None
    return parts[0] if len(parts) == 1 else {"$and": parts}

def retrieve(question: str, mode: str | None = None, where: dict | None = None, k: int = 3, max_page: int | None = None,
             book_id: str | None = DEFAULT_BOOK):
    """Top-k passages for a question.

    mode: "vector" (similarity search), "tree" (an LLM picks sections from the table of contents)
    or "hybrid" (tree narrows the page range, then vector search inside it), "graph" (walk the
    Neo4j graph, see graph/retrieve.py), "vector+graph" (both, merged), "bm25" (keyword search)
    or "fusion" (vector + bm25 merged by rank, see keyword_search.py), "multimodal" (fusion plus
    the book's pictures, see index_images.py). Defaults to the
    RAG_RETRIEVER setting, then "vector". where: optional Chroma metadata filter.
    max_page: Spoiler Shield, nothing after this page is returned (any mode).
    book_id: only this book's passages. The tree and graph indexes exist for book1 only, so any
    other book uses vector search (bm25, fusion and multimodal work on any book).
    """
    mode = mode or os.getenv("RAG_RETRIEVER", "vector")
    if book_id != DEFAULT_BOOK and mode not in KEYWORD_MODES:
        mode = "vector"
    if mode in KEYWORD_MODES:
        return retrieve_keyword(question, mode, k, max_page, book_id)
    if mode in ("graph", "vector+graph"):
        from graph import retrieve as graph_retrieve  # imported here: graph imports this module too

        if mode == "graph":
            return graph_retrieve.retrieve_graph_or_vector(question, k, max_page)
        return graph_retrieve.retrieve_combined(question, k, max_page)
    if mode != "vector":
        import retrievers  # imported here: retrievers imports this module too

        if mode == "tree":
            return retrievers.retrieve_tree(question, k, max_page)
        return retrievers.retrieve_hybrid(question, k, max_page)
    if where is None:
        where = book_where(book_id, max_page)
    embed= model.encode(question,show_progress_bar=False)
    results = collection.query(
        query_embeddings=[embed], n_results=k, where=where
    )
    final = []
    for text , metadata in zip(results["documents"][0],results["metadatas"][0]) :
        final.append({"text":text,"metadata":metadata})
    return final


_keyword_index: dict = {}  # book_id -> (passage count, ids, docs, metadatas, Bm25)


def keyword_index(book_id: str):
    """The book's passages and their BM25 index, built once per book (rebuilt if the count changes)."""
    import keyword_search

    where = {"book_id": book_id} if book_id else None
    count = len(collection.get(where=where, include=[])["ids"])
    cached = _keyword_index.get(book_id)
    if cached is None or cached[0] != count:
        got = collection.get(where=where, include=["documents", "metadatas"])
        cached = (count, got["ids"], got["documents"], got["metadatas"], keyword_search.Bm25(got["documents"]))
        _keyword_index[book_id] = cached
    return cached


def retrieve_keyword(question: str, mode: str, k: int, max_page: int | None, book_id: str | None) -> list[dict]:
    """mode "bm25": keyword search. mode "fusion": vector + BM25 merged with Reciprocal Rank Fusion.
    mode "multimodal": fusion plus a third list made from the pictures closest to the question."""
    import keyword_search as ks

    _, ids, docs, metas, bm25 = keyword_index(book_id)
    allowed = None if max_page is None else (lambda i: metas[i]["page"] <= max_page)
    pool = k if mode == "bm25" else ks.FUSION_POOL
    keyword_hits = [i for i, _ in bm25.top(ks.tokens(question), pool, allowed)]
    if mode == "bm25":
        return [{"text": docs[i], "metadata": metas[i]} for i in keyword_hits]

    position = {chunk_id: i for i, chunk_id in enumerate(ids)}
    vec = collection.query(query_embeddings=[model.encode(question, show_progress_bar=False)],
                           n_results=ks.FUSION_POOL, where=book_where(book_id, max_page), include=[])
    vector_hits = [position[c] for c in vec["ids"][0] if c in position]
    rankings = [vector_hits, keyword_hits]
    pictures: dict[int, str] = {}  # chunk index -> picture file, for chunks a picture brought in
    found = picture_pages(question, book_id, max_page, PICTURE_POOL) if mode == "multimodal" else []
    if stands_out(found):  # only figure questions get a picture list, see PICTURE_GAP
        picture_hits = []
        for page, path, _ in found:
            chunk = page_chunk(page, metas, vector_hits + keyword_hits)
            if chunk is not None and chunk not in picture_hits:
                picture_hits.append(chunk)
                pictures[chunk] = path
        rankings.append(picture_hits)
    weights = [1.0, 1.0, picture_weight()][:len(rankings)]
    picked = ks.fuse(rankings, k, weights)
    return [{"text": docs[i], "metadata": {**metas[i], "image": pictures[i]} if i in pictures else metas[i]}
            for i in picked]


# --- Pictures (multimodal) -------------------------------------------------------------------------
# The answer model reads text only, so a picture hit stands for a text chunk on the picture's page.
KEYWORD_MODES = ("bm25", "fusion", "multimodal")
PICTURE_POOL = 10  # closest pictures turned into chunks (the test book has 161 pictures)
PICTURE_WEIGHT = 2.0  # how much the picture list counts in the fusion; the text lists count 1
# A question gets the picture list only when its best picture is clearly closer than the second best
# (distance gap >= PICTURE_GAP). On the eval questions, figure questions had gaps of 0.07-0.30 and
# text questions 0.00-0.07, so without this check pictures crowd out text answers.
PICTURE_GAP = 0.1
# The same rule for SigLIP (RAG_PICTURE_MODEL=siglip), whose similarities sit closer together. On the
# eval questions text questions had picture gaps of 0.000-0.021; any threshold from 0.015 to 0.03 kept
# text hit@3 at 88% (0.01: 84%), and 0.02 (the middle) gave figures 100%. Tuned on the eval set.
SIGLIP_PICTURE_GAP = 0.02


def stands_out(found: list[tuple[int, str, float]]) -> bool:
    """True when the closest picture is at least PICTURE_GAP (or RAG_PICTURE_GAP) closer than the next."""
    default = SIGLIP_PICTURE_GAP if os.getenv("RAG_PICTURE_MODEL", "qwen") == "siglip" else PICTURE_GAP
    gap = float(os.getenv("RAG_PICTURE_GAP", default))
    return len(found) >= 2 and found[1][2] - found[0][2] >= gap


def picture_weight() -> float:
    """PICTURE_WEIGHT, or the RAG_PICTURE_WEIGHT setting (for eval sweeps)."""
    return float(os.getenv("RAG_PICTURE_WEIGHT", PICTURE_WEIGHT))
_picture_state: dict = {}


def _pictures():
    """The book_images collection (see index_images.py)."""
    if "collection" not in _picture_state:
        import index_images

        _picture_state["collection"] = index_images.image_collection()
    return _picture_state["collection"]


def _picture_model():
    """Qwen3-VL-Embedding, loaded on first use only (about 4 GB)."""
    if "model" not in _picture_state:
        import index_images

        _picture_state["model"] = index_images.load_model()
    return _picture_state["model"]


def picture_pages(question: str, book_id: str | None, max_page: int | None, n: int) -> list[tuple[int, str, float]]:
    """(page, picture file, distance) for the n pictures closest to the question, best first.
    Empty when the book has no indexed pictures (the model is then never loaded).
    RAG_PICTURE_MODEL=siglip uses the small model the app ships instead of Qwen."""
    if os.getenv("RAG_PICTURE_MODEL", "qwen") == "siglip":
        return siglip_picture_pages(question, book_id, max_page, n)
    pictures = _pictures()
    where = book_where(book_id, max_page)
    if not pictures.get(where=where, limit=1, include=[])["ids"]:
        return []
    qwen = _picture_model()
    # The model card's search instruction for questions, when the model ships one.
    prompt = {"prompt_name": "query"} if "query" in (getattr(qwen, "prompts", None) or {}) else {}
    query = qwen.encode(question, show_progress_bar=False, **prompt)
    found = pictures.query(query_embeddings=[query], n_results=n, where=where, include=["metadatas", "distances"])
    return [(m["page"], m["path"], d) for m, d in zip(found["metadatas"][0], found["distances"][0])]


def page_chunk(page: int, metas: list[dict], ranked: list[int]) -> int | None:
    """The chunk that stands for a picture on `page`: the one ranked highest by the text searches,
    else the page's first chunk; None when the page has no text."""
    on_page = [i for i, m in enumerate(metas) if m["page"] == page]
    if not on_page:
        return None
    for i in ranked:
        if i in on_page:
            return i
    return on_page[0]




def build_prompt(question :str, context :list) -> str : 
    """
    Builds a prompt for the LLM using the question and context.
    """
    context_text = "\n".join([f"Page {item['metadata']['page']}: {item['text']}" for item in context])
    prompt = f"""
    rules : 
        1. Use only  the context to answer the question and do not make anything up.
        2. If the context does not contain the answer, respond with 'I don't know'.
        3. after each fact , provide the page number in parentheses.

    Answer the following question based on the provided context:\n\nContext:\n{context_text}\n\nQuestion: {question}\n\nAnswer:

     
    """
    return prompt



def is_ahead(results : List ,current_page :int ) -> bool :
   ahead = 0
   for i in results :
       if i['metadata']['page'] > current_page :
           ahead += 1
   return ahead > len(results) / 2


def ask_question(question : str, current_page : int | None = None, book_id: str = DEFAULT_BOOK, *, write_answer=None) -> dict :
    """
    Asks a question to the LLM using the provided context.
    current_page: Spoiler Shield. Only text up to this page is used; if the best matches are
    past it, the reader is told they haven't got there yet.
    """
    if current_page is not None:
        # Only the single best match decides: when a topic appears both early and late in the
        # book, a majority vote of the top 3 would refuse questions the reader can already answer.
        # Vector search is used for the check in every mode: it is free, the tree costs LLM tokens.
        if is_ahead(retrieve(question, mode="vector", k=1, book_id=book_id), current_page):
            return {"answer": "You haven't got there yet.", "context_pages": []}
    context = retrieve(question, max_page=current_page, book_id=book_id)
    prompt = build_prompt(question, context)
    answer = write_answer(prompt) if write_answer else invoke_paced(llm, prompt).content
    pages = [item['metadata']['page'] for item in context]
    return {"answer": answer, "context_pages": pages}


WHO_MAX_KEYWORD_CHUNKS = 8  # mentions sent to the LLM, spread evenly over the pages read so far
WHO_VECTOR_CHUNKS = 3       # related passages that may not contain the exact name ("she", "the model")


def find_mentions(name: str, max_page: int, book_id: str = DEFAULT_BOOK) -> list[dict]:
    """Every chunk up to max_page whose text contains `name` exactly (keyword search), by page."""
    found = collection.get(
        where=book_where(book_id, max_page), where_document={"$contains": name}, include=["documents", "metadatas"]
    )
    mentions = [{"text": t, "metadata": m} for t, m in zip(found["documents"], found["metadatas"])]
    return sorted(mentions, key=lambda c: c["metadata"]["page"])


def spread(items: list, n: int) -> list:
    """At most n items picked evenly across the list, so the history covers the whole range."""
    if len(items) <= n:
        return items
    return [items[round(i * (len(items) - 1) / (n - 1))] for i in range(n)]


def build_who_prompt(name: str, context: list) -> str:
    context_text = "\n".join(f"Page {c['metadata']['page']}: {c['text']}" for c in context)
    return f"""
    rules :
        1. Use only the excerpts below. Do not make anything up and do not add what happens later.
        2. Say who or what "{name}" is, then what the excerpts tell about it, in page order.
        3. After each fact, give the page number in parentheses.
        4. Keep it short: a few sentences.

    Excerpts:\n{context_text}\n\nWho or what is {name}?\n\nAnswer:
    """


def who_is(name: str, current_page: int, book_id: str = DEFAULT_BOOK, *, write_answer=None) -> dict:
    """Spoiler-safe history of a name: everything up to current_page, nothing after.

    Keyword search finds every mention; vector search adds passages about it that never use the name.
    """
    mentions = find_mentions(name, current_page, book_id)
    if not mentions:
        # Nothing yet: say whether the name shows up later, without revealing anything about it.
        later = find_mentions(name, 10**6, book_id)
        text = f"You haven't got to {name} yet." if later else f"I can't find {name} in this book."
        return {"answer": text, "context_pages": []}
    context = spread(mentions, WHO_MAX_KEYWORD_CHUNKS)
    for c in retrieve(f"Who or what is {name}?", mode="vector", k=WHO_VECTOR_CHUNKS, max_page=current_page,
                      book_id=book_id):
        if not any(c["text"] == m["text"] for m in context):
            context.append(c)
    context.sort(key=lambda c: c["metadata"]["page"])
    prompt = build_who_prompt(name, context)
    answer = write_answer(prompt) if write_answer else invoke_paced(llm, prompt).content
    return {"answer": answer, "context_pages": [c["metadata"]["page"] for c in context]}


if __name__ == "__main__":
    print(ask_question("What is a tokenizer?"))


# SigLIP keeps a picture's vector and its caption's vector apart (it can't embed both as one input).
# PICTURE_SCORE says how a question is scored against a picture: "image", "caption" (the caption's
# text; pictures without one fall back to the image), "max" or "mean" of the two.
PICTURE_SCORE = "image"  # best on the evals: "mean" ranked figures better (first on 10 of 12, image 6)
# but its gaps don't separate figure questions from text ones (figures 75% at a text-safe threshold).


def combine(image: float, caption: float | None, how: str) -> float:
    """One similarity for a picture from its image and caption similarities (see PICTURE_SCORE)."""
    if caption is None or how == "image":
        return image
    if how == "caption":
        return caption
    if how == "max":
        return max(image, caption)
    return (image + caption) / 2


def siglip_picture_pages(question: str, book_id: str | None, max_page: int | None,
                         n: int) -> list[tuple[int, str, float]]:
    """picture_pages with SigLIP. distance = 1 - combined cosine similarity."""
    import index_images
    import siglip

    where = book_where(book_id, max_page)
    images = index_images.image_collection(index_images.SIGLIP_IMAGES).get(
        where=where, include=["embeddings", "metadatas"])
    if not images["ids"]:
        return []
    caps = index_images.image_collection(index_images.SIGLIP_CAPTIONS).get(
        where=where, include=["embeddings"])
    caption_vec = dict(zip(caps["ids"], caps["embeddings"]))
    q = siglip.embed_texts([question])[0]
    dot = lambda v: float(sum(a * b for a, b in zip(q, v)))
    how = os.getenv("RAG_PICTURE_SCORE", PICTURE_SCORE)
    scored = []
    for pid, vec, meta in zip(images["ids"], images["embeddings"], images["metadatas"]):
        cap = caption_vec.get(pid)
        score = combine(dot(vec), None if cap is None else dot(cap), how)
        scored.append((meta["page"], meta["path"], 1.0 - score))
    scored.sort(key=lambda s: s[2])
    return scored[:n]
