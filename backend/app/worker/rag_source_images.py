"""Associate verified RAG evidence with its original knowledge document images."""

from __future__ import annotations

import unicodedata


def _match_text(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def match_rag_source_images(
    quiz: dict,
    evidence: list[dict],
    *,
    document_id: str,
    document_title: str,
    image_references: set[str],
    captions: list[dict],
) -> dict[str, dict]:
    """Return one stable source-image reference per eligible, cited question.

    Captions must occur in full in the cited evidence. A caption shared by more
    than one source image is ambiguous and is deliberately not matched.
    """
    references_by_caption: dict[str, set[str]] = {}
    for item in captions:
        reference = item.get("sourceReference")
        caption = item.get("caption")
        if (
            not isinstance(reference, str)
            or reference not in image_references
            or not isinstance(caption, str)
            or not caption.strip()
        ):
            continue
        normalized = _match_text(caption)
        if normalized:
            references_by_caption.setdefault(normalized, set()).add(reference)

    # Only captions with one unique source image can establish an association.
    unique_captions = {
        caption: next(iter(references))
        for caption, references in references_by_caption.items()
        if len(references) == 1
    }
    evidence_by_id = {
        item.get("evidenceId"): item
        for item in evidence
        if isinstance(item.get("evidenceId"), str)
        and isinstance(item.get("text"), str)
    }
    candidates_by_evidence: dict[str, list[str]] = {}
    for evidence_id, item in evidence_by_id.items():
        text = _match_text(item["text"])
        candidates_by_evidence[evidence_id] = [
            reference
            for caption, reference in unique_captions.items()
            if caption in text
        ]

    assignments: dict[str, dict] = {}
    used_references: set[str] = set()
    questions = quiz.get("questions")
    if not isinstance(questions, list):
        return assignments
    for question in questions:
        if not isinstance(question, dict):
            continue
        question_id = question.get("questionId")
        evidence_ids = question.get("evidenceIds")
        if not isinstance(question_id, str) or not isinstance(evidence_ids, list):
            continue
        seen_evidence_ids: set[str] = set()
        for evidence_id in evidence_ids:
            if not isinstance(evidence_id, str) or evidence_id in seen_evidence_ids:
                continue
            seen_evidence_ids.add(evidence_id)
            source = evidence_by_id.get(evidence_id)
            if source is None:
                continue
            for reference in candidates_by_evidence.get(evidence_id, []):
                if reference in used_references:
                    continue
                location = source.get("location")
                assignments[question_id] = {
                    "kind": "knowledge_document_image",
                    "documentId": document_id,
                    "sourceReference": reference,
                    "sourceTitle": document_title,
                    "location": location if isinstance(location, str) else None,
                }
                used_references.add(reference)
                break
            if question_id in assignments:
                break
    return assignments
