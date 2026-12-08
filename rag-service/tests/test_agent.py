"""Exercise the agent's gates without a network or model download."""
import io
import json
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from agent import ROUTER, UNSURE, run
from agent_decider import Budget, BudgetExceeded, Jev, Unavailable


class Script:
    def __init__(self, retrieve=True, enough=True, grounded=True, spoiler=False):
        self.retrieve = retrieve
        self.enough = enough
        self.grounded = grounded
        self.spoiler = spoiler
        self.checks = 0

    def evaluate(self, state, questions):
        if questions == ROUTER:
            answers = {k: (False, 1) for k in questions}
            answers.update(retrieve=(self.retrieve, 1), vector=(True, 1),
                           kind=("factual", 1), risk=("safe", 1))
            return answers
        if "vector" in questions:
            return {name: (name == "vector", 1) for name in questions}
        if "enough" in questions:
            values = {"enough": self.enough, "ahead": False}
            return {k: (values.get(k, 1), 1) for k in questions}
        if "grounded" in questions:
            self.checks += 1
            return {"grounded": (self.grounded, 1), "spoiler": (self.spoiler, 1)}
        return {k: (1.0, 1) for k in questions}


def exercise(script, answer="Keeper [S1]", new_passages=False):
    calls = []
    def search(tool, query):
        calls.append(query)
        text = f"Passage {len(calls)}" if new_passages else "Mira is the keeper."
        return [{"book": "a", "page": 2, "text": text}]
    tools = SimpleNamespace(book="a", limits={"a": 2}, search=search)
    trace = {"tools": [], "rounds": 0}
    return run("Who keeps the light?", tools, script, lambda *_: answer, trace), calls


def test_chat_skips_retrieval_but_checks_answer():
    script = Script(retrieve=False)
    result, calls = exercise(script, "Hello!")
    assert result["answer"] == "Hello!" and not calls and script.checks == 1


def test_grounded_answer_uses_only_its_citations():
    result, _ = exercise(Script())
    assert result["context_pages"] == [2]
    assert result["citations"] == [{"id": "S1", "book": "a", "page": 2}]


@pytest.mark.parametrize("script,answer", [(Script(grounded=False), "Mira [S1]"),
                                         (Script(spoiler=True), "Mira [S1]"),
                                         (Script(), "Mira [S8]")])
def test_failed_final_check_regenerates_once(script, answer):
    assert exercise(script, answer)[0] == UNSURE
    assert script.checks == 2


def test_abstain_after_three_insufficient_rounds():
    result, calls = exercise(Script(enough=False), new_passages=True)
    assert result == UNSURE and len(calls) == 3


def test_repeated_insufficient_passages_stop_after_retry():
    result, calls = exercise(Script(enough=False))
    assert result == UNSURE and len(calls) == 2


def test_single_batch_checks_sufficiency_and_deduplicates_matching_stores():
    batches = []
    class Both(Script):
        def evaluate(self, state, questions):
            answers = super().evaluate(state, questions)
            if questions == ROUTER:
                answers["graph"] = (True, 1)
            if "enough" in questions:
                batches.append(state.get("passages"))
            return answers
    tools = SimpleNamespace(book="a", limits={"a": 2}, search=lambda tool, _: [
        {"source": tool, "book": "a", "page": 1, "text": "A fact."}])
    result = run("What happened?", tools, Both(), lambda *_: "A fact [S1].", {"tools": []})
    assert not result["uncertain"]
    assert len(batches) == 1 and len(batches[0]) == 1


def test_joint_sufficiency_is_rechecked_after_truncation():
    sizes = []
    class CheckRetained(Script):
        def evaluate(self, state, questions):
            answers = super().evaluate(state, questions)
            if "enough" in questions:
                sizes.append(len(state.get("passages", state["evidence"])))
                answers["enough"] = ("passages" in state, 1)
                answers["ahead"] = ("passages" not in state, 1)
            return answers
    tools = SimpleNamespace(book="a", limits={"a": 8}, search=lambda *_: [
        {"book": "a", "page": p, "text": str(p)} for p in range(1, 7)])
    result = run("What happens later?", tools, CheckRetained(), lambda *_: pytest.fail("unsafe generation"),
                 {"tools": []})
    assert sizes == [6, 5] and result == UNSURE


