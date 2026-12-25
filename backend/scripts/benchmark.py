"""End-to-end latency benchmark for DocIntelAI.

Measures wall-clock time for each pipeline stage across a representative set of
financial queries, then prints a formatted p50 / p95 / mean table.

Usage (from the backend directory, with WARP VPN or mobile data active):
    uv run python scripts/benchmark.py

Output example:
    Stage                  | p50 (s) | p95 (s) | mean (s)
    -----------------------|---------|---------|--------
    keyword_extraction     |   0.41  |   0.88  |   0.47
    embedding              |   0.22  |   0.45  |   0.25
    retrieval_total        |   1.12  |   2.34  |   1.28
    agent_reasoning        |   5.20  |  10.40  |   6.10
    grounding_validation   |   1.10  |   2.20  |   1.30
    FULL TURN (end-to-end) |   8.40  |  15.20  |   9.50

    Ran 10 queries. Answered: 10/10.  Validation passed: 9/10 (90.0%).
"""

from __future__ import annotations

import statistics
import sys
import time
from datetime import datetime

# ---------------------------------------------------------------------------
# Ensure project root is on sys.path when running as a script.
# ---------------------------------------------------------------------------
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.retrieval.keywords import extract_fts_keywords
from app.retrieval.embeddings import embed_query
from app.retrieval.retriever import DocumentRetriever
from app.retrieval.types import SearchFilters
from app.assistant.agent import run_document_agent
from app.assistant.deps import DocumentAgentDeps, TurnRegistry
from app.grounding.validator import (
    GroundingValidator,
    fix_uuid_citations,
    reindex_citations,
    prune_unreferenced_citations,
)

# ---------------------------------------------------------------------------
# Benchmark query set
# ---------------------------------------------------------------------------

BENCHMARK_QUERIES: list[tuple[str, dict | None]] = [
    # Short factual lookup — single year, single ticker
    (
        "What were Google's total revenues in fiscal year 2024?",
        {"ticker": "GOOGL", "form": "10-K", "fiscal_years": [2024]},
    ),
    # Table extraction — segment breakdown
    (
        "What were Google Cloud revenues and operating income in 2024?",
        {"ticker": "GOOGL"},
    ),
    # Legal/qualitative — risk section
    (
        "What antitrust legal proceedings does Alphabet mention in its 2024 10-K?",
        {"ticker": "GOOGL"},
    ),
    # Capital expenditure
    (
        "How did Alphabet describe its capital expenditure and technical infrastructure investments in 2024?",
        {"ticker": "GOOGL"},
    ),
    # Amazon — AWS growth drivers
    (
        "How did Amazon describe AWS growth drivers and revenue in its 2024 10-K?",
        {"ticker": "AMZN"},
    ),
    # Amazon — operating cash flow
    (
        "What was Amazon's operating cash flow and free cash flow in 2024?",
        {"ticker": "AMZN"},
    ),
    # Thematic — broad (no ticker filter)
    (
        "How do major tech companies describe AI as a risk factor in their SEC filings?",
        None,
    ),
    # Missing data edge case — AAPL (may not be fully ingested)
    (
        "What were Apple's R&D expenses in fiscal year 2024?",
        {"ticker": "AAPL"},
    ),
    # Lease disclosures
    (
        "What operating lease commitments does Alphabet disclose in 2024?",
        {"ticker": "GOOGL"},
    ),
    # Stock compensation
    (
        "What was Alphabet's stock-based compensation expense in 2024 and its impact on operating income?",
        {"ticker": "GOOGL"},
    ),
]


# ---------------------------------------------------------------------------
# Timing helpers
# ---------------------------------------------------------------------------

def _now() -> float:
    return time.perf_counter()


def _elapsed(start: float) -> float:
    return round(_now() - start, 3)


# ---------------------------------------------------------------------------
# Per-query benchmark runner
# ---------------------------------------------------------------------------

