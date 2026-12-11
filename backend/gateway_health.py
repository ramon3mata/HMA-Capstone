"""Bounded model readiness probes using only the approved Ollama routes."""
import math
import os
import threading
import time
from datetime import datetime, timezone
from urllib.error import HTTPError

_lock = threading.Lock()
_cache = {}


def model_health(post_json, base_url, chat_model, embed_model):
    try:
        timeout = float(os.environ.get("RAG_MODEL_HEALTH_TIMEOUT", "5"))
        ttl = float(os.environ.get("RAG_MODEL_HEALTH_TTL", "30"))
        default_dimensions = "768" if embed_model.split(":")[0] == "nomic-embed-text" else "0"
        dimensions = int(os.environ.get("EMBED_DIMENSIONS", default_dimensions))
        if not (0 < timeout <= 5 and 0 <= ttl <= 300 and 0 <= dimensions <= 65536):
            raise ValueError
    except (ValueError, TypeError):
        return {"available": False, "gateway_reachable": False, "error": "invalid_health_configuration"}
    key = (base_url, chat_model, embed_model, dimensions, timeout, ttl)
    with _lock:
        cached = _cache.get(key)
        if cached and time.monotonic() < cached[0]:
            return {**cached[1], "cached": True}
        reachable = False
        chat_available = False
        embed_available = False
        actual_dimensions = None
        deadline = time.monotonic() + 10

        def probe(path, payload):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            return post_json(base_url + path, payload, timeout=min(timeout, remaining))

        try:
            chat = probe("/api/chat", {
                "model": chat_model, "messages": [{"role": "user", "content": "Reply OK."}],
                "stream": False, "options": {"temperature": 0, "num_predict": 2},
            })
            reachable = True
            content = chat.get("message", {}).get("content")
            chat_available = isinstance(content, str) and bool(content.strip())
        except Exception:
            pass
        try:
            try:
                embedding = probe("/api/embed", {
                    "model": embed_model, "input": "HMA connectivity check",
                })
                vectors = embedding.get("embeddings")
            except HTTPError as exc:
                if exc.code != 404:
                    raise
                # Older Ollama protocol, same explicitly configured model.
                embedding = probe("/api/embeddings", {
                    "model": embed_model, "prompt": "HMA connectivity check",
                })
                vectors = [embedding.get("embedding")]
            reachable = True
            vector = vectors[0] if isinstance(vectors, list) and vectors else None
            if isinstance(vector, list):
                actual_dimensions = len(vector)
                embed_available = bool(vector) and (not dimensions or len(vector) == dimensions) and all(
                    isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
                    for value in vector
                )
        except Exception:
            pass
        result = {
            "available": chat_available and embed_available,
            "gateway_reachable": reachable,
            "chat_model_available": chat_available,
            "embed_model_available": embed_available,
            "embedding_dimensions": actual_dimensions,
            "expected_embedding_dimensions": dimensions or None,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "cached": False,
        }
        # Report recent real probes, never assume model availability from DB counts.
        if len(_cache) >= 32:
            _cache.clear()
        lifetime = ttl if result["available"] else min(ttl, 5)
        _cache[key] = (time.monotonic() + lifetime, result)
        return result.copy()
