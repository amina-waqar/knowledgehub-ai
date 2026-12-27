"""
Semantic similarity between an incident description and log message templates.

Uses the sentence-embedding model the application already loads for runbook
search (config.EMBEDDING_MODEL, all-MiniLM-L6-v2), so it adds no dependency and
no service. It is an optional second signal beside word matching
(investigation._text_scores); SEMANTIC_RETRIEVAL turns it on.

Costs, measured in docs/evaluation.md: the model's first load (cold), embedding
the description and the candidate messages (warm), and memory for the cache.
Embeddings of message templates are cached per workspace in memory, bounded, so a
repeat investigation embeds only the description. Nothing is stored in the
database and nothing leaves the machine.

Similarity is not relevance and not causation: "checkout is slow" and "payment
provider timed out" can be close in meaning and unrelated in cause.
"""
import sys
import threading
import time
from collections import OrderedDict
from typing import Optional

from config import settings

CACHE_LIMIT = 20_000
_cache: "OrderedDict[tuple, list]" = OrderedDict()
_lock = threading.Lock()
_local_model = None


def enabled() -> bool:
    return bool(getattr(settings, "SEMANTIC_RETRIEVAL", False))


def _model():
    """The application's model if it is loaded, else one loaded here (once)."""
    global _local_model
    main = sys.modules.get("main")
    if main is not None and hasattr(main, "get_embedding_model"):
        try:
            return main.get_embedding_model()
        except Exception:
            return None
    if _local_model is None:
        from sentence_transformers import SentenceTransformer

        _local_model = SentenceTransformer(settings.EMBEDDING_MODEL)
    return _local_model


def _embed(model, texts: list[str]):
    return model.encode(texts, batch_size=64, normalize_embeddings=True, show_progress_bar=False)


def scores(workspace_id: int, query: str, keyed_messages: list[tuple]) -> Optional[dict]:
    """
    {key: cosine similarity (-1..1)} of the query to each (key, message), or None
    when the model is unavailable. Only messages not already cached are embedded.
    """
    if not keyed_messages or not query.strip():
        return {}
    try:
        model = _model()
        if model is None:
            return None
        missing = []
        with _lock:
            for key, message in keyed_messages:
                full = (workspace_id, key)
                if full in _cache:
                    _cache.move_to_end(full)
                else:
                    missing.append((full, message))
        if missing:
            vectors = _embed(model, [m for _, m in missing])
            with _lock:
                for (full, _), vector in zip(missing, vectors):
                    _cache[full] = vector
                while len(_cache) > CACHE_LIMIT:
                    _cache.popitem(last=False)
        query_vector = _embed(model, [query])[0]
        with _lock:
            return {key: float(_cache[(workspace_id, key)] @ query_vector) for key, _ in keyed_messages}
    except Exception:
        return None


def clear_cache() -> None:
    with _lock:
        _cache.clear()
