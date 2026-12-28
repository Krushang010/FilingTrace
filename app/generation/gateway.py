"""System V2 model access and versioned prompt management."""

from dataclasses import dataclass
from types import MappingProxyType
from time import perf_counter

import hashlib
import json
import numpy as np

from app.storage.frozen_data import DataIntegrityError


# -----------------------------------------------------
# A. Immutable model configuration
# -----------------------------------------------------

@dataclass(frozen=True)
class ModelSettings:

    generation_model: str
    routing_model: str
    assessment_model: str
    embedding_model: str
    embedding_dimensions: int
    normalize_embeddings: bool


# -----------------------------------------------------
# B. Versioned prompt registry
# -----------------------------------------------------

class PromptRegistry:

    def __init__(self, prompts):

        if not prompts or not all(
            isinstance(name, str)
            and isinstance(value, str)
            and value.strip()
            for name, value in prompts.items()
        ):
            raise DataIntegrityError(
                "Invalid prompt registry"
            )

        self._prompts = MappingProxyType(
            dict(prompts)
        )

    def get(self, name):

        return self._prompts[name]

    def fingerprint(self, name):

        return hashlib.sha256(
            self.get(name).encode("utf-8")
        ).hexdigest()

    def snapshot(self):

        return dict(self._prompts)

    def __len__(self):

        return len(self._prompts)


# -----------------------------------------------------
# C. Request-scoped model gateway
# -----------------------------------------------------

class ModelGateway:
    """Model access with request-local usage telemetry."""

    def __init__(self, client, settings):

        self._client = client
        self.settings = settings

        # Each request receives its own gateway instance.
        self._events = []

    @staticmethod
    def _token_count(value):

        if (
            isinstance(value, int)
            and not isinstance(value, bool)
            and value >= 0
        ):
            return value

        return None

    def _record(
        self,
        kind,
        stage,
        model,
        started,
        response,
        error
    ):

        usage = getattr(response, "usage", None)

        input_tokens = getattr(
            usage, "input_tokens", None
        )

        if input_tokens is None:

            input_tokens = getattr(
                usage, "prompt_tokens", None
            )

        self._events.append({

            "kind": kind,
            "stage": stage,
            "model": model,

            "success": error is None,

            "input_tokens": self._token_count(
                input_tokens
            ),

            "output_tokens": self._token_count(
                getattr(usage, "output_tokens", None)
            ),

            "total_tokens": self._token_count(
                getattr(usage, "total_tokens", None)
            ),

            "elapsed_seconds":
                perf_counter() - started,

            "error_type": (
                type(error).__name__
                if error is not None else None
            )
        })

    def telemetry(self):

        # Return copies, not internal mutable state.
        return [dict(event) for event in self._events]

    def usage_summary(self):

        events = self._events

        return {
            "provider_invocations": len(events),

            "successful_invocations": sum(
                event["success"] for event in events
            ),

            "failed_invocations": sum(
                not event["success"] for event in events
            ),

            "reported_total_tokens": sum(
                event["total_tokens"] or 0
                for event in events
            ),

            "unknown_usage_invocations": sum(
                event["total_tokens"] is None
                for event in events
            ),

            "model_seconds": sum(
                event["elapsed_seconds"]
                for event in events
            )
        }

    # -------------------------------------------------
    # E. Structured JSON generation
    # -------------------------------------------------

    def call_json(
        self,
        prompt,
        payload,
        *,
        model=None,
        stage="generation"
    ):

        model = (
            self.settings.generation_model
            if model is None else model
        )

        if model not in {
            self.settings.generation_model,
            self.settings.routing_model,
            self.settings.assessment_model
        }:
            raise ValueError("Unconfigured model")

        # Preserve the exact frozen FN074 request format.

        request_input = (
            "Return JSON:\n"
            + json.dumps(payload, ensure_ascii=False)
        )

        started = perf_counter()
        response = None
        error = None

        try:

            response = self._client.responses.create(

                model=model,

                instructions=prompt,

                input=request_input,

                text={
                    "format": {
                        "type": "json_object"
                    }
                }
            )

            result = json.loads(
                response.output_text
            )

            if not isinstance(result, dict):

                raise ValueError(
                    "Expected a JSON object"
                )

            tokens = self._token_count(
                response.usage.total_tokens
            )

            if tokens is None:

                raise ValueError(
                    "Invalid model token usage"
                )

            return result, tokens

        except Exception as exc:

            error = exc
            raise

        finally:

            self._record(
                "llm",
                stage,
                model,
                started,
                response,
                error
            )

    def route_json(self, prompt, payload):

        return self.call_json(
            prompt,
            payload,
            model=self.settings.routing_model,
            stage="routing"
        )

    # -------------------------------------------------
    # F. Centralized embedding requests
    # -------------------------------------------------

    def embed(self, texts, *, stage="retrieval"):

        if (
            not isinstance(texts, list)
            or not texts
            or not all(
                isinstance(text, str) and text.strip()
                for text in texts
            )
        ):
            raise ValueError(
                "Expected a non-empty list of texts"
            )

        model = self.settings.embedding_model

        started = perf_counter()
        response = None
        error = None

        try:

            response = self._client.embeddings.create(
                model=model,
                input=list(texts)
            )

            items = response.data

            # Preserve input-to-embedding alignment.

            if [item.index for item in items] != list(
                range(len(texts))
            ):
                raise ValueError(
                    "Embedding response alignment mismatch"
                )

            vectors = np.asarray(
                [item.embedding for item in items],
                dtype=np.float32
            )

            if vectors.shape != (
                len(texts),
                self.settings.embedding_dimensions
            ):
                raise ValueError(
                    "Unexpected embedding dimensions"
                )

            if not np.isfinite(vectors).all():

                raise ValueError(
                    "Non-finite embedding values"
                )

            if np.any(
                np.linalg.norm(vectors, axis=1) == 0
            ):
                raise ValueError(
                    "Zero-length embedding"
                )

            tokens = self._token_count(
                response.usage.total_tokens
            )

            if tokens is None:

                raise ValueError(
                    "Invalid embedding token usage"
                )

            # Return raw float32 vectors.
            # Preserve the original normalization step
            # in the calling retrieval workflow.

            return vectors, tokens

        except Exception as exc:

            error = exc
            raise

        finally:

            self._record(
                "embedding",
                stage,
                model,
                started,
                response,
                error
            )
