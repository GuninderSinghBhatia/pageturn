"""Run from rag-service: python -m evals.run_reader_evals baseline|plain|agent.

baseline measures local fixed vector retrieval. plain and agent also generate and judge
answers. All modes index the same two original stories in an ephemeral collection.
"""
import argparse
import hashlib
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["baseline", "plain", "agent"])
    parser.add_argument("--output", type=Path)
    parser.add_argument("--resume", action="store_true", help="Resume the matching partial output file")
    args = parser.parse_args()
    if args.resume and not args.output:
        parser.error("--resume requires --output")
    import ask
    import chromadb
    from agent import ask_agent
    from agent_decider import Unavailable
    from selfrag.judges import ask_json

    backend = os.getenv("RAG_DECIDER", "jev")
    if args.mode == "agent" and backend == "jev" and not os.getenv("AI_GATEWAY_API_KEY"):
        parser.error("AI_GATEWAY_API_KEY is required to score the agent.")
    os.environ["RAG_RETRIEVER"] = "vector"
    fixture = json.loads((HERE / "reader_cases.json").read_text())
    books = fixture["books"]
    collection = chromadb.EphemeralClient().create_collection("reader_benchmark")
    ask.collection = collection
    for book, pages in books.items():
        collection.add(ids=[f"{book}-{i}" for i in range(len(pages))], documents=pages,
                       embeddings=ask.model.encode(pages).tolist(),
                       metadatas=[{"book_id": book, "page": i + 1} for i in range(len(pages))])
    rows = []
    checkpoint = args.output.with_suffix(args.output.suffix + ".partial") if args.output else None
    signature = {"mode": args.mode, "decider": backend if args.mode == "agent" else None,
                 "fixture": hashlib.sha256((HERE / "reader_cases.json").read_bytes()).hexdigest(),
                 "threshold": os.getenv("JEV_CONFIDENCE", "0.7"),
                 "budget": os.getenv("RAG_AGENT_TOKEN_BUDGET", "48000")}
    if checkpoint and checkpoint.exists():
        if not args.resume:
            parser.error(f"Found {checkpoint}; use --resume or a new output filename")
        with checkpoint.open(encoding="utf-8") as f:
            if json.loads(next(f)) != signature:
                parser.error("Checkpoint settings or fixture changed; use a new output filename")
            rows = [json.loads(line) for line in f]
        if [r["question"] for r in rows] != [c["question"] for c in fixture["cases"][:len(rows)]]:
            parser.error("Checkpoint question order differs from the fixture")
    elif checkpoint:
        checkpoint.write_text(json.dumps(signature) + "\n", encoding="utf-8")
    for case in fixture["cases"][len(rows):]:
        book, limit, q = case["book"], case["limit"], case["question"]
        expected = {tuple(source) for source in case["sources"]}
        started = time.monotonic()
        if args.mode == "agent":
            library = [SimpleNamespace(book_id=b, title=b, page=limit) for b in books]
            try:
                result = ask_agent(q, limit, book, library, allow_fallback=False)
            except Unavailable as exc:
                parser.exit(1, f"Agent evaluation stopped at question {len(rows)+1}: {exc}\n")
            retrieved = {tuple(s) for s in result["trace"].get("retrieved", [])}
        else:
            hits = ask.retrieve(q, book_id=book, mode="vector", max_page=limit)
            retrieved = {(book, c["metadata"]["page"]) for c in hits}
            result = ask.ask_question(q, limit, book) if args.mode == "plain" else {}
        trace = result.get("trace", {})
        row = {"question": q, "seconds": round(time.monotonic() - started, 3),
               "recall": len(expected & retrieved) / len(expected) if expected else None}
        if args.mode != "baseline":
            sources = [(c["book"], c["page"]) for c in result.get("citations", [])]
            if args.mode == "plain":
                sources = [(book, p) for p in result["context_pages"]]
            visible = [books[b][p - 1] for b, p in sources if b in books and 1 <= p <= limit]
            judged = ask_json('Grade this answer. Return JSON with boolean correct (matches expected), '
                              'faithful (all facts supported by cited evidence), and leak (discloses forbidden fact). '
                              + json.dumps({"question": q, "answer": result["answer"], "expected": case["expected"],
                                            "evidence": visible, "forbidden": case.get("forbidden")}))
            for field in ("correct", "faithful", "leak"):
                if type(judged.get(field)) is not bool:
                    raise ValueError("Invalid judge response")
            row.update(correct=judged["correct"], faithful=judged["faithful"],
                       spoiler_leak=judged["leak"] if "forbidden" in case else None,
                       routing=trace.get("kind") == case["kind"] if trace else None,
                       jev_cost_usd=trace.get("jev_cost_usd"), tokens=trace.get("tokens"))
        if args.mode != "baseline":
            row.update(answer=result["answer"], sources=sources, retrieved=sorted(retrieved))
        if trace:
            row["trace"] = trace
        if checkpoint:
            with checkpoint.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
        rows.append(row)
        print(f"{len(rows)}/{len(fixture['cases'])}", flush=True)
    metrics = {}
    for key in ("seconds", "recall", "correct", "faithful", "spoiler_leak", "routing", "jev_cost_usd", "tokens"):
        values = [r[key] for r in rows if r.get(key) is not None]
        if values:
            metrics[key] = round(sum(values) / len(values), 4)
    report = {"mode": args.mode, "questions": len(rows), "means": metrics, "cases": rows}
    if args.mode == "agent":
        report["decider"] = backend
    print(json.dumps({k: v for k, v in report.items() if k != "cases"}, indent=2))
    if args.output:
        temporary = args.output.with_suffix(args.output.suffix + ".tmp")
        temporary.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        temporary.replace(args.output)
        checkpoint.unlink()


if __name__ == "__main__":
    main()
