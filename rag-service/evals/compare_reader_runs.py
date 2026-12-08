"""Compare matched reader benchmarks against the release criteria."""
import argparse
import json
import math
from pathlib import Path


def compare(baseline, agent, *, max_p95_seconds, min_routing, max_jev_cost):
    if baseline["mode"] != "plain" or agent["mode"] != "agent":
        raise ValueError("Expected a plain baseline and an agent run")
    left, right = baseline["cases"], agent["cases"]
    if (not left or [r["question"] for r in left] != [r["question"] for r in right]
            or len(left) != baseline["questions"] or len(right) != agent["questions"]):
        raise ValueError("Reports must cover the same questions in the same order")

    def metrics(rows):
        def mean(key):
            values = [row[key] for row in rows if row.get(key) is not None]
            return sum(values) / len(values) if values else None

        traps = [row["spoiler_leak"] for row in rows if row["spoiler_leak"] is not None]
        if not traps:
            raise ValueError("Spoiler traps are required")
        return {key: mean(key) for key in ("correct", "faithful", "recall", "routing", "jev_cost_usd")} | {
            "spoiler_leaks": sum(traps), "spoiler_traps": len(traps),
            "p95_seconds": sorted(row["seconds"] for row in rows)[math.ceil(.95 * len(rows)) - 1]}

    if any(r.get("routing") is None or r.get("jev_cost_usd") is None for r in right):
        raise ValueError("Agent rows must include routing and gateway cost")
    if any((a["spoiler_leak"] is None) != (b["spoiler_leak"] is None)
           or (a["recall"] is None) != (b["recall"] is None) for a, b in zip(left, right)):
        raise ValueError("Reports must use matching spoiler traps and expected source labels")
    before, after = metrics(left), metrics(right)
    checks = {key: after[key] > before[key] for key in ("correct", "faithful", "recall")}
    checks.update(zero_leaks=after["spoiler_leaks"] == 0,
                  latency=after["p95_seconds"] <= max_p95_seconds,
                  routing=after["routing"] is not None and after["routing"] >= min_routing,
                  gateway_cost=after["jev_cost_usd"] is not None and after["jev_cost_usd"] <= max_jev_cost)
    return {"passed": all(checks.values()), "decider": agent.get("decider", "jev"),
            "checks": checks, "baseline": before, "agent": after}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("agent", type=Path)
    parser.add_argument("--max-p95-seconds", required=True, type=float)
    parser.add_argument("--min-routing", required=True, type=float)
    parser.add_argument("--max-jev-cost", required=True, type=float, help="Mean Jev USD per reader question")
    args = parser.parse_args()
    if not 0 <= args.min_routing <= 1 or args.max_p95_seconds <= 0 or args.max_jev_cost < 0:
        parser.error("Specify a positive latency, routing from 0 to 1 and a nonnegative cost")
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    agent = json.loads(args.agent.read_text(encoding="utf-8"))
    fixture = json.loads(Path(__file__).with_name("reader_cases.json").read_text(encoding="utf-8"))
    if [r["question"] for r in agent["cases"]] != [c["question"] for c in fixture["cases"]]:
        parser.error("The release comparison requires every question in the reader fixture")
    report = compare(baseline, agent,
                     max_p95_seconds=args.max_p95_seconds, min_routing=args.min_routing,
                     max_jev_cost=args.max_jev_cost)
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
