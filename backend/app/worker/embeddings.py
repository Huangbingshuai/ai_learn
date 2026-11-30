"""DashScope-compatible embedding calls shared by ingestion and retrieval."""

import httpx

from app.config import Settings


def embed_texts(settings: Settings, texts: list[str]) -> list[list[float]]:
    key = settings.dashscope_api_key.get_secret_value()
    if not key:
        raise ValueError("Embedding API key is not configured")
    response = httpx.post(
        f"{settings.dashscope_base_url.rstrip('/')}/embeddings",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "model": settings.document_embedding_model,
            "input": texts,
            "dimensions": settings.document_embedding_dimensions,
            "encoding_format": "float",
        },
        timeout=min(settings.model_timeout, 90),
    )
    response.raise_for_status()
    data = response.json().get("data", [])
    data.sort(key=lambda item: item.get("index", 0))
    vectors = [item.get("embedding") for item in data]
    if len(vectors) != len(texts) or any(
        not isinstance(vector, list) or len(vector) != settings.document_embedding_dimensions
        for vector in vectors
    ):
        raise ValueError("Embedding response shape mismatch")
    return vectors
