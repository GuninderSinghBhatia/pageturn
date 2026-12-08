import json
from types import SimpleNamespace

import pytest

from agent import ROUTER, run
from agent_cache import RecentResults
from agent_decider import DesktopDecider, Unavailable
from evals.compare_reader_runs import compare


def test_decomposed_question_uses_two_stores_and_cites_both_books():
    calls = []
    def search(tool, query):
        calls.append((tool, query))
        book = "Harbor" if tool == "graph" else "Orchard"
        return [{"book": book, "page": 1, "text": book + " keeper"}]
    def decide(state, specs):
        if specs == ROUTER:
            return {k: ({"kind": "character", "risk": "safe"}.get(k, k in ("multihop", "retrieve", "graph")), 1)
                    for k in specs}
        if "library" in specs:
            return {k: (k == "library", 1) for k in specs}
        if "enough" in specs:
            facts = state["evidence"] + state.get("passages", [])
            return {k: ({"enough": len(facts) == 2, "ahead": False}.get(k, 1), 1) for k in specs}
        if "grounded" in specs:
            return {"grounded": (True, 1), "spoiler": (False, 1)}
        return {k: (1, 1) for k in specs}
    tools = SimpleNamespace(book="Harbor", limits={"Harbor": 2, "Orchard": 1}, search=search)
    outputs = iter(['["Who keeps the orchard?"]', "Two keepers [S1] [S2]"])
    trace = {"rounds": 0, "tools": []}
    result = run("Compare the two keepers", tools, SimpleNamespace(evaluate=decide),
                 lambda *_: next(outputs), trace)
    assert calls == [("graph", "Compare the two keepers"), ("library", "Who keeps the orchard?")]
    assert trace["rounds"] == trace["planned_hops"] == 2
    assert [(c["book"], c["page"]) for c in result["citations"]] == [("Harbor", 1), ("Orchard", 1)]


def test_partial_chapter_and_figure_caption_stay_within_reader_limit(monkeypatch, tmp_path):
    import ask
    import tree
    from agent_tools import ReaderTools
    outline = tmp_path / "tree.json"
    outline.write_text(json.dumps([{"level": 1, "start": 1, "end": 5, "title": "Harbor",
                                    "summary": "A fact revealed on page five"}]))
    monkeypatch.setattr(tree, "TREE_FILE", outline)
    monkeypatch.setattr(ask, "book_aliases", lambda: {})
    class Collection:
        def get(self, where, include, **kwargs):
            if "metadatas" in include:
                assert {"page": {"$lte": 2}} in where["$and"]
                return {"documents": ["Mira lights the lamp"], "metadatas": [{"page": 2}]}
            assert {"page": 2} in where["$and"]
            return {"documents": []}
    monkeypatch.setattr(ask, "collection", Collection())
    monkeypatch.setattr(ask, "picture_pages", lambda *_: [(2, "fig", .1), (4, "later", .2)])
    monkeypatch.setattr(ask, "_pictures", lambda: SimpleNamespace(
        get=lambda **_: {"metadatas": [{"caption": "The lighthouse lamp"}]}))
    monkeypatch.setenv("RAG_PICTURE_MODEL", "qwen")
    tools = ReaderTools(ask.DEFAULT_BOOK, 2)
    summary = tools.search("summary", "recap Harbor")
    assert [(c["chapter"], c["page"], c["text"]) for c in summary] == [("Harbor", 2, "Mira lights the lamp")]
    assert [c["text"] for c in tools.search("image", "lamp")] == ["The lighthouse lamp"]


