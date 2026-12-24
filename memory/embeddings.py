"""
memory/embeddings.py — text to vectors, so memory can be searched by meaning.

Vectors come from Google's embedding model. Saved facts are sent there only when
Gemini is the chosen provider, which already receives the conversation. In every
other case, and whenever the call fails, embed() returns None and the caller
searches by words instead: recall must never break because the network did.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import time
from typing import Optional

import numpy as np

MODEL = "gemini-embedding-2"
_DIMENSIONS = 768
_TIMEOUT_MS = 10_000
_WORKERS = 8
# After a failure, go straight to word search for a while rather than making
# every recall wait for the same timeout.
_REST_SECONDS = 60.0

_resting_until = 0.0


def available() -> bool:
    if time.monotonic() < _resting_until:
        return False
    try:
        from core import gemini
        from memory.config_manager import get_ai_provider
        return (get_ai_provider() or "gemini") == "gemini" and bool(gemini.api_key())
    except Exception:
        return False


def _embed_one(client, text: str) -> np.ndarray:
    from google.genai import types
    reply = client.models.embed_content(
        model=MODEL, contents=text,
        config=types.EmbedContentConfig(output_dimensionality=_DIMENSIONS),
    )
    vec = np.array(reply.embeddings[0].values, dtype=np.float32)
    norm = float(np.linalg.norm(vec))
    if vec.shape != (_DIMENSIONS,) or not norm:
        raise ValueError(f"unexpected embedding of shape {vec.shape}")
    return vec / norm


def embed(query: str, documents: list[tuple[str, str]]) -> Optional[tuple[np.ndarray, list[np.ndarray]]]:
    """Unit vectors for a query and for (title, text) documents, or None."""
    global _resting_until
    if not available():
        return None
    # The wording this model expects for searching: a prefix, not a task type.
    texts = [f"task: search result | query: {query}"]
    texts += [f"title: {title or 'none'} | text: {text}" for title, text in documents]
    try:
        from core import gemini
        client = gemini.client(timeout_ms=_TIMEOUT_MS)
        with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
            vectors = list(pool.map(lambda t: _embed_one(client, t), texts))
        return vectors[0], vectors[1:]
    except Exception as e:
        _resting_until = time.monotonic() + _REST_SECONDS
        print(f"[Cerebro] Search by meaning is unavailable, using words: {e}")
        return None
