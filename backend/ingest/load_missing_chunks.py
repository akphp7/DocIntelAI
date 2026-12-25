"""Fill gaps in the filing database. Safe to stop and run again at any time.

    uv run python -m ingest.load_missing_chunks            # do everything possible now
    uv run python -m ingest.load_missing_chunks --check    # only show the state

Step 1 saves the text of every missing chunk. It needs no AI calls, so it takes minutes,
and keyword search works on the new text straight away.
Step 2 adds vectors for meaning-based search, within Gemini's free limits. Each batch is
saved immediately; when the daily limit is reached, the next run continues from there.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))

from google.genai import errors, types  # noqa: E402
from sqlalchemy import func, select, update  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402
from sqlalchemy.orm import defer  # noqa: E402

from app.config import settings  # noqa: E402
from app.database.models import DocumentChunk, SourceDocument  # noqa: E402
from app.database.session import get_session  # noqa: E402

# Free tier: 30,000 tokens a minute and 1,000 texts a day, where each text counts as one
# request. Stopping at 900 leaves room for questions on the live site.
TOKENS_PER_MINUTE = 27_000
DEFAULT_DAILY_LIMIT = 900
EMBED_BATCH = 20
TEXT_BATCH = 50
MAX_TRIES = 6
LOG_FILE = Path(__file__).resolve().with_name("load_log.txt")


class DailyLimitReached(Exception):
    pass


def say(message: str = "") -> None:
    """Print, and keep a copy in load_log.txt so problems can be looked up later."""
    print(message, flush=True)
    with LOG_FILE.open("a", encoding="utf-8") as log:
        log.write(message + "\n")


def with_db_retry(work):
    """Run one short database task; reconnect and repeat if the connection drops."""
    for attempt in range(MAX_TRIES):
        try:
            with get_session() as session:
                result = work(session)
                session.commit()
                return result
        except OperationalError as exc:
            if attempt == MAX_TRIES - 1:
                raise
            say(f"    database connection problem ({type(exc.orig).__name__}), retrying")
            time.sleep(5 * (attempt + 1))
    raise AssertionError("unreachable")


def embed_batch(texts: list[str]) -> list[list[float]]:
    from ingest.embeddings import _client

    dims = settings.gemini_embedding_dimensions
    for attempt in range(MAX_TRIES):
        try:
            response = _client().models.embed_content(
                model=settings.gemini_embedding_model,
                contents=[types.Content(parts=[types.Part(text=t)]) for t in texts],
                config=types.EmbedContentConfig(output_dimensionality=dims),
            )
            vectors = [list(item.values) for item in response.embeddings]
            if len(vectors) != len(texts) or any(len(v) != dims for v in vectors):
                raise ValueError("Gemini returned an incomplete batch")
            return vectors
        except Exception as exc:
            if isinstance(exc, errors.ClientError):
                if "PerDay" in str(exc):
                    raise DailyLimitReached from exc
                if exc.code != 429:
                    raise
            if attempt == MAX_TRIES - 1:
                raise
            wait = 20 * (attempt + 1)
            say(f"    {type(exc).__name__}: {str(exc)[:160]}; trying again in {wait}s")
            time.sleep(wait)
    raise AssertionError("unreachable")


def chunk_filing(document: SourceDocument) -> list:
    from ingest.chunk_and_embed import _filing_metadata
    from ingest.chunking import chunk_document, html_path_for_accession

    path = html_path_for_accession(document.accession_number)
    return chunk_document(path, _filing_metadata(document))


def all_documents() -> list[SourceDocument]:
    return with_db_retry(
        lambda s: s.scalars(
            select(SourceDocument)
            # The full filing text is several MB in total and is not needed here.
            .options(defer(SourceDocument.markdown_content))
            .order_by(
                SourceDocument.fiscal_year.desc(), SourceDocument.ticker
            )
        ).all()
    )


def chunk_counts() -> dict:
    rows = with_db_retry(
        lambda s: s.execute(
            select(
                DocumentChunk.document_id,
                func.count(),
                func.count(DocumentChunk.embedding),
            ).group_by(DocumentChunk.document_id)
        ).all()
    )
    return {document_id: (texts, vectors) for document_id, texts, vectors in rows}


def save_missing_text(document: SourceDocument, records: list) -> int:
    """Insert chunks that are not there yet. Returns how many were added."""

    existing = dict(
        with_db_retry(
            lambda s: s.execute(
                select(DocumentChunk.chunk_index, func.md5(DocumentChunk.text)).where(
                    DocumentChunk.document_id == document.id
                )
            ).all()
        )
    )
    missing = [r for r in records if r.chunk_index not in existing]
    if not missing:
        return 0

    # An incomplete filing may hold a chunk from an older way of splitting. Correct it in
    # place (keeping its id, so saved citations still work) and give it a new vector later.
    for r in records:
        old = existing.get(r.chunk_index)
        if old is not None and old != hashlib.md5(r.text.encode()).hexdigest():
            with_db_retry(
                lambda s, r=r: s.execute(
                    update(DocumentChunk)
                    .where(
                        DocumentChunk.document_id == document.id,
                        DocumentChunk.chunk_index == r.chunk_index,
                    )
                    .values(
                        text=r.text,
                        section=r.section,
                        page=r.page,
                        token_count=r.token_count,
                        embedding=None,
                    )
                )
            )

    for start in range(0, len(missing), TEXT_BATCH):
        batch = missing[start : start + TEXT_BATCH]
        with_db_retry(
            lambda s, batch=batch: s.add_all(
                DocumentChunk(
                    document_id=document.id,
                    chunk_index=r.chunk_index,
                    page=r.page,
                    section=r.section,
                    text=r.text,
                    embedding=None,
                    token_count=r.token_count,
                    chunk_metadata={},
                )
                for r in batch
            )
        )
    return len(missing)


def add_vectors(limit: int) -> int:
    """Embed chunks without a vector, newest filings first. Returns how many were done."""
    done = 0
    while done < limit:
        rows = with_db_retry(
            lambda s: s.execute(
                select(
                    DocumentChunk.id,
                    DocumentChunk.text,
                    DocumentChunk.token_count,
                    SourceDocument.ticker,
                    SourceDocument.fiscal_year,
                )
                .join(SourceDocument)
                .where(DocumentChunk.embedding.is_(None))
                .order_by(
                    SourceDocument.fiscal_year.desc(),
                    SourceDocument.ticker,
                    DocumentChunk.chunk_index,
                )
                .limit(min(EMBED_BATCH, limit - done))
            ).all()
        )
        if not rows:
            break
        started = time.monotonic()
        vectors = embed_batch([row.text for row in rows])
        with_db_retry(
            lambda s, rows=rows, vectors=vectors: s.execute(
                update(DocumentChunk),
                [{"id": r.id, "embedding": v} for r, v in zip(rows, vectors, strict=True)],
            )
        )
        done += len(rows)
        say(f"    {rows[-1].ticker} {rows[-1].fiscal_year}: {done} vectors added in this run")
        pause = sum(r.token_count or 512 for r in rows) / TOKENS_PER_MINUTE * 60
        time.sleep(max(0.0, pause - (time.monotonic() - started)))
    return done


def show_state(documents: list[SourceDocument]) -> int:
    counts = chunk_counts()
    say("\nFiling        text chunks   with vectors")
    for d in documents:
        texts, vectors = counts.get(d.id, (0, 0))
        say(f"{d.ticker:<6}{d.fiscal_year}    {texts:>8}   {vectors:>10}")
    waiting = sum(texts - vectors for texts, vectors in counts.values())
    say(f"Total         {sum(t for t, _ in counts.values()):>8}   "
        f"{sum(v for _, v in counts.values()):>10}")
    return waiting


def load_missing(limit: int = DEFAULT_DAILY_LIMIT, *, check_only: bool = False) -> None:
    say("Connecting to the database...")
    documents = all_documents()
    if check_only:
        show_state(documents)
        return

    say(f"Step 1 of 2: saving the text of {len(documents)} filings (no AI needed)")
    for document in documents:
        added = save_missing_text(document, chunk_filing(document))
        note = f"added {added} chunks" if added else "already complete"
        say(f"    {document.ticker} {document.fiscal_year}: {note}")
    say("Step 1 finished: every filing can now be searched by keyword.\n")

    say(f"Step 2 of 2: adding vectors (up to {limit} in this run)")
    try:
        add_vectors(limit)
    except DailyLimitReached:
        say("Gemini's daily limit is used up. Everything so far is saved.")
    waiting = show_state(documents)
    if waiting:
        say(f"\n{waiting} chunks still need a vector. Run this again tomorrow after 1:30 pm")
        say("India time. The filings already work with keyword search in the meantime.")
    else:
        say("\nAll done: every chunk has text and a vector.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="show the state, load nothing")
    parser.add_argument("--limit", type=int, default=DEFAULT_DAILY_LIMIT)
    args = parser.parse_args()
    say(f"\n===== {datetime.now():%Y-%m-%d %H:%M} =====")
    try:
        load_missing(args.limit, check_only=args.check)
    except KeyboardInterrupt:
        say("Stopped. Everything finished so far is saved; run it again to continue.")
    except Exception as exc:
        with LOG_FILE.open("a", encoding="utf-8") as log:
            log.write(traceback.format_exc())
        say(f"\nSTOPPED BY AN ERROR: {type(exc).__name__}: {str(exc)[:300]}")
        say("Everything finished so far is saved. Details are in load_log.txt.")
        sys.exit(1)


if __name__ == "__main__":
    main()
