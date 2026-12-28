"""Exact raw query-vector caching.

Preserves the original ModelGateway embedding interface.
Uses request-local gateway telemetry and a persistent cache.
"""

from copy import deepcopy
from numbers import Integral
from time import perf_counter

import base64
import hashlib
import numpy as np


class QueryCacheError(ValueError):
    pass


class CachedQueryGateway:

    def __init__(
        self,
        gateway,
        cache,
        *,
        model,
        dimensions,
        namespace,
        provider,
        model_epoch,
        gateway_epoch,
        batch_size=64
    ):

        fields = (
            model,
            namespace,
            provider,
            model_epoch,
            gateway_epoch
        )

        if any(
            not isinstance(x, str) or not x.strip()
            for x in fields
        ):
            raise QueryCacheError(
                "Explicit cache identity required"
            )

        if type(dimensions) is not int or dimensions <= 0:
            raise QueryCacheError("Invalid dimensions")

        if type(batch_size) is not int or not 1 <= batch_size <= 64:
            raise QueryCacheError("Invalid batch size")

        self._gateway = gateway
        self._cache = cache
        self._dimensions = dimensions
        self._batch_size = batch_size

        self._identity = dict(
            schema=1,
            stage="raw_query_embedding",
            model=model,
            dimensions=dimensions,
            namespace=namespace,
            provider=provider,
            model_epoch=model_epoch,
            gateway_epoch=gateway_epoch,
            dtype="float32_le",
            normalization="none"
        )

        self._events = []


    def _descriptor(self, text):

        return {
            **self._identity,

            "text_sha256": hashlib.sha256(
                text.encode("utf-8")
            ).hexdigest()
        }


    def _validate(self, vectors, count):

        if (
            not isinstance(vectors, np.ndarray)
            or vectors.dtype != np.float32
            or vectors.shape != (count, self._dimensions)
            or not np.isfinite(vectors).all()
        ):
            raise QueryCacheError(
                "Invalid raw embedding array"
            )

        norms = np.linalg.norm(vectors, axis=1)

        if (
            not np.isfinite(norms).all()
            or np.any(norms <= 0)
        ):
            raise QueryCacheError(
                "Invalid raw embedding norm"
            )

        return vectors


    def _encode(self, vector):

        # Preserve exact binary float32 values.
        # Do not normalize or round the vector.

        return {
            "vector_b64": base64.b64encode(
                np.asarray(
                    vector,
                    dtype="<f4"
                ).tobytes()
            ).decode("ascii")
        }


    def _decode(self, value):

        try:

            if (
                not isinstance(value, dict)
                or set(value) != {"vector_b64"}
            ):
                raise ValueError("Invalid payload")

            encoded = value["vector_b64"]

            expected = 4 * (
                (4 * self._dimensions + 2) // 3
            )

            if (
                not isinstance(encoded, str)
                or len(encoded) != expected
            ):
                raise ValueError("Invalid encoded size")

            raw = base64.b64decode(
                encoded,
                validate=True
            )

            if len(raw) != 4 * self._dimensions:
                raise ValueError("Invalid raw size")

            vector = np.frombuffer(
                raw,
                dtype="<f4"
            ).astype(
                np.float32,
                copy=True
            )

            return self._validate(
                vector.reshape(1, -1),
                1
            )[0]

        except (ValueError, TypeError, KeyError) as exc:

            raise QueryCacheError(
                "Invalid cached raw embedding"
            ) from exc


    def embed(self, texts, *, stage="retrieval"):

        if (
            not isinstance(texts, (list, tuple))
            or not texts
            or any(
                not isinstance(t, str) or not t.strip()
                for t in texts
            )
            or not isinstance(stage, str)
            or not stage.strip()
        ):
            raise QueryCacheError(
                "Invalid embedding request"
            )

        texts = list(texts)

        started = perf_counter()

        event = dict(
            stage=stage,
            requested=len(texts),
            cache_hits=0,
            computed_embeddings=0,
            gateway_calls=0,
            reported_embedding_tokens=0,
            status="failed"
        )

        resolved, missing = {}, []

        try:

            # Resolve identical inputs once.
            for text in dict.fromkeys(texts):

                value = self._cache.get(
                    self._descriptor(text)
                )

                if value is None:
                    missing.append(text)

                else:
                    resolved[text] = self._decode(value)

            event["cache_hits"] = sum(
                text in resolved
                for text in texts
            )

            # Only missing inputs reach the real gateway.
            for start in range(
                0, len(missing), self._batch_size
            ):

                batch = missing[
                    start:start + self._batch_size
                ]

                event["gateway_calls"] += 1

                vectors, tokens = self._gateway.embed(
                    batch,
                    stage=stage
                )

                if (
                    isinstance(tokens, bool)
                    or not isinstance(tokens, Integral)
                    or tokens < 0
                ):
                    raise QueryCacheError(
                        "Invalid gateway token count"
                    )

                event["reported_embedding_tokens"] += int(
                    tokens
                )

                self._validate(
                    vectors,
                    len(batch)
                )

                event["computed_embeddings"] += len(batch)

                for text, vector in zip(batch, vectors):

                    self._cache.put(
                        self._descriptor(text),
                        self._encode(vector)
                    )

                    resolved[text] = vector.copy()

            # Preserve original request ordering.
            output = np.stack([
                resolved[text]
                for text in texts
            ])

            event["status"] = "success"

            # Original ModelGateway return contract.
            return output, event["reported_embedding_tokens"]

        finally:

            event["elapsed_seconds"] = (
                perf_counter() - started
            )

            self._events.append(event)


    def call_json(self, *args, **kwargs):

        return self._gateway.call_json(*args, **kwargs)


    def route_json(self, *args, **kwargs):

        return self._gateway.route_json(*args, **kwargs)


    def telemetry(self):

        # Preserve native model-usage telemetry.
        return self._gateway.telemetry()


    def usage_summary(self):

        return self._gateway.usage_summary()


    def cache_telemetry(self):

        # Cache activity is tracked separately.
        return deepcopy(self._events)
