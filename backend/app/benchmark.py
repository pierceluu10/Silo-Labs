"""Run the real pipeline over the MCU task benchmark and record what happened.

Each task goes through ``run_pipeline`` (never the canned demo) while an
EventBus captures every code attempt and build outcome, so one run yields
compile success after 0..N repair retries, end-to-end time and LLM cost.

    python -m app.benchmark                       # all 50 tasks
    python -m app.benchmark --mcu rp2040 --limit 5
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.config import BACKEND_DIR, get_settings
from app.graph.event_bus import EventBus, set_bus
from app.graph.metrics import get_aggregator
from app.graph.pipeline import run_pipeline
from app.knowledge.address_check import invalid_addresses, referenced_addresses

TASKS_PATH = BACKEND_DIR / "benchmarks" / "mcu_tasks.json"
RESULTS_DIR = BACKEND_DIR / "benchmarks" / "results"
DEFAULT_CONCURRENCY = 4


async def _drain(bus: EventBus) -> list[dict]:
    bus.close()
    return [event async for event in bus.aiter()]


def _address_report(files: list[dict], mcu: str) -> dict:
    source = "\n".join(f["content"] for f in files)
    return {
        "referenced": [hex(a) for a in referenced_addresses(source, mcu)],
        "invalid": [hex(a) for a in invalid_addresses(source, mcu)],
    }


async def run_task(task: dict) -> dict:
    bus = EventBus()
    set_bus(bus)
    session_id = uuid.uuid4().hex
    started = time.monotonic()
    error: str | None = None
    state = None
    try:
        state = await run_pipeline(task["prompt"], session_id, target_mcu=task["mcu"])
    except Exception as exc:  # a crashed run is a failed task, not a crashed benchmark
        error = repr(exc)
    elapsed_s = time.monotonic() - started
    events = await _drain(bus)
    metrics = get_aggregator(session_id)

    attempts = [e["files"] for e in events if e["type"] == "generated_files"]
    outcomes = [e["type"] == "build_success" for e in events if e["type"] in ("build_success", "build_failure")]
    return {
        **task,
        "elapsed_s": round(elapsed_s, 1),
        "error": error,
        "build_outcomes": outcomes,
        "compiled": bool(outcomes) and outcomes[-1],
        "cost_usd": round(metrics.total_cost_usd, 4) if metrics else 0.0,
        "nodes": [
            n.model_dump(include={"node", "feature_id", "duration_ms", "input_tokens", "output_tokens"})
            for n in (metrics.nodes if metrics else [])
        ],
        "first_attempt_addresses": _address_report(attempts[0], task["mcu"]) if attempts else None,
        "attempt_files": attempts,
        "build_stdout_tail": state.build_stdout[-2000:] if state else "",
    }


def success_within(results: list[dict], retries: int) -> float:
    """Share of tasks whose build succeeded on one of the first ``retries + 1`` attempts."""
    return sum(any(r["build_outcomes"][: retries + 1]) for r in results) / len(results)


def summarize(results: list[dict]) -> dict:
    max_attempts = max((len(r["build_outcomes"]) for r in results), default=0)
    times = [r["elapsed_s"] for r in results]
    by_mcu: dict[str, dict] = {}
    for mcu in sorted({r["mcu"] for r in results}):
        subset = [r for r in results if r["mcu"] == mcu]
        by_mcu[mcu] = {
            "tasks": len(subset),
            "compile_success_by_retries": {k: success_within(subset, k) for k in range(max_attempts)},
        }
    return {
        "tasks": len(results),
        "errors": sum(r["error"] is not None for r in results),
        "compile_success_by_retries": {k: success_within(results, k) for k in range(max_attempts)},
        "by_mcu": by_mcu,
        "elapsed_s": {
            "median": statistics.median(times),
            "p90": sorted(times)[int(0.9 * (len(times) - 1))],
            "max": max(times),
        },
        "total_cost_usd": round(sum(r["cost_usd"] for r in results), 2),
        "address_proxy": _address_summary(results),
    }


def _address_summary(results: list[dict]) -> dict:
    """First-attempt firmware only, so the repair loop doesn't mask generation quality."""
    reports = [r["first_attempt_addresses"] for r in results if r["first_attempt_addresses"]]
    return {
        "firmware_checked": len(reports),
        "firmware_with_raw_addresses": sum(bool(a["referenced"]) for a in reports),
        "raw_addresses_referenced": sum(len(a["referenced"]) for a in reports),
        "firmware_with_invalid_address": sum(bool(a["invalid"]) for a in reports),
        "invalid_rate": sum(bool(a["invalid"]) for a in reports) / len(reports) if reports else 0.0,
    }


async def run_benchmark(tasks: list[dict], concurrency: int) -> list[dict]:
    gate = asyncio.Semaphore(concurrency)

    async def guarded(task: dict) -> dict:
        async with gate:
            result = await run_task(task)
            print(
                f"{task['id']}: compiled={result['compiled']} outcomes={result['build_outcomes']} "
                f"{result['elapsed_s']}s ${result['cost_usd']} {result['error'] or ''}",
                flush=True,
            )
            return result

    return await asyncio.gather(*(guarded(t) for t in tasks))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tasks", type=Path, default=TASKS_PATH)
    parser.add_argument("--mcu", help="only run tasks for this MCU")
    parser.add_argument("--task-id", action="append", help="only run these task ids (repeatable)")
    parser.add_argument("--limit", type=int, help="only run the first N tasks")
    parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)
    parser.add_argument("--label", default="run", help="suffix for the results file")
    parser.add_argument("--no-rag", action="store_true", help="disable ChromaDB retrieval in every agent")
    args = parser.parse_args()
    get_settings().rag_enabled = not args.no_rag

    tasks = json.loads(args.tasks.read_text())["tasks"]
    if args.mcu:
        tasks = [t for t in tasks if t["mcu"] == args.mcu]
    if args.task_id:
        tasks = [t for t in tasks if t["id"] in args.task_id]
    tasks = tasks[: args.limit]

    results = asyncio.run(run_benchmark(tasks, args.concurrency))
    summary = summarize(results)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = RESULTS_DIR / f"{stamp}-{args.label}.json"
    out.write_text(json.dumps({"summary": summary, "results": results}, indent=2))
    print(json.dumps(summary, indent=2))
    print(f"results: {out}")


if __name__ == "__main__":
    main()
