from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--hint",
        choices=("oracle", "live", "skip"),
        default="oracle",
        help="Run deterministic harness validation, real LLM cases, or skip hint evaluation.",
    )
    parser.add_argument(
        "--retrieval",
        choices=("skip", "hybrid", "agentic", "both"),
        default="skip",
        help="Run retrieval evaluation; requires configured Qdrant and model providers.",
    )
    parser.add_argument("--max-queries", type=int, default=None)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--hint-delay", type=float, default=0.0)
    parser.add_argument("--hint-fail-under-f1", type=float, default=None)
    return parser.parse_args()


def run(label: str, command: list[str]) -> int:
    print(f"\n=== {label} ===", flush=True)
    result = subprocess.run(command, cwd=BACKEND_ROOT, check=False)
    if result.returncode:
        print(f"{label} failed with exit code {result.returncode}", flush=True)
    return result.returncode


def main() -> int:
    args = parse_args()
    results: list[int] = []

    if args.hint != "skip":
        hint_script = BACKEND_ROOT / "tests" / "hint" / "eval" / "run_eval.py"
        command = [sys.executable, str(hint_script)]
        if args.hint == "oracle":
            command.append("--oracle")
        else:
            command.extend(["--delay", str(args.hint_delay)])
        if args.hint_fail_under_f1 is not None:
            command.extend(["--fail-under-f1", str(args.hint_fail_under_f1)])
        results.append(run(f"Catalog hint ({args.hint})", command))

    if args.retrieval != "skip":
        retrieval_script = Path(__file__).with_name("benchmark.py")
        command = [sys.executable, str(retrieval_script), "--mode", args.retrieval]
        if args.max_queries is not None:
            command.extend(["--max-queries", str(args.max_queries)])
        command.extend(["--seed", str(args.seed)])
        results.append(run(f"Retrieval ({args.retrieval})", command))

    failures = sum(code != 0 for code in results)
    if failures:
        print(f"\nEvaluation summary: {failures}/{len(results)} suite(s) failed.")
        return 1
    print(f"\nEvaluation summary: {len(results)} suite(s) passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
