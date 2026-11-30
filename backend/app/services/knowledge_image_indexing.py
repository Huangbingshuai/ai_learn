"""Map MinerU image markers to local text context and enrich retrieval-only sections."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.services.knowledge_documents import normalize_image_reference

_IMAGE_REFERENCE = re.compile(
    r"!\[([^\]]*)\]\(\s*(?:<([^>]+)>|([^\s)]+))(?:\s+[^)]*)?\s*\)"
)
_INLINE_MARKDOWN = re.compile(r"`([^`]+)`|\*\*([^*]+)\*\*|\*([^*]+)\*|__([^_]+)__|_([^_]+)_")


@dataclass(frozen=True)
class ImageOccurrence:
    section_index: int
    location: str
    start: int
    end: int
    source_reference: str
    context: str


def _marker_reference(match: re.Match[str]) -> str | None:
    return normalize_image_reference(match.group(2) or match.group(3) or "")


def _clean_context(value: str) -> str:
    value = _IMAGE_REFERENCE.sub(lambda match: match.group(1).strip(), value)
    value = _INLINE_MARKDOWN.sub(lambda match: next((part for part in match.groups() if part), ""), value)
    return re.sub(r"\s+", " ", value).strip()


def find_image_occurrences(
    sections: list[tuple[str, str]], source_reference: str, context_chars: int
) -> list[ImageOccurrence]:
    """Return every exact, normalized marker occurrence and its bounded local context."""
    normalized_target = normalize_image_reference(source_reference)
    if normalized_target is None:
        return []
    occurrences: list[ImageOccurrence] = []
    for section_index, (location, text) in enumerate(sections):
        for match in _IMAGE_REFERENCE.finditer(text):
            if _marker_reference(match) != normalized_target:
                continue
            half_context = max(40, context_chars // 2)
            start = max(0, match.start() - half_context)
            end = min(len(text), match.end() + half_context)
            context = _clean_context(text[start:end])[:context_chars]
            occurrences.append(
                ImageOccurrence(
                    section_index=section_index,
                    location=location,
                    start=match.start(),
                    end=match.end(),
                    source_reference=normalized_target,
                    context=context,
                )
            )
    return occurrences


def enrich_sections_with_image_captions(
    sections: list[tuple[str, str]], captions_by_reference: dict[str, str]
) -> list[tuple[str, str]]:
    """Insert only captions whose normalized source marker exists in the section text."""
    if not captions_by_reference:
        return list(sections)
    normalized_captions = {
        reference: caption.strip()
        for raw_reference, caption in captions_by_reference.items()
        if (reference := normalize_image_reference(raw_reference)) and caption.strip()
    }

    enriched: list[tuple[str, str]] = []
    for location, text in sections:
        def replace(match: re.Match[str]) -> str:
            reference = _marker_reference(match)
            caption = normalized_captions.get(reference or "")
            if caption is None:
                return f"图片：{match.group(1).strip()}" if match.group(1).strip() else "[图片内容暂不可用]"
            alt = match.group(1).strip()
            prefix = f"图片标注：{alt}。" if alt else ""
            return f"{prefix}图片内容描述：{caption}"

        enriched.append((location, _IMAGE_REFERENCE.sub(replace, text)))
    return enriched
