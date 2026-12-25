"""pgvector semantic search and Postgres full-text search over document_chunks."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings
from app.retrieval.types import RankedChunkHit, SearchFilters


@dataclass(frozen=True, slots=True)
class _FilterClause:
    sql: str
    params: dict[str, object]


def _vector_literal(values: list[float]) -> str:
    return "[" + ",".join(str(v) for v in values) + "]"


def _build_filters(filters: SearchFilters | None) -> _FilterClause:
    if filters is None:
        return _FilterClause("", {})

    clauses: list[str] = []
    params: dict[str, object] = {}

    if filters.ticker is not None:
        clauses.append("sd.ticker = :ticker")
        params["ticker"] = filters.ticker
    if filters.fiscal_years:
        clauses.append("sd.fiscal_year = ANY(:fiscal_years)")
        params["fiscal_years"] = filters.fiscal_years
    if filters.form is not None:
        clauses.append("sd.form = :form")
        params["form"] = filters.form

    if filters.document_ids is not None:
        # Applied before ranking, so other documents can neither appear nor crowd out
        # the selected ones. An empty list matches nothing.
        clauses.append("dc.document_id = ANY(CAST(:document_ids AS uuid[]))")
        params["document_ids"] = [str(document_id) for document_id in filters.document_ids]

    if not clauses:
        return _FilterClause("", {})

    return _FilterClause(" AND " + " AND ".join(clauses), params)


def _rows_to_hits(rows: list) -> list[RankedChunkHit]:
    return [
        RankedChunkHit(
            chunk_id=UUID(str(row.id)),
            rank=index,
            score=float(row.score) if row.score is not None else None,
        )
        for index, row in enumerate(rows, start=1)
    ]


def semantic_search(
    session: Session,
    query_vec: list[float],
    *,
    limit: int,
    filters: SearchFilters | None = None,
) -> list[RankedChunkHit]:
    filter_clause = _build_filters(filters)
    sql = _semantic_sql_template(filter_clause)
    params: dict[str, object] = {
        "query_vec": _vector_literal(query_vec),
        "limit": limit,
        **filter_clause.params,
    }
    rows = session.execute(text(sql), params).all()
    return _rows_to_hits(rows)


def full_text_search(
    session: Session,
    query_text: str,
    *,
    limit: int,
    filters: SearchFilters | None = None,
) -> list[RankedChunkHit]:
    # Chunks with every word rank first; chunks with some words fill the rest, so one
    # word the filing phrases differently ("revenue" vs "sales") no longer means no hits.
    filter_clause = _build_filters(filters)
    sql = _fts_sql_template(settings.retrieval_fts_config, filter_clause)
    params: dict[str, object] = {
        "query_text": query_text,
        "limit": limit,
        **filter_clause.params,
    }
    rows = session.execute(text(sql), params).all()
    return _rows_to_hits(rows)


def build_semantic_search_sql(filters: SearchFilters | None = None) -> str:
    """Expose SQL shape for unit tests."""
    return _semantic_sql_template(_build_filters(filters))


def build_full_text_search_sql(filters: SearchFilters | None = None) -> str:
    """Expose SQL shape for unit tests."""
    fts_config = settings.retrieval_fts_config
    return _fts_sql_template(fts_config, _build_filters(filters))


def _semantic_sql_template(filter_clause: _FilterClause) -> str:
    # HNSW looks at a fixed number of nearest chunks and filters afterwards, so a company
    # filter can leave too few results. With a filter only a few hundred to a few thousand
    # chunks remain, so compare them all: "+ 0" stops Postgres from using the index.
    distance = "dc.embedding <=> CAST(:query_vec AS vector)"
    if filter_clause.sql:
        distance = f"({distance}) + 0"
    return f"""
        SELECT dc.id,
               1 - (dc.embedding <=> CAST(:query_vec AS vector)) AS score
        FROM document_chunks dc
        JOIN source_documents sd ON sd.id = dc.document_id
        WHERE dc.embedding IS NOT NULL
        {filter_clause.sql}
        ORDER BY {distance}
        LIMIT :limit
    """


def _fts_sql_template(fts_config: str, filter_clause: _FilterClause) -> str:
    return f"""
        SELECT dc.id,
               ts_rank_cd(dc.search_vector, q.any_word, 1) AS score
        FROM document_chunks dc
        JOIN source_documents sd ON sd.id = dc.document_id
        CROSS JOIN (
            SELECT words AS all_words,
                   replace(words::text, '&', '|')::tsquery AS any_word
            FROM plainto_tsquery('{fts_config}', :query_text) AS words
        ) q
        WHERE dc.search_vector @@ q.any_word
        {filter_clause.sql}
        ORDER BY (dc.search_vector @@ q.all_words) DESC, score DESC
        LIMIT :limit
    """
