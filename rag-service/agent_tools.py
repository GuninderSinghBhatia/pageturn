"""Reader-scoped retrieval across the available stores."""
import os
from functools import cached_property
from pathlib import Path

import ask
from agent_cache import fingerprint, passages
from keyword_search import Bm25, tokens
import tree


class ReaderTools:
    def __init__(self, book, page, library=(), notes=()):
        self.book = book
        aliases = ask.book_aliases()
        self.limits = {}
        self.titles = {}
        self.app_ids = {}
        for item in library:
            key = aliases.get(item.book_id, item.book_id)
            self.limits[key] = item.page
            self.app_ids[key] = item.book_id
            self.titles[key] = item.title or key
        self.limits[book] = page
        self.notes = [n for n in notes if page is None or n.page <= page]
        self.cache_hits = 0
        self.scope = fingerprint([book, self.limits, self.titles, self.app_ids,
                                  [(n.page, n.text) for n in self.notes]])

    @cached_property
    def note_index(self):
        return Bm25([n.text for n in self.notes])

    def search(self, tool, query):
        key = (passages.generation, str(getattr(ask.collection, "id", id(ask.collection))),
               self.scope, tool, query, os.getenv("RAG_PICTURE_MODEL", "qwen"))
        result = passages.get(key)
        if result is not None:
            self.cache_hits += 1
            return result
        result = self._search(tool, query)
        passages.put(key, result)
        return result

    def _search(self, tool, query):
        book = self.book
        limit = self.limits[book]
        if tool == "library":
            current = self.vector(query, book, 3)
            others = [b for b in self.limits if b != book]
            named = [b for b in others if self.titles[b].casefold() in query.casefold()]
            filters = [ask.book_where(b, self.limits[b]) for b in named or others]
            if not filters:
                return current
            embedding = ask.model.encode(query, show_progress_bar=False)
            ranked = []
            # Keep Chroma's underlying SQL expression bounded even for large libraries.
            for offset in range(0, len(filters), 40):
                group = filters[offset:offset + 40]
                where = group[0] if len(group) == 1 else {"$or": group}
                hits = ask.collection.query(query_embeddings=[embedding], n_results=10, where=where,
                                            include=["documents", "metadatas", "distances"])
                for distance, text, meta in zip(hits["distances"][0], hits["documents"][0], hits["metadatas"][0]):
                    other = meta["book_id"]
                    if other in self.limits and other != book and 1 <= meta["page"] <= self.limits[other]:
                        ranked.append((distance, self.chunk(other, meta["page"], text, tool, meta.get("chapter"))))
            return current + [chunk for _, chunk in sorted(ranked, key=lambda item: item[0])[:10]]
        if tool == "notes":
            matches = self.note_index.top(tokens(query), 5)
            notes = [self.notes[i] for i, _ in matches] or self.notes[:5]
            return [self.chunk(book, n.page, n.text, "note") for n in notes]
        if tool == "image":
            chunks = []
            for page, path, _ in ask.picture_pages(query, book, limit, 5):
                if limit is not None and page > limit:
                    continue
                found = ask.collection.get(where={"$and": [{"book_id": book}, {"page": page}]},
                                           limit=1, include=["documents"])
                import index_images
                pictures = (index_images.image_collection(index_images.SIGLIP_IMAGES)
                            if os.getenv("RAG_PICTURE_MODEL") == "siglip" else ask._pictures())
                record = pictures.get(where={"$and": [{"book_id": book}, {"page": page}, {"path": path}]},
                                      limit=1, include=["metadatas"])
                caption = next((m.get("caption", "") for m in record["metadatas"]), "")
                text = "\n".join(filter(None, [caption, *found["documents"]]))
                if text:
                    chunks.append(self.chunk(book, page, text, tool))
            return chunks
        if tool == "summary":
            if book == ask.DEFAULT_BOOK and Path(tree.TREE_FILE).exists():
                nodes = [n for n in tree.load_tree() if n["level"] == 1
                         and (limit is None or n["start"] <= limit)]
                matches = Bm25([n["title"] for n in nodes]).top(tokens(query), 3)
                chosen = [nodes[i] for i, _ in matches] or nodes[-3:]
                excerpts = []
                for node in chosen:
                    end = min(limit, node["end"]) if limit is not None else node["end"]
                    if node.get("summary") and node["end"] <= end:
                        excerpts.append(self.chunk(book, end, node["summary"], tool, node["title"]))
                        continue
                    where = {"$and": [{"book_id": book}, {"page": {"$gte": node["start"]}},
                                      {"page": {"$lte": end}}]}
                    visible = ask.collection.get(where=where, include=["metadatas", "documents"])
                    rows = sorted(zip(visible["metadatas"], visible["documents"]), key=lambda row: row[0]["page"])
                    excerpts.extend(self.chunk(book, meta["page"], text, tool, node["title"])
                                    for meta, text in ask.spread(rows, 4))
                if excerpts:
                    return excerpts
            # A recap of a partially read chapter uses only visible passages.
            found = ask.collection.get(where=ask.book_where(book, limit), include=["documents", "metadatas"])
            rows = sorted(zip(found["metadatas"], found["documents"]), key=lambda row: row[0]["page"])
            named = [row for row in rows if row[0].get("chapter") and
                     row[0]["chapter"].casefold() in query.casefold()]
            rows = named or rows
            return [self.chunk(book, m["page"], text, tool, m.get("chapter"))
                    for m, text in ask.spread(rows, 6)]
        return self.vector(query, book, 5, mode="graph" if tool == "graph" else "vector")

    def vector(self, query, book, k, mode="vector"):
        limit = self.limits[book]
        rows = ask.retrieve(query, book_id=book, max_page=limit, mode=mode, k=k)
        return [self.chunk(book, m["page"], row["text"], mode, m.get("chapter"))
                for row in rows for m in [row["metadata"]] if m.get("book_id", book) == book
                and (limit is None or m["page"] <= limit)]

    @cached_property
    def indexed_chapters(self):
        if not Path(tree.TREE_FILE).exists():
            return []
        return [node for node in tree.load_tree() if node["level"] == 1]

    def chunk(self, book, page, text, source, chapter=None):
        if chapter is None and book == ask.DEFAULT_BOOK:
            chapter = next((node["title"] for node in self.indexed_chapters
                            if node["start"] <= page <= node["end"]), None)
        return {"book": book, "app_book": self.app_ids.get(book, book),
                "title": self.titles.get(book, book), "page": page, "chapter": chapter,
                "source": source, "text": text[:1600]}
