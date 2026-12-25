"""Hybrid retrieval orchestrator: embed → search → fuse → hydrate."""

from __future__ import annotations

import logging
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, joinedload, load_only

from app.config import settings
from app.database.models import DocumentChunk, SourceDocument
from app.database.session import get_session
from app.retrieval.embeddings import embed_query
from app.retrieval.fusion import reciprocal_rank_fusion
from app.retrieval.keywords import extract_fts_keywords
from app.retrieval.queries import full_text_search, semantic_search
from app.retrieval.types import RankedChunkHit, RetrievedPassage, SearchFilters

log = logging.getLogger(__name__)

# A plain joinedload would also send each chunk's vector and the full text of its filing:
# about 10 MB for one question. Load only what a passage shows.
PASSAGE_COLUMNS = (
    load_only(
        DocumentChunk.document_id,
        DocumentChunk.chunk_index,
        DocumentChunk.text,
        DocumentChunk.page,
        DocumentChunk.section,
        raiseload=True,
    ),
    joinedload(DocumentChunk.document).load_only(
        SourceDocument.ticker,
        SourceDocument.company_name,
        SourceDocument.form,
        SourceDocument.filing_date,
        SourceDocument.fiscal_year,
        SourceDocument.accession_number,
        raiseload=True,
    ),
)


class DocumentRetriever:
    def search(
        self,
        query: str,
        *,
        filters: SearchFilters | None = None,
        top_k: int | None = None,
        candidate_k: int | None = None,
        include_neighbors: bool = True,
        session: Session | None = None,
    ) -> list[RetrievedPassage]:
        resolved_top_k = top_k if top_k is not None else settings.retrieval_top_k
        resolved_candidate_k = (
            candidate_k if candidate_k is not None else settings.retrieval_candidate_k
        )
        if session is not None:
            return self._search_with_session(
                session,
                query,
                filters=filters,
                top_k=resolved_top_k,
                candidate_k=resolved_candidate_k,
                include_neighbors=include_neighbors,
            )

        with get_session() as owned_session:
            return self._search_with_session(
                owned_session,
                query,
                filters=filters,
                top_k=resolved_top_k,
                candidate_k=resolved_candidate_k,
                include_neighbors=include_neighbors,
            )

    def _search_with_session(
        self,
        session: Session,
        query: str,
        *,
        filters: SearchFilters | None,
        top_k: int,
        candidate_k: int,
        include_neighbors: bool,
    ) -> list[RetrievedPassage]:
        # Step 1: Embed query & extract FTS keywords in parallel (no DB needed)
        with ThreadPoolExecutor(max_workers=2) as prep:
            embed_future = prep.submit(embed_query, query)
            kw_future = prep.submit(extract_fts_keywords, query, filters=filters)
            try:
                query_vec = embed_future.result()
            except Exception:
                # Out of embedding quota: keyword search alone still finds passages.
                log.exception("Query embedding failed; using keyword search only")
                query_vec = None
            fts_query = kw_future.result()

        log.debug("FTS query: %r", fts_query)

        # Step 2: Semantic + FTS search sequentially (on the same DB session)
        semantic_hits, fts_hits = _dual_search(
            session,
            query_vec,
            fts_query,
            candidate_k=candidate_k,
            filters=filters,
        )

        # Step 3: Fuse results with RRF
        semantic_ids = [hit.chunk_id for hit in semantic_hits]
        fts_ids = [hit.chunk_id for hit in fts_hits]
        fused = reciprocal_rank_fusion(
            [semantic_ids, fts_ids],
            k=settings.retrieval_rrf_k,
        )[:top_k]

        if not fused:
            return []

        fused_ids = [chunk_id for chunk_id, _ in fused]
        fusion_scores = {chunk_id: score for chunk_id, score in fused}

        # Step 4: Hydrate anchor chunks + all neighbors in a SINGLE bulk query
        passages = _hydrate_passages(
            session,
            fused_ids=fused_ids,
            fusion_scores=fusion_scores,
            include_neighbors=include_neighbors,
            neighbor_radius=settings.retrieval_neighbor_radius,
        )

        return passages


