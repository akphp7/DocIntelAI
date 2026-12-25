"""Load only the chunks that are missing from the database. Safe to run again and again.

    uv run python -m ingest.load_missing_chunks            # load up to 900 chunks
    uv run python -m ingest.load_missing_chunks --check    # only show what is missing

Nothing is deleted or changed. Every batch is saved straight away, so if the internet
drops or the daily Gemini limit is reached, the next run continues from there.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))

from google.genai import errors, types  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.config import settings  # noqa: E402
from app.database.models import DocumentChunk, SourceDocument  # noqa: E402
from app.database.session import get_session  # noqa: E402

# Free tier: 30,000 tokens a minute and 1,000 texts a day, where each text counts as one
# request. Stopping at 900 leaves room for questions on the live site.
TOKENS_PER_MINUTE = 27_000
DEFAULT_DAILY_LIMIT = 900
BATCH_SIZE = 20
MAX_TRIES = 6


class DailyLimitReached(Exception):
    pass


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
            print(f"    {type(exc).__name__}; trying again in {wait}s")
            time.sleep(wait)
    raise AssertionError("unreachable")


def chunk_filing(document: SourceDocument) -> list:
    from ingest.chunk_and_embed import _filing_metadata
    from ingest.chunking import chunk_document, html_path_for_accession

    path = html_path_for_accession(document.accession_number)
    return chunk_document(path, _filing_metadata(document))


def load_missing(limit: int = DEFAULT_DAILY_LIMIT, *, check_only: bool = False) -> int:
    """Return how many chunks were loaded. Newest filings go first."""
    loaded = 0
    still_missing = 0
    with get_session() as session:
        documents = session.scalars(
            select(SourceDocument).order_by(
                SourceDocument.fiscal_year.desc(), SourceDocument.ticker
            )
        ).all()
        print(f"{len(documents)} filings in the database. Reading each one...\n")

        for document in documents:
            name = f"{document.ticker} {document.fiscal_year}"
            records = chunk_filing(document)
            existing = dict(
                session.execute(
                    select(DocumentChunk.chunk_index, func.md5(DocumentChunk.text)).where(
                        DocumentChunk.document_id == document.id
                    )
                ).all()
            )
            changed = [
                r.chunk_index
                for r in records
                if r.chunk_index in existing
                and existing[r.chunk_index] != hashlib.md5(r.text.encode()).hexdigest()
            ]
            session.rollback()  # do not hold a connection open while waiting
            missing = [r for r in records if r.chunk_index not in existing]
            if missing and changed:
                # Mixing two different ways of splitting one filing would corrupt it.
                print(f"{name}: SKIPPED, saved chunk {changed[0]} differs from the file")
                still_missing += len(missing)
                continue
            if not missing:
                print(f"{name}: complete ({len(records)})")
                continue
            print(f"{name}: {len(existing)} of {len(records)} loaded, {len(missing)} missing")
            if check_only or loaded >= limit:
                still_missing += len(missing)
                continue

            todo = missing[: limit - loaded]
            still_missing += len(missing) - len(todo)
            done = 0
            for start in range(0, len(todo), BATCH_SIZE):
                batch = todo[start : start + BATCH_SIZE]
                try:
                    vectors = embed_batch([r.text for r in batch])
                except DailyLimitReached:
                    print("\nGemini's daily limit is used up. Everything so far is saved.")
                    print("Run the same command again tomorrow after 1:30 pm India time.")
                    return loaded
                session.add_all(
                    DocumentChunk(
                        document_id=document.id,
                        chunk_index=r.chunk_index,
                        page=r.page,
                        section=r.section,
                        text=r.text,
                        embedding=vector,
                        token_count=r.token_count,
                        chunk_metadata=r.chunk_metadata,
                    )
                    for r, vector in zip(batch, vectors, strict=True)
                )
                session.commit()
                done += len(batch)
                loaded += len(batch)
                print(f"    saved {done}/{len(todo)}  (this run: {loaded})", flush=True)
                time.sleep(sum(r.token_count for r in batch) / TOKENS_PER_MINUTE * 60)

    print(f"\nLoaded {loaded} chunk(s). Still missing: {still_missing}.")
    if still_missing and not check_only:
        print("Run the same command again tomorrow after 1:30 pm India time.")
    return loaded


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="show gaps, load nothing")
    parser.add_argument("--limit", type=int, default=DEFAULT_DAILY_LIMIT)
    args = parser.parse_args()
    load_missing(args.limit, check_only=args.check)


if __name__ == "__main__":
    main()
