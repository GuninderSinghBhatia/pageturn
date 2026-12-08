# rag-service

The Python service where PageTurn's multimodal RAG pipeline is built and measured: hybrid text
search (BM25 + vector, Reciprocal Rank Fusion), a Qwen3-VL picture index, and Self-RAG checks. The app calls it over HTTP on
`localhost:8000`. Milestones and learning plan: see MENTOR.md. Graph RAG plan: GRAPH_RAG.md.

## Agentic Ask

Set `PAGETURN_ASK_ENGINE=service` in the environment that launches the desktop app.
Set `RAG_MODE=agent` in the service's ignored `.env`. The default decision provider
is Jev and reads `AI_GATEWAY_API_KEY`. To run the full agent using your connected
Claude plan for both decisions and generation, set `RAG_DECIDER=desktop` and
select Claude in PageTurn Settings. Restart the app after changing providers.
Generation and evaluation use the saved desktop connection. PageTurn passes its executable
to the service. For standalone evaluation, build the desktop binary or set
`PAGETURN_APP_EXE` to that binary. The gateway key
stays in the Python service. `JEV_MODEL` defaults to `typesafe-ai/jev`,
`JEV_CONFIDENCE` to 0.7, and `RAG_AGENT_TOKEN_BUDGET` to 48000 per question.

To try the connected Claude agent from the repository root in PowerShell:

```powershell
$env:PAGETURN_ASK_ENGINE = 'service'
$env:RAG_MODE = 'agent'
$env:RAG_DECIDER = 'desktop'
npm run dev
```

Ask and Who use the agent in this mode. The Ask panel also offers Previously on
and Compare books. The desktop supplies reading positions and titles for all
active library books and up to 500 visible notes from the active book.
Other books use their saved reading positions. Retrieved passages and selected
notes are sent to the configured decision and answer providers. A gateway outage
uses the fixed pipeline. Budget exhaustion or failed answer checks produce an
uncertain answer. The service logs a JSON trace per request including typed
decisions, tools, source pages, latency, token usage or reservations, cache hits
and Jev gateway cost. The in-memory Jev cache lasts five minutes. Passage cache
entries last up to 30 seconds and include reading limits, note contents and library
identity. Text and image index updates in the service invalidate passage entries.

From `rag-service`, run `python -m evals.run_reader_evals baseline` for local
retrieval, or replace `baseline` with `plain` or `agent` for generated answers and
quality judging. Use `--output report.json` to checkpoint each grade and save
the final measurements. If interrupted, repeat with the same output and
`--resume` using the same desktop model and settings.
The benchmark creates an ephemeral collection from the two original five-page
stories in `evals/reader_cases.json`. The historical fixed-pipeline results using Groq are in
`evals/reader_plain.json`. The comparable Claude fixed-retrieval baseline is
`evals/reader_claude_plain.json`. Each agent report identifies its decision provider.
Compare a complete agent run against the baseline using your desktop latency,
routing accuracy and gateway cost limits. This example uses a 15-second p95 target.

```powershell
python -m evals.compare_reader_runs evals/reader_claude_plain.json evals/reader_claude_optimized.json --max-p95-seconds 15 --min-routing 0.7 --max-jev-cost 0.01
```

The command exits successfully only when correctness, faithfulness and recall all
improve, every spoiler trap passes, and the supplied limits are met.

The original desktop-decider run is in `evals/reader_claude_agent.json`.
Across the 50 reader questions, Claude agent correctness rose from 78% to 88%,
faithfulness from 88% to 94%, and page recall from 89.92% to 95.35%.
Both runs passed all seven spoiler traps. The agent classified 64% of questions
as labeled. Its p95 answer time was 19.47 seconds versus 5.25 seconds for the
fixed pipeline. These results miss the example routing and latency targets.
Timings cover completed attempts. The run resumed after one provider error and
one invalid decision. Jev requires a separate evaluation. A gateway 403 with
`customer_verification_required` requires verification of the Vercel account.

The tuned Claude runs use the same 50 questions and two synthetic books.

| Desktop decision provider run | Correct | Faithful | Page recall | Routing | Spoiler leaks | p95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Library-aware routing and batched grading (`evals/reader_claude_tuned.json`) | 94% | 96% | 96.51% | 74% | 0/7 | 16.42 s |
| With early stopping on repeated passages (`evals/reader_claude_optimized.json`) | 90% | 94% | 96.51% | 76% | 0/7 | 12.80 s |

The final run passes the comparison command above. The 15-second latency limit
and 70% routing floor apply to this fixture. Both runs used it for tuning.

## Setup (once)

```
cd rag-service
uv venv --python 3.12 .venv
uv pip install --python .venv -r requirements.txt
```

## Every session

Activate the environment (PowerShell):

```
.venv\Scripts\Activate.ps1
```

(Git Bash: `source .venv/Scripts/activate`.) Then run the server with uvicorn, pointing it at
your FastAPI app object, with auto-reload while you develop. Tests: `pytest`.

## Build the indexes (once per book)

```
python index_book.py     # chunks -> embeddings -> data/chroma (vector search)
python index_images.py   # pictures + captions -> Qwen3-VL-Embedding-2B -> data/chroma book_images
python index_images.py --model siglip   # pictures -> SigLIP (the app's picture model), ~40 s
python tree.py           # table-of-contents tree + LLM summaries -> data/tree.json (~25 min)
```

`index_images.py` needs PyTorch and ideally a CUDA graphics card (161 pictures: about 2 minutes
on an RTX 4060, model load included).

`tree.py` is resumable: if it stops, run it again and it skips finished nodes. Generation is paced by `tree.invoke_paced`.

## Choosing a retriever

`RAG_RETRIEVER` (environment variable or `.env`) picks how passages are found; default `vector`.

- `vector`: similarity search over the chunks.
- `bm25`: keyword search (hand-written BM25, `keyword_search.py`).
- `fusion`: vector + BM25 merged with Reciprocal Rank Fusion (hybrid search).
- `multimodal`: `fusion` plus the Qwen3-VL picture list. Pictures join only when the closest one is
  at least `RAG_PICTURE_GAP` (0.1) closer than the next, and then count `RAG_PICTURE_WEIGHT` (2) times.
  Text questions 88%, figure questions 100% hit@3 (fusion: 88% / 67%).
  `RAG_PICTURE_MODEL=siglip` uses SigLIP instead (what the app ships; `RAG_PICTURE_SCORE` picks
  image / caption / max / mean, default image; gap 0.02): also 88% / 100%.
  `python siglip_reference.py` rewrites the vectors the app's Rust parity test checks against.
- `tree`: an LLM picks chapters, then sections, from the summaries; returns the start of each section.
- `hybrid`: the tree narrows the pages, then vector search runs inside them.
- `graph`: walks the Neo4j knowledge graph from the terms in the question (see `graph/README.md`);
  falls back to `vector` when Neo4j is down or the graph knows none of the terms.
- `vector+graph`: both lists merged, vector first, repeats removed.

## Evals

```
python -m evals.run_evals <vector|bm25|fusion|multimodal|tree|hybrid|graph|vector+graph> [label]
python -m graph.evals.run_graph_evals [label]     # relation questions, see graph/README.md
pytest
```

Each run appends hit rate, off-topic refusals, pages covered, retrieval time and LLM tokens to
`evals/results.csv`. "Hit" means the expected page is inside a returned passage's page range, so
tree (whole sections) gets an easier test than vector and hybrid (single pages): compare it with
the "avg pages covered" column.

## Not committed

`.venv/` (the environment), `data/` (the Chroma index and the tree on disk), `docs/` (the book
PDFs) and `.env` (API keys).