def _hydrate_passages(
    session: Session,
    *,
    fused_ids: list[UUID],
    fusion_scores: dict[UUID, float],
    include_neighbors: bool,
    neighbor_radius: int,
) -> list[RetrievedPassage]:
    """Fetch anchor chunks + all neighbors in ONE bulk query (no per-chunk round trips)."""

    # Fetch all anchor chunks with their documents in one query
    anchor_rows = session.scalars(
        select(DocumentChunk)
        .options(*PASSAGE_COLUMNS)
        .where(DocumentChunk.id.in_(fused_ids))
    ).all()

    anchors_by_id: dict[UUID, DocumentChunk] = {row.id: row for row in anchor_rows}

    if not include_neighbors or neighbor_radius < 1:
        # No neighbor fetching needed — build passages directly
        passages = []
        for chunk_id in fused_ids:
            chunk = anchors_by_id.get(chunk_id)
            if chunk is None or chunk.document is None:
                continue
            passages.append(
                _passage_from_chunk(chunk, chunk.document, fusion_score=fusion_scores[chunk_id])
            )
        return passages

    # Build ONE bulk query to fetch ALL neighbors for ALL anchors simultaneously
    neighbor_clauses = []
    for chunk in anchors_by_id.values():
        if chunk.document is None:
            continue
        neighbor_clauses.append(
            and_(
                DocumentChunk.document_id == chunk.document_id,
                DocumentChunk.chunk_index >= chunk.chunk_index - neighbor_radius,
                DocumentChunk.chunk_index <= chunk.chunk_index + neighbor_radius,
            )
        )

    neighbor_map: dict[UUID, list[DocumentChunk]] = defaultdict(list)
    seen_ids: set[UUID] = set(fused_ids)

    if neighbor_clauses:
        neighbor_rows = session.scalars(
            select(DocumentChunk)
            .options(*PASSAGE_COLUMNS)
            .where(or_(*neighbor_clauses))
            .order_by(DocumentChunk.document_id, DocumentChunk.chunk_index)
        ).all()

        # Group neighbors back to their anchor
        for neighbor in neighbor_rows:
            if neighbor.id in seen_ids:
                continue  # skip anchors themselves and duplicates
            if neighbor.document is None:
                continue
            seen_ids.add(neighbor.id)
            # Associate this neighbor with the closest anchor
            for anchor in anchors_by_id.values():
                if (
                    anchor.document_id == neighbor.document_id
                    and abs(anchor.chunk_index - neighbor.chunk_index) <= neighbor_radius
                ):
                    neighbor_map[anchor.id].append(neighbor)
                    break

    # Assemble final passages in fused ranking order
    passages = []
    for chunk_id in fused_ids:
        chunk = anchors_by_id.get(chunk_id)
        if chunk is None or chunk.document is None:
            continue

        neighbors = [
            _passage_from_chunk(n, n.document, fusion_score=0.0)
            for n in neighbor_map.get(chunk_id, [])
            if n.document is not None
        ]

        passages.append(
            _passage_from_chunk(
                chunk,
                chunk.document,
                fusion_score=fusion_scores[chunk_id],
                neighbors=neighbors,
            )
        )

    return passages


def _dual_search(
    session: Session,
    query_vec: list[float] | None,
    fts_query: str,
    *,
    candidate_k: int,
    filters: SearchFilters | None,
) -> tuple[list[RankedChunkHit], list[RankedChunkHit]]:
    """Run semantic and full-text search sequentially on the same DB session."""
    semantic_hits: list[RankedChunkHit] = []
    if query_vec is not None:
        semantic_hits = semantic_search(
            session,
            query_vec,
            limit=candidate_k,
            filters=filters,
        )
    fts_hits = full_text_search(
        session,
        fts_query,
        limit=candidate_k,
        filters=filters,
    )
    return semantic_hits, fts_hits


def _passage_from_chunk(
    chunk: DocumentChunk,
    document: SourceDocument,
    *,
    fusion_score: float,
    neighbors: list[RetrievedPassage] | None = None,
) -> RetrievedPassage:
    return RetrievedPassage(
        chunk_id=chunk.id,
        document_id=chunk.document_id,
        chunk_index=chunk.chunk_index,
        text=chunk.text,
        page=chunk.page,
        section=chunk.section,
        fusion_score=fusion_score,
        ticker=document.ticker,
        company_name=document.company_name,
        form=document.form,
        filing_date=document.filing_date,
        fiscal_year=document.fiscal_year,
        accession_number=document.accession_number,
        neighbors=neighbors or [],
    )