def _run_one(query: str, raw_filters: dict | None) -> dict:
    """Run one full query turn and return per-stage latencies (seconds)."""
    result: dict = {
        "query": query,
        "answered": False,
        "validation_passed": False,
        "keyword_extraction": None,
        "embedding": None,
        "retrieval_total": None,
        "agent_reasoning": None,
        "grounding_validation": None,
        "full_turn": None,
        "error": None,
    }

    filters = SearchFilters(**raw_filters) if raw_filters else None

    try:
        # ── Stage 1: Keyword extraction ──────────────────────────────────────
        t0 = _now()
        extract_fts_keywords(query, filters=filters)
        result["keyword_extraction"] = _elapsed(t0)

        # ── Stage 2: Query embedding ─────────────────────────────────────────
        t0 = _now()
        embed_query(query)
        result["embedding"] = _elapsed(t0)

        # ── Stage 3: Retrieval (both stages combined) ────────────────────────
        t0 = _now()
        retriever = DocumentRetriever()
        retriever.search(query, filters=filters)
        result["retrieval_total"] = _elapsed(t0)

        # ── Stage 4: Agent reasoning (keyword + embed + retrieve + LLM) ─────
        # We time the full agent run which includes retrieval internally.
        registry = TurnRegistry()

        def _no_status(_stage: str, _msg: str) -> None:
            pass

        deps = DocumentAgentDeps(
            retriever=retriever,
            registry=registry,
            thread_id=None,  # type: ignore[arg-type]
            user_id=None,    # type: ignore[arg-type]
            on_status=_no_status,
        )

        t0 = _now()
        grounded = run_document_agent(query, deps)
        result["agent_reasoning"] = _elapsed(t0)
        result["answered"] = bool(grounded and grounded.answer)

        # ── Stage 5: Post-processing + grounding validation ──────────────────
        if grounded:
            grounded = fix_uuid_citations(grounded)
            grounded = reindex_citations(grounded)
            grounded = prune_unreferenced_citations(grounded)

            import asyncio
            t0 = _now()
            validation = asyncio.run(
                GroundingValidator().validate(grounded, registry)
            )
            result["grounding_validation"] = _elapsed(t0)
            result["validation_passed"] = validation.ok

    except Exception as exc:
        result["error"] = str(exc)

    # Stages 1-3 are timed on their own above and run again inside the agent, so the
    # real turn is agent + validation only.
    if result["agent_reasoning"] is not None and result["grounding_validation"] is not None:
        result["full_turn"] = round(
            result["agent_reasoning"] + result["grounding_validation"], 3
        )
    return result


# ---------------------------------------------------------------------------
# Statistics helpers
# ---------------------------------------------------------------------------

def _p50(values: list[float]) -> float:
    return round(statistics.median(values), 2)


def _p95(values: list[float]) -> float:
    if len(values) < 2:
        return round(values[0], 2) if values else 0.0
    return round(statistics.quantiles(values, n=20)[18], 2)  # 95th percentile


def _mean(values: list[float]) -> float:
    return round(statistics.mean(values), 2)


# ---------------------------------------------------------------------------
# Report printer
# ---------------------------------------------------------------------------

STAGES = [
    ("keyword_extraction", "keyword_extraction"),
    ("embedding", "embedding"),
    ("retrieval_total", "retrieval_total"),
    ("agent_reasoning", "agent_reasoning"),
    ("grounding_validation", "grounding_validation"),
    ("full_turn", "FULL TURN (end-to-end)"),
]


def _print_report(results: list[dict]) -> None:
    print(f"\nDocIntelAI Latency Benchmark — {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    col_w = 26
    print(f"{'Stage':<{col_w}}| {'p50 (s)':>7} | {'p95 (s)':>7} | {'mean (s)':>8}")
    print(f"{'-' * col_w}|{'-' * 9}|{'-' * 9}|{'-' * 9}")

    for key, label in STAGES:
        values = [r[key] for r in results if r.get(key) is not None]
        if not values:
            print(f"{label:<{col_w}}|  {'N/A':>6}  |  {'N/A':>6}  |  {'N/A':>7}")
            continue
        print(
            f"{label:<{col_w}}| {_p50(values):>7.2f} | {_p95(values):>7.2f} | {_mean(values):>8.2f}"
        )

    answered = sum(1 for r in results if r["answered"])
    validated = sum(1 for r in results if r["validation_passed"])
    total = len(results)
    errors = [r for r in results if r["error"]]

    print()
    print(f"Ran {total} queries.  Answered: {answered}/{total}.  "
          f"Validation passed: {validated}/{answered} "
          f"({100 * validated / answered:.1f}%)." if answered else f"Ran {total} queries.  All failed.")

    if errors:
        print(f"\n⚠  {len(errors)} query(ies) raised errors:")
        for r in errors:
            print(f"   [{r['query'][:60]}...] → {r['error']}")

    print()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    print(f"Running {len(BENCHMARK_QUERIES)} benchmark queries…")
    print("(Each query runs sequentially to respect free-tier rate limits.)\n")

    results = []
    for idx, (query, raw_filters) in enumerate(BENCHMARK_QUERIES, 1):
        short = query[:65] + "…" if len(query) > 65 else query
        print(f"[{idx:02d}/{len(BENCHMARK_QUERIES)}] {short}")
        r = _run_one(query, raw_filters)
        status_icon = "✓" if r["answered"] else "✗"
        val_icon = "✓" if r["validation_passed"] else "✗"
        print(
            f"       answered={status_icon}  validation={val_icon}  "
            f"full_turn={r['full_turn']}s"
        )
        if r["error"]:
            print(f"       ERROR: {r['error']}")
        results.append(r)

    _print_report(results)


if __name__ == "__main__":
    main()
