import math
import os

import httpx

OPENROUTER_EMBEDDINGS_URL = "https://openrouter.ai/api/v1/embeddings"
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"
OPENROUTER_DEFAULT_MODEL = f"openai/{DEFAULT_EMBEDDING_MODEL}"


class EmbeddingError(RuntimeError):
    pass


class PermanentEmbeddingError(EmbeddingError):
    pass


class EmbeddingAuthenticationError(PermanentEmbeddingError):
    pass


def embedding_settings() -> tuple[str, int]:
    model = os.getenv("EMBEDDING_MODEL", OPENROUTER_DEFAULT_MODEL).strip()
    dimension = int(os.getenv("EMBEDDING_DIMENSION", "1536"))
    if not model or not 1 <= dimension <= 16000:
        raise ValueError("Invalid embedding model or dimension")
    # Preserve the stored model identifier for existing document vectors.
    if model == OPENROUTER_DEFAULT_MODEL:
        model = DEFAULT_EMBEDDING_MODEL
    return model, dimension


def embed(client: httpx.Client, texts: list[str], model: str, dimension: int) -> list[list[float]]:
    key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not key:
        raise EmbeddingAuthenticationError("OPENROUTER_API_KEY is required for embeddings")
    model_slug = OPENROUTER_DEFAULT_MODEL if model == DEFAULT_EMBEDDING_MODEL else model
    try:
        response = client.post(
            OPENROUTER_EMBEDDINGS_URL,
            headers={"Authorization": f"Bearer {key}"},
            json={"input": texts, "model": model_slug, "dimensions": dimension},
        )
    except httpx.RequestError:
        raise EmbeddingError("Could not reach the embedding provider") from None
    if response.status_code == 401:
        raise EmbeddingAuthenticationError("OpenRouter rejected OPENROUTER_API_KEY (HTTP 401)")
    if response.status_code in {408, 429} or response.status_code >= 500:
        raise EmbeddingError(f"Embedding provider returned HTTP {response.status_code}")
    if not response.is_success:
        raise PermanentEmbeddingError(f"Embedding provider returned HTTP {response.status_code}")
    try:
        by_index = {item["index"]: item["embedding"] for item in response.json()["data"]}
        vectors = [by_index[index] for index in range(len(texts))]
        if len(by_index) != len(texts) or any(
            len(vector) != dimension or not all(
                isinstance(value, (float, int)) and math.isfinite(value) for value in vector
            )
            for vector in vectors
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError, OverflowError):
        raise PermanentEmbeddingError("Embedding provider returned invalid vectors") from None
    return vectors
