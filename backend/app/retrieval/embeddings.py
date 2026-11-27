"""Pluggable embeddings (Ollama, Gemini, OpenAI, or disabled) with stdlib vector packing."""

from __future__ import annotations

import array
import logging
import math
import re
import time
from typing import List, Optional, Sequence

import httpx

from app.config import settings

logger = logging.getLogger("ka-bot.embeddings")

_SECRET_RE = re.compile(
    r"([?&](?:key|api_key|token)=[^&\s'\"]+|Bearer\s+[A-Za-z0-9._-]+|AIza[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9_-]{16,})",
    re.IGNORECASE,
)


def sanitize_error_text(exc: BaseException | str) -> str:
    """Strip any potential API keys or tokens before logging or persisting error strings."""
    return _SECRET_RE.sub("[REDACTED]", str(exc))


def pack_vector(vec: Sequence[float]) -> bytes:
    arr = array.array("f", vec)
    return arr.tobytes()


def unpack_vector(blob: bytes) -> array.array:
    arr = array.array("f")
    arr.frombytes(blob)
    return arr


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = math.fsum(x * y for x, y in zip(a, b))
    na = math.sqrt(math.fsum(x * x for x in a))
    nb = math.sqrt(math.fsum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def resolve_embed_provider() -> str:
    pref = settings.embed_provider.lower().strip()
    if pref != "auto":
        return pref
    if settings.ollama_url:
        return "ollama"
    if settings.gemini_api_key:
        return "gemini"
    if settings.openai_api_key:
        return "openai"
    return "none"


def _embed_batch_ollama(texts: List[str]) -> List[List[float]]:
    base = (settings.ollama_url or "").rstrip("/")
    with httpx.Client(timeout=60.0) as client:
        resp = client.post(
            f"{base}/api/embed",
            json={"model": settings.ollama_embed_model, "input": texts},
        )
        if resp.status_code == 200:
            data = resp.json()
            if "embeddings" in data:
                return data["embeddings"]
        vectors: List[List[float]] = []
        for txt in texts:
            r2 = client.post(
                f"{base}/api/embeddings",
                json={"model": settings.ollama_embed_model, "prompt": txt},
            )
            r2.raise_for_status()
            vectors.append(r2.json()["embedding"])
        return vectors


def _embed_batch_openai(texts: List[str]) -> List[List[float]]:
    base = settings.openai_base_url.rstrip("/")
    with httpx.Client(timeout=60.0) as client:
        resp = client.post(
            f"{base}/embeddings",
            headers={"Authorization": f"Bearer {settings.openai_api_key}"},
            json={"model": settings.openai_embed_model, "input": texts},
        )
        resp.raise_for_status()
        items = sorted(resp.json()["data"], key=lambda x: x["index"])
        return [item["embedding"] for item in items]


def _embed_batch_gemini(texts: List[str]) -> List[List[float]]:
    model = settings.gemini_embed_model
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:batchEmbedContents"
    )
    requests = [
        {
            "model": f"models/{model}",
            "content": {"parts": [{"text": t}]},
        }
        for t in texts
    ]
    with httpx.Client(timeout=60.0) as client:
        resp = client.post(
            url,
            headers={"x-goog-api-key": settings.gemini_api_key or ""},
            json={"requests": requests},
        )
        resp.raise_for_status()
        return [e["values"] for e in resp.json().get("embeddings", [])]


def _apply_embed_prefix(texts: List[str], *, is_query: bool) -> List[str]:
    """Apply model-specific retrieval prefixes (required by nomic-embed-text)."""
    provider = resolve_embed_provider()
    if provider == "ollama" and "nomic-embed" in settings.ollama_embed_model.lower():
        prefix = "search_query: " if is_query else "search_document: "
        return [f"{prefix}{t}" if not t.startswith(prefix) else t for t in texts]
    return texts


def embed_texts_sync(texts: List[str], *, is_query: bool = False) -> List[Optional[List[float]]]:
    """Embed a list of texts in batches with backoff. Returns empty list if disabled or unreachable."""
    if not texts:
        return []
    provider = resolve_embed_provider()
    if provider == "none":
        return []

    prefixed = _apply_embed_prefix(texts, is_query=is_query)
    results: List[Optional[List[float]]] = []
    batch_size = max(1, settings.embed_batch_size)

    for start in range(0, len(prefixed), batch_size):
        batch = [t[:6000] for t in prefixed[start : start + batch_size]]
        batch_vecs: Optional[List[List[float]]] = None
        for attempt in range(3):
            try:
                if provider == "ollama":
                    batch_vecs = _embed_batch_ollama(batch)
                elif provider == "openai":
                    batch_vecs = _embed_batch_openai(batch)
                elif provider == "gemini":
                    batch_vecs = _embed_batch_gemini(batch)
                break
            except Exception as exc:
                logger.warning(
                    "Embedding batch failed (%s, attempt %d/3): %s",
                    provider,
                    attempt + 1,
                    sanitize_error_text(exc),
                )
                if attempt < 2:
                    time.sleep(0.5 * (2**attempt))
        if batch_vecs and len(batch_vecs) == len(batch):
            results.extend(batch_vecs)
        else:
            results.extend([None] * len(batch))

    return results


def embed_query_sync(query: str) -> Optional[List[float]]:
    vecs = embed_texts_sync([query], is_query=True)
    return vecs[0] if vecs else None
