from copy import deepcopy
from time import perf_counter
from numbers import Integral
import numpy as np
from app.generation.gateway import ModelGateway
from app.storage.embedding_cache import EmbeddingCache

class CachedEmbeddingError(ValueError):
    pass

def unpack_gateway_result(result, count, dimensions):
    # ModelGateway returns embeddings and token usage, not just embeddings.
    if not isinstance(result, tuple) or len(result) != 2:
        raise CachedEmbeddingError('Unexpected ModelGateway return contract')
    vectors, tokens = result
    if not isinstance(vectors, np.ndarray):
        raise CachedEmbeddingError('Expected gateway ndarray')
    if isinstance(tokens, bool) or not isinstance(tokens, Integral) or tokens < 0:
        raise CachedEmbeddingError('Invalid gateway token count')
    if vectors.shape != (count, dimensions) or vectors.dtype != np.float32:
        raise CachedEmbeddingError('Invalid gateway vector shape or dtype')
    if not np.isfinite(vectors).all():
        raise CachedEmbeddingError('Nonfinite gateway vectors')
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or np.any(norms <= 0):
        raise CachedEmbeddingError('Invalid gateway vector norms')
    normalized = vectors / norms
    if not np.allclose(np.linalg.norm(normalized, axis=1), 1, atol=1e-5, rtol=0):
        raise CachedEmbeddingError('Normalization failed')
    return normalized, int(tokens)

class CachedEmbeddingService:
    def __init__(self, client, settings, cache, *, batch_size=64):
        if not isinstance(cache, EmbeddingCache):
            raise CachedEmbeddingError('Invalid embedding cache')
        if type(batch_size) is not int or not 1 <= batch_size <= 64:
            raise CachedEmbeddingError('Invalid embedding batch size')
        config = cache.configuration()
        if (config['model'] != settings.embedding_model
                or config['dimensions'] != settings.embedding_dimensions
                or not settings.normalize_embeddings):
            raise CachedEmbeddingError('Incompatible embedding configuration')
        self.gateway = ModelGateway(client, settings)
        self.cache, self.batch_size = cache, batch_size
        self.dimensions = config['dimensions']
        self._events = []

    def embed(self, texts, *, stage='cached_embedding'):
        if (not isinstance(texts, (list, tuple)) or not texts
                or any(not isinstance(t, str) or not t.strip() for t in texts)):
            raise CachedEmbeddingError('Invalid embedding input')
        if not isinstance(stage, str) or not stage.strip():
            raise CachedEmbeddingError('Invalid embedding stage')
        texts = list(texts)
        start = perf_counter()
        event = dict(stage=stage, requested_embeddings=len(texts),
                     unique_inputs=len(set(texts)), cache_hits=0, cache_misses=0,
                     unique_cache_misses=0, gateway_calls=0,
                     gateway_inputs_requested=0, computed_embeddings=0,
                     reported_embedding_tokens=0, cache_entries_written=0,
                     cache_lookup_seconds=0., gateway_seconds=0.,
                     cache_write_seconds=0., status='failed')
        resolved, missing = {}, []
        try:
            tick = perf_counter()
            try:
                for text in dict.fromkeys(texts):
                    vector = self.cache.get(text)
                    if vector is None:
                        missing.append(text)
                    else:
                        resolved[text] = vector
            finally:
                event['cache_lookup_seconds'] = perf_counter() - tick
            event['cache_hits'] = sum(t in resolved for t in texts)
            event['cache_misses'] = len(texts) - event['cache_hits']
            event['unique_cache_misses'] = len(missing)
            for offset in range(0, len(missing), self.batch_size):
                batch = missing[offset:offset + self.batch_size]
                event['gateway_calls'] += 1
                event['gateway_inputs_requested'] += len(batch)
                tick = perf_counter()
                try:
                    result = self.gateway.embed(batch, stage=stage)
                    vectors, tokens = unpack_gateway_result(result, len(batch), self.dimensions)
                finally:
                    event['gateway_seconds'] += perf_counter() - tick
                event['reported_embedding_tokens'] += tokens
                event['computed_embeddings'] += len(batch)
                tick = perf_counter()
                try:
                    for text, vector in zip(batch, vectors):
                        event['cache_entries_written'] += int(self.cache.put(text, vector))
                        resolved[text] = vector
                finally:
                    event['cache_write_seconds'] += perf_counter() - tick
            output = np.stack([resolved[t] for t in texts])
            event['avoided_embedding_computations'] = len(texts) - event['computed_embeddings']
            event['avoided_gateway_calls'] = ((len(texts) + self.batch_size - 1)
                                             // self.batch_size - event['gateway_calls'])
            event['status'] = 'success'
            return output
        except Exception as exc:
            event['error_type'] = type(exc).__name__
            raise
        finally:
            event['elapsed_seconds'] = perf_counter() - start
            self._events.append(event)

    def telemetry(self):
        return deepcopy(self._events)

    def usage_summary(self):
        ok = [e for e in self._events if e['status'] == 'success']
        requested = sum(e['requested_embeddings'] for e in ok)
        hits = sum(e['cache_hits'] for e in ok)
        result = dict(requests=len(self._events), successful_requests=len(ok),
                      failed_requests=len(self._events)-len(ok), requested_embeddings=requested,
                      cache_hits=hits, cache_hit_rate=hits/requested if requested else 0.)
        for key in ('computed_embeddings', 'gateway_calls', 'reported_embedding_tokens', 'total_elapsed_seconds'):
            field = 'elapsed_seconds' if key == 'total_elapsed_seconds' else key
            result[key] = sum(e[field] for e in self._events)
        for key in ('avoided_embedding_computations', 'avoided_gateway_calls'):
            result[key] = sum(e[key] for e in ok)
        return result
