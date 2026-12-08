import os

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from desktop_model import DesktopProviderError
from pydantic import BaseModel, Field

import indexer
from ask import DEFAULT_BOOK, ask_question, resolve_book, who_is
from graph.retrieve import related_terms

app = FastAPI()


@app.exception_handler(DesktopProviderError)
async def desktop_error(_request: Request, exc: DesktopProviderError):
    return JSONResponse(status_code=502, content={"provider_error": str(exc)})


class LibraryBook(BaseModel):
    book_id: str = Field(min_length=1, max_length=200)
    title: str = Field(max_length=500)
    page: int = Field(ge=1)


class ReaderNote(BaseModel):
    text: str = Field(max_length=4000)
    page: int = Field(ge=1)


class AskRequest(BaseModel):
    library: list[LibraryBook] = Field(default_factory=list)
    notes: list[ReaderNote] = Field(default_factory=list, max_length=500)
    question: str = Field(min_length=1, max_length=500)
    current_page: int | None = Field(default=None, ge=1)
    book_id: str | None = Field(default=None, max_length=200)  # the app's id for the open book


class WhoRequest(BaseModel):
    title: str | None = Field(default=None, max_length=500)
    name: str = Field(min_length=1, max_length=100)
    current_page: int = Field(ge=1)
    book_id: str | None = Field(default=None, max_length=200)


NOT_INDEXED = {"answer": "This book isn't set up for Ask yet.", "context_pages": [], "not_indexed": True}


class IndexRequest(BaseModel):
    book_id: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_-]+$")
    path: str = Field(min_length=5, max_length=1000, pattern=r"(?i)\.pdf$")
    retry: bool = False  # try again a book that failed before


@app.post("/index")
def handle_index(req: IndexRequest):
    """Queues the book for background indexing (skips books already indexed)."""
    return indexer.enqueue(req.book_id, req.path, req.retry)


@app.get("/index/status")
def handle_index_status(book_id: str = Query(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_-]+$")):
    return indexer.status(book_id)


@app.get("/health")
def handle_health_check():
    agent = os.getenv("RAG_MODE") == "agent"
    return {"status": "healthy", "agent": agent, "decider": os.getenv("RAG_DECIDER", "jev") if agent else None}


@app.post("/ask")
def handle_ask(req: AskRequest):
    book = resolve_book(req.book_id)
    if book is None:
        return NOT_INDEXED
    if os.getenv("RAG_MODE") == "agent":
        from agent import ask_agent
        return ask_agent(req.question, req.current_page, book, req.library, req.notes)
    if os.getenv("RAG_MODE", "self") == "self":
        from selfrag.graph import ask_self  # imported here: loads LangGraph only when used

        return ask_self(req.question, req.current_page, book)
    return ask_question(req.question, req.current_page, book)


@app.post("/who")
def handle_who(req: WhoRequest):
    name = req.name.strip()
    book = resolve_book(req.book_id)
    if book is None:
        return {**NOT_INDEXED, "related": []}
    # Graph RAG (G6): also list what this term connects to. Empty when Neo4j is not running.
    # The graph was built from book1 only.
    related = related_terms(name, req.current_page) if book == DEFAULT_BOOK else []
    if os.getenv("RAG_MODE") == "agent":
        from agent import ask_agent
        active = LibraryBook(book_id=req.book_id or book, title=req.title or "Current book", page=req.current_page)
        result = ask_agent(f"Who is {name} and how are they connected to the story so far?",
                           req.current_page, book, library=[active],
                           fallback=lambda write: who_is(name, req.current_page, book, write_answer=write))
    else:
        result = who_is(name, req.current_page, book)
    return {**result, "related": related}


@app.get("/graph/node")
def handle_graph_node(name: str = Query(min_length=1, max_length=100),
                      current_page: int | None = Query(default=None, ge=1)):
    return {"name": name, "related": related_terms(name, current_page, limit=20)}