def test_gateway_normalizes_scores_charges_once_and_caches(monkeypatch):
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "test")
    def send(req, timeout):
        assert json.loads(req.data)["model"] == "typesafe-ai/jev"
        return io.BytesIO(json.dumps({"answers": {"chunk": {"score": 1.8}},
                                     "providerMetadata": {"typesafe": {"confidence": {"chunk": 0.9}}},
                                     "usage": {"inputTokens": 42, "outputTokens": 5}}).encode())
    monkeypatch.setattr("agent_decider.urlopen", send)
    client = Jev(Budget(2000))
    questions = {"chunk": {"type": "score", "criteria": ["low", "mid", "high"]}}
    for _ in range(2):
        assert client.evaluate({}, questions)["chunk"] == (0.9, 0.9)
    assert client.tokens == 47 and client.budget.used == 47


def test_budget_and_missing_key(monkeypatch):
    with pytest.raises(BudgetExceeded):
        Budget(2).reserve("q", 1)
    monkeypatch.delenv("AI_GATEWAY_API_KEY", raising=False)
    with pytest.raises(Unavailable):
        Jev(Budget(1000)).evaluate({}, {})


def test_missing_key_runs_fixed_pipeline(monkeypatch):
    from agent import ask_agent
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("RAG_DECIDER", "jev")
    monkeypatch.delenv("AI_GATEWAY_API_KEY", raising=False)
    result = ask_agent("Who?", 3, "b", fallback=lambda write: {"answer": "fixed", "context_pages": [2]})
    assert result["answer"] == "fixed"
    assert result["trace"]["rounds"] == 0
    assert result["trace"]["fallback"] == "missing gateway key"


def test_benchmark_stops_before_fallback_generation(monkeypatch):
    from agent import ask_agent
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("RAG_DECIDER", "jev")
    monkeypatch.delenv("AI_GATEWAY_API_KEY", raising=False)
    with pytest.raises(Unavailable, match="missing gateway key"):
        ask_agent("Who?", 3, "b", fallback=lambda _: pytest.fail("unexpected generation"),
                  allow_fallback=False)


def test_failed_gateway_call_charges_one_reservation(monkeypatch):
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "test")
    def timeout(*_args, **_kwargs):
        raise TimeoutError()
    monkeypatch.setattr("agent_decider.urlopen", timeout)
    budget = Budget(2000)
    with pytest.raises(Unavailable):
        Jev(budget).evaluate({"question": "new question"}, {"q": {"type": "boolean"}})
    assert 0 < budget.used == 2000 - budget.remaining


def test_gateway_reports_account_verification_without_echoing_response(monkeypatch):
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "test")
    def reject(req, timeout):
        body = io.BytesIO(b'{"error":{"type":"customer_verification_required","detail":"private"}}')
        raise HTTPError(req.full_url, 403, "Forbidden", {}, body)
    monkeypatch.setattr("agent_decider.urlopen", reject)
    with pytest.raises(Unavailable) as error:
        Jev(Budget(2000)).evaluate({}, {"q": {"type": "boolean"}})
    assert str(error.value) == "Jev HTTP 403: gateway account verification required"


def test_reader_scopes_library_and_filters_notes(monkeypatch):
    import ask
    from agent_tools import ReaderTools
    calls = []
    def retrieve(q, mode, k, max_page, book_id):
        calls.append((book_id, max_page))
        return [{"text": "read", "metadata": {"page": 1}},
                {"text": "spoiler", "metadata": {"page": max_page + 1}}]
    monkeypatch.setattr(ask, "retrieve", retrieve)
    monkeypatch.setattr(ask, "book_aliases", lambda: {})
    def query(**kwargs):
        assert kwargs["where"] == ask.book_where("b", 1)
        return {"distances": [[0.1, 0.3]], "documents": [["read", "future"]], "metadatas": [[{"book_id": "b", "page": 1},
                                                                   {"book_id": "b", "page": 4}]]}
    monkeypatch.setattr(ask, "collection", SimpleNamespace(query=query))
    monkeypatch.setattr(ask, "model", SimpleNamespace(encode=lambda *_args, **_kwargs: [0.1]))
    tools = ReaderTools("a", 2, [SimpleNamespace(book_id="b", page=1, title="B")],
                        [SimpleNamespace(page=1, text="good"), SimpleNamespace(page=3, text="spoiler")])
    assert [c["text"] for c in tools.search("library", "q")] == ["read", "read"]
    tools.search("library", "q")
    assert calls == [("a", 2)]
    assert [c["text"] for c in tools.search("notes", "q")] == ["good"]
