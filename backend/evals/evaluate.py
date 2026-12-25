"""Measure how well DocIntelAI finds evidence, answers, and refuses.

    uv run python -m evals.evaluate

Part 1 compares keyword, vector and combined search on the same questions.
Part 2 sends every question through the same pipeline as the live site. Nothing is saved
to the chat tables. Results are written after each question, so a stopped run continues
where it left off. Delete results.json to start again.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import statistics
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

# Test what visitors get: ignore local tuning in .env and use the live site's defaults.
for _name in (
    "GEMINI_MODEL", "GEMINI_FALLBACK_MODEL", "GEMINI_GROUNDING_MODEL",
    "GEMINI_AGENT_REQUEST_LIMIT", "RETRIEVAL_CANDIDATE_K", "RETRIEVAL_TOP_K",
    "RETRIEVAL_RRF_K", "RETRIEVAL_NEIGHBOR_RADIUS",
):  # fmt: skip
    _default = re.search(
        rf"^\s+{_name.lower()}: \w+ = (.+)$",
        (HERE.parent / "app" / "config.py").read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    if _default:
        os.environ[_name] = _default.group(1).strip().strip('"')

from sqlalchemy import select  # noqa: E402

from app.assistant.query_plan import plan_searches  # noqa: E402
from app.assistant.router import coverage_lines, route_message  # noqa: E402
from app.auth.dependencies import CurrentUser  # noqa: E402
from app.chat.orchestrator import run_turn  # noqa: E402
from app.chat.streaming import SERVICE_BUSY_MESSAGE  # noqa: E402
from app.config import settings  # noqa: E402
from app.database.library import load_library  # noqa: E402
from app.database.models import DocumentChunk, SourceDocument  # noqa: E402
from app.database.session import get_session  # noqa: E402
from app.retrieval import retriever as retriever_module  # noqa: E402
from app.retrieval.embeddings import embed_query  # noqa: E402
from app.retrieval.fusion import reciprocal_rank_fusion  # noqa: E402
from app.retrieval.keywords import extract_fts_keywords  # noqa: E402
from app.retrieval.queries import full_text_search, semantic_search  # noqa: E402
from app.schemas.chat import TextPart, UIMessage  # noqa: E402

RESULTS = HERE / "results.json"
REPORT = HERE / "report.md"
TOP = 5  # used for the search comparison
DEPTH = 10
PAUSE_SECONDS = 6  # keeps the run under the free per-minute limits

_NUMBER = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(trillion|billion|million|thousand|[TBM]\b)?", re.I)
_SCALE = {"trillion": 1e12, "t": 1e12, "billion": 1e9, "b": 1e9, "million": 1e6, "m": 1e6,
          "thousand": 1e3}  # fmt: skip


def has_value(answer: str, expected: float, *, in_millions: bool) -> bool:
    """True if the answer states the value, allowing only the rounding it displays."""
    target = expected * 1e6 if in_millions else expected
    for raw, unit in _NUMBER.findall(re.sub(r"\[\d+\]", "", answer)):
        digits = raw.replace(",", "")
        decimals = len(digits.split(".")[1]) if "." in digits else 0
        # A bare table number such as 39,834 is in millions, like the filing itself.
        scales = [_SCALE[unit.lower()]] if unit else ([1.0, 1e6] if in_millions else [1.0])
        for scale in scales:
            # Half a unit of the last digit shown, and never looser than 1%.
            slack = min(0.5 * 10**-decimals * scale, 0.01 * target)
            if abs(float(digits) * scale - target) <= slack * 1.0001:
                return True
    return False


def is_correct(item: dict, answer: str) -> bool:
    if "millions" in item:
        return has_value(answer, item["millions"], in_millions=True)
    if "count" in item:
        return has_value(answer, item["count"], in_millions=False)
    return any(word.casefold() in answer.casefold() for word in item["any_of"])


# --- Part 1: search ---------------------------------------------------------------------


def first_hit(ids: list, item: dict, session) -> int | None:
    """Position (from 1) of the first result that contains the evidence."""
    ids = ids[:DEPTH]
    rows = session.execute(
        select(DocumentChunk.id, DocumentChunk.text)
        .join(SourceDocument)
        .where(DocumentChunk.id.in_(ids), SourceDocument.ticker == item["ticker"])
    ).all()
    good = {row.id for row in rows if item["evidence"] in row.text}
    return next((i for i, chunk_id in enumerate(ids, start=1) if chunk_id in good), None)


def test_search(item: dict, embed) -> dict:
    [plan] = plan_searches(item["question"])
    words = extract_fts_keywords(plan.text, filters=plan.filters)
    vector = embed(plan.text)
    with get_session() as session:
        by_word = full_text_search(session, words, limit=30, filters=plan.filters)
        by_meaning = semantic_search(session, vector, limit=30, filters=plan.filters)
        word_ids = [h.chunk_id for h in by_word]
        meaning_ids = [h.chunk_id for h in by_meaning]
        combined = [i for i, _ in reciprocal_rank_fusion([meaning_ids, word_ids], k=60)]
        return {
            "keyword": first_hit(word_ids, item, session),
            "vector": first_hit(meaning_ids, item, session),
            "combined": first_hit(combined, item, session),
        }


# --- Part 2: answers --------------------------------------------------------------------


async def ask(question: str, library: list) -> dict:
    started = time.perf_counter()
    route = route_message(question, library)
    if route.kind == "reply":
        return {"answer": route.reply, "citations": 0, "error": "", "seconds": 0.0}
    text, citations, error = "", 0, ""
    with patch("app.chat.streaming.append_grounded_turn", AsyncMock()):
        async for event in run_turn(
            client=MagicMock(),
            thread_id=uuid.uuid4(),
            user=CurrentUser(id=uuid.uuid4(), email="eval@example.com"),
            user_message=UIMessage(role="user", parts=[TextPart(text=question)]),
            thread_title="eval",
            retriever=retriever_module.DocumentRetriever(),
            coverage=coverage_lines(library),
        ):
            data = json.loads(event.removeprefix("data: "))
            if data["type"] == "text-delta":
                text += data["delta"]
            elif data["type"] == "data-citation":
                citations += 1
            elif data["type"] == "error":
                error = data["errorText"]
    return {
        "answer": text.strip(),
        "citations": citations,
        "error": error,
        "seconds": round(time.perf_counter() - started, 1),
    }


def grade(item: dict, reply: dict) -> str:
    if reply["error"] == SERVICE_BUSY_MESSAGE:
        return "service busy"
    if item["style"] == "unanswerable":
        # Declining, or being stopped by the citation check, are both safe outcomes.
        return "refused" if reply["error"] or not reply["citations"] else "answered anyway"
    if reply["error"]:
        return "blocked"
    if not reply["citations"]:
        return "not found"
    return "correct" if is_correct(item, reply["answer"]) else "wrong"


# --- Report -----------------------------------------------------------------------------


def share(part: int, whole: int) -> str:
    return f"{part}/{whole} ({100 * part / whole:.0f}%)" if whole else "-"


def build_report(items: list[dict], results: dict) -> str:
    done = [(i, results[str(i["id"])]) for i in items if str(i["id"]) in results]
    searched = [(i, r["search"]) for i, r in done if r.get("search")]
    asked = [(i, r) for i, r in done if r.get("grade") and r["grade"] != "service busy"]
    answerable = [(i, r) for i, r in asked if i["style"] != "unanswerable"]
    impossible = [(i, r) for i, r in asked if i["style"] == "unanswerable"]
    lines = [
        "# DocIntelAI accuracy report",
        "",
        f"{datetime.now():%d %b %Y}. {len(asked)} of {len(items)} questions completed. "
        f"Answer model: {settings.gemini_model}. Checking model: "
        f"{settings.gemini_grounding_model}.",
        "",
        f"## Search: right passage in the top {TOP}",
        "",
        "| Method | All | Direct wording | Reworded | Average of 1/position |",
        "|---|---|---|---|---|",
    ]
    for mode in ("keyword", "vector", "combined"):
        cells = []
        for style in (None, "direct", "reworded"):
            group = [s[mode] for i, s in searched if style in (None, i["style"])]
            cells.append(share(sum(bool(p) and p <= TOP for p in group), len(group)))
        ranks = [1 / s[mode] if s[mode] and s[mode] <= TOP else 0 for _, s in searched]
        lines.append(
            f"| {mode} | {' | '.join(cells)} | "
            f"{statistics.mean(ranks) if ranks else 0:.2f} |"
        )
    given = settings.retrieval_top_k
    found = sum(bool(s["combined"]) and s["combined"] <= given for _, s in searched)
    lines += ["", f"The AI is given the top {given}: right passage in {share(found, len(searched))}."]
    grades = [r["grade"] for _, r in answerable]
    shown = grades.count("correct") + grades.count("wrong")
    lines += [
        "",
        "## Answers",
        "",
        "| Measure | Result |",
        "|---|---|",
        f"| Correct answers | {share(grades.count('correct'), len(grades))} |",
        f"| Correct, of the answers shown to the user | {share(grades.count('correct'), shown)} |",
        *(
            f"| Correct, {name} questions | "
            + share(
                sum(r["grade"] == "correct" for i, r in answerable if i["set"] == name),
                sum(i["set"] == name for i, _ in answerable),
            )
            + " |"
            for name in ("first", "new")
        ),
        f"| Wrong answers shown | {share(grades.count('wrong'), len(grades))} |",
        f"| Said it could not find it | {share(grades.count('not found'), len(grades))} |",
        f"| Stopped by the citation check | {share(grades.count('blocked'), len(grades))} |",
        "| Rightly refused unanswerable questions | "
        + share(sum(r["grade"] == "refused" for _, r in impossible), len(impossible))
        + " |",
    ]
    times = sorted(r["seconds"] for _, r in answerable)
    if times:
        lines.append(
            f"| Time per answer | median {statistics.median(times):.1f} s, "
            f"slowest {times[-1]:.1f} s |"
        )
    problems = [
        (i, r) for i, r in asked if r["grade"] not in ("correct", "refused")
    ]
    if problems:
        lines += ["", "## Questions to look at", ""]
        for item, r in problems:
            said = (r["answer"] or r["error"]).replace("\n", " ")[:220]
            lines.append(
                f"- **{r['grade']}**: {item['question']} "
                f"Expected {item.get('evidence', 'a refusal')}. Got: {said}"
            )
    return "\n".join(lines) + "\n"


async def main() -> None:
    items = json.loads((HERE / "questions.json").read_text(encoding="utf-8"))
    results = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}
    vectors: dict[str, list[float]] = {}

    def embed(text: str) -> list[float]:
        if text not in vectors:
            vectors[text] = embed_query(text)
        return vectors[text]

    def save() -> None:
        RESULTS.write_text(json.dumps(results, indent=1), encoding="utf-8")
        REPORT.write_text(build_report(items, results), encoding="utf-8")

    print("Connecting to the database...", flush=True)
    library = load_library()
    print(f"{len(library)} filings found. Testing {len(items)} questions.\n", flush=True)
    busy_in_a_row = 0
    with patch.object(retriever_module, "embed_query", embed):
        for item in items:
            entry = results.setdefault(str(item["id"]), {})
            if entry.get("grade", "service busy") != "service busy":
                continue
            try:
                if item["style"] != "unanswerable" and "search" not in entry:
                    entry["search"] = test_search(item, embed)
                reply = await ask(item["question"], library)
            except Exception as exc:
                results.pop(str(item["id"]), None)
                save()
                print(f"\nSTOPPED: {type(exc).__name__}: {str(exc)[:300]}")
                print("Everything so far is saved. Run the same command again to continue.")
                sys.exit(1)
            entry.update(reply, grade=grade(item, reply))
            save()
            print(
                f"[{item['id']:>2}/{len(items)}] {entry['grade']:<15} "
                f"{reply['seconds']:>5.1f}s  {item['question']}",
                flush=True,
            )
            busy_in_a_row = busy_in_a_row + 1 if entry["grade"] == "service busy" else 0
            if busy_in_a_row == 3:
                print("\nGemini is refusing requests, probably a daily limit.")
                print("Everything so far is saved. Run the same command again tomorrow.")
                break
            if reply["seconds"]:
                await asyncio.sleep(PAUSE_SECONDS)
    print("\n" + build_report(items, results))


if __name__ == "__main__":
    asyncio.run(main())
