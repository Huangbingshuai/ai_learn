"""Owner-scoped hybrid vector and lexical search for a selected document."""

from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.db import KnowledgeChunk, KnowledgeDocument


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: str
    document_id: str
    document_name: str
    content: str
    location: str
    chunk_index: int
    score: float


def lexical_terms(query: str) -> list[str]:
    terms = [
        part.lower() for part in re.findall(r"[\w-]+", query, flags=re.UNICODE) if len(part) > 1
    ]
    compact = re.sub(r"\s+", "", query)
    han = re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff]+", compact)
    for span in han:
        terms.extend(span[index : index + 2] for index in range(len(span) - 1))
        if len(span) == 1:
            terms.append(span)
    return list(dict.fromkeys(terms))[:24]


def retrieve_document_chunks(
    session: Session,
    *,
    user_id: str,
    document_id: str | UUID,
    query: str,
    query_embedding: list[float],
    limit: int = 8,
    candidate_limit: int = 32,
) -> list[RetrievedChunk]:
    """Search only the selected ready document belonging to the authenticated user."""
    doc_id = str(document_id)
    ready_document = session.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == doc_id,
            KnowledgeDocument.user_id == user_id,
            KnowledgeDocument.status == "READY",
        )
    )
    if ready_document is None:
        return []

    owner_filter = (KnowledgeChunk.user_id == user_id) & (KnowledgeChunk.document_id == doc_id)
    distance = KnowledgeChunk.embedding.cosine_distance(query_embedding)
    dense_rows = session.execute(
        select(KnowledgeChunk, distance.label("distance"))
        .where(owner_filter)
        .order_by(distance)
        .limit(candidate_limit)
    ).all()

    terms = lexical_terms(query)
    lexical_rows = []
    if terms:
        lex_filter = or_(*(KnowledgeChunk.content.ilike(f"%{term}%") for term in terms))
        lexical_rows = session.scalars(
            select(KnowledgeChunk).where(owner_filter, lex_filter).limit(candidate_limit)
        ).all()

    candidates: dict[str, tuple[KnowledgeChunk, float]] = {}
    for chunk, raw_distance in dense_rows:
        candidates[chunk.id] = (chunk, max(0.0, min(1.0, 1.0 - float(raw_distance) / 2.0)))
    for chunk in lexical_rows:
        candidates.setdefault(chunk.id, (chunk, 0.0))
    if not candidates:
        return []

    scored = []
    for chunk, vector_score in candidates.values():
        normalized = chunk.content.lower()
        matches = sum(term in normalized for term in terms)
        lexical_score = matches / max(1, len(terms))
        score = 0.72 * vector_score + 0.28 * lexical_score
        scored.append((chunk, score))
    scored.sort(key=lambda item: (-item[1], item[0].chunk_index))

    result: list[RetrievedChunk] = []
    seen: set[str] = set()
    for chunk, score in scored:
        normalized = re.sub(r"\s+", " ", chunk.content).strip().casefold()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append(
            RetrievedChunk(
                chunk_id=chunk.id,
                document_id=doc_id,
                document_name=ready_document.filename,
                content=chunk.content,
                location=chunk.location,
                chunk_index=chunk.chunk_index,
                score=score,
            )
        )
        if len(result) >= limit:
            break
    return result


def expand_adjacent_context(
    session: Session,
    *,
    user_id: str,
    document_id: str,
    hits: list[RetrievedChunk],
    max_chunks: int,
) -> list[RetrievedChunk]:
    """Include nearby chunks from the same owner/document to restore local context."""
    if not hits:
        return []
    indexes = {
        neighbor
        for hit in hits
        for neighbor in (hit.chunk_index - 1, hit.chunk_index, hit.chunk_index + 1)
        if neighbor >= 0
    }
    rows = session.scalars(
        select(KnowledgeChunk)
        .where(
            KnowledgeChunk.user_id == user_id,
            KnowledgeChunk.document_id == document_id,
            KnowledgeChunk.chunk_index.in_(indexes),
        )
        .order_by(KnowledgeChunk.chunk_index)
        .limit(max_chunks)
    ).all()
    hit_scores = {hit.chunk_index: hit.score for hit in hits}
    result = []
    for chunk in rows:
        parent_score = max(
            (score for index, score in hit_scores.items() if abs(index - chunk.chunk_index) <= 1),
            default=0.0,
        )
        result.append(
            RetrievedChunk(
                chunk_id=chunk.id,
                document_id=document_id,
                document_name=hits[0].document_name,
                content=chunk.content,
                location=chunk.location,
                chunk_index=chunk.chunk_index,
                score=parent_score if chunk.chunk_index in hit_scores else parent_score * 0.92,
            )
        )
    return result