def test_who_endpoint_preserves_reader_book_id_and_citations(monkeypatch):
    import main
    import ask
    import agent
    from fastapi.testclient import TestClient
    monkeypatch.setenv("RAG_MODE", "agent")
    monkeypatch.setenv("RAG_DECIDER", "jev")
    monkeypatch.setattr(main, "resolve_book", lambda _: "book1")
    monkeypatch.setattr(main, "related_terms", lambda *_: [])
    monkeypatch.setattr(ask, "book_aliases", lambda: {"reader-id": "book1"})
    monkeypatch.setattr(ask, "retrieve", lambda *_, **kw: [
        {"text": "Mira tends the lamp.", "metadata": {"page": kw["max_page"], "chapter": "Harbor"}}])
    monkeypatch.setattr("desktop_model.DesktopModel.invoke", lambda *_args, **kw: SimpleNamespace(
        content="Mira tends the lamp [S1].", usage_metadata={"total_tokens": 80}))
    def evaluate(_self, _state, questions):
        if questions == ROUTER:
            return {k: ({"kind": "character", "risk": "safe"}.get(k, k in ("vector", "retrieve")), 1)
                    for k in questions}
        return {k: (k != "spoiler", 1) for k in questions}
    monkeypatch.setattr(agent.Jev, "evaluate", evaluate)
    result = TestClient(main.app).post("/who", json={"book_id": "reader-id", "title": "Reed Harbor",
                                                     "current_page": 2, "name": "Mira"})
    assert result.status_code == 200
    body = result.json()
    assert body["context_pages"] == [2] and body["trace"]["decider"] == "jev"
    assert body["citations"][0]["app_book"] == "reader-id"
    assert body["citations"][0]["chapter"] == "Harbor"


def test_desktop_output_limit_retry_is_charged_to_question(monkeypatch):
    import agent
    import desktop_model
    monkeypatch.setenv("RAG_DECIDER", "desktop")
    attempts = []
    def invoke(model, prompt):
        attempts.append(model.max_tokens)
        if len(attempts) == 1:
            raise desktop_model.DesktopProviderError("response exceeded the 120 output token maximum")
        return SimpleNamespace(content="done", usage_metadata={"total_tokens": 5})
    monkeypatch.setattr(desktop_model.DesktopModel, "invoke", invoke)
    monkeypatch.setattr(agent, "run", lambda q, r, d, gen, t, threshold: {"answer": gen("lookup", 120)})
    result = agent.ask_agent("question", 1, "b")
    assert attempts == [120, 1024]
    assert result["answer"] == "done"
    assert result["trace"]["tokens"] > 125


def test_cache_is_bounded_and_expires(monkeypatch):
    now = [10]
    monkeypatch.setattr("agent_cache.time.monotonic", lambda: now[0])
    cache = RecentResults(1, 5)
    cache.put("a", 1)
    cache.put("b", 2)
    assert cache.get("a") is None and cache.get("b") == 2
    now[0] += 6
    assert cache.get("b") is None


def test_desktop_decider_validates_types():
    client = DesktopDecider(lambda *_: json.dumps({"ok": {"value": "false", "confidence": .9}}))
    with pytest.raises(Unavailable):
        client.evaluate({}, {"ok": {"type": "boolean"}})


def test_release_check_requires_quality_safety_and_latency():
    def report(mode, score, leak, seconds):
        return {"mode": mode, "questions": 1, "cases": [
            {"question": "q", "correct": score, "faithful": score, "recall": score,
             "spoiler_leak": leak, "seconds": seconds, "routing": 1, "jev_cost_usd": .01}]}
    baseline = report("plain", 0, False, 2)
    budgets = {"max_p95_seconds": 6, "min_routing": .7, "max_jev_cost": .02}
    assert compare(baseline, report("agent", 1, False, 3), **budgets)["passed"]
    failed = compare(baseline, report("agent", 1, True, 7), **budgets)
    assert not failed["passed"] and not failed["checks"]["latency"] and not failed["checks"]["zero_leaks"]


def test_notes_cache_tracks_edits_and_page_changes(monkeypatch):
    import ask
    from agent_tools import ReaderTools
    monkeypatch.setattr(ask, "book_aliases", lambda: {})
    def reader(page, body):
        return ReaderTools("b", page, notes=[SimpleNamespace(page=2, text=body)])
    first = reader(2, "tide")
    assert first.search("notes", "tide")[0]["text"] == "tide"
    repeat = reader(2, "tide")
    repeat.search("notes", "tide")
    assert repeat.cache_hits == 1
    assert reader(1, "tide").search("notes", "tide") == []
    assert reader(2, "storm").search("notes", "storm")[0]["text"] == "storm"
