"""The spending gate: counts, limits and writes down every paid call. Same class as in Notebook 10.

In:  a call to the model
Out: the reply, or a refusal when the approved number is used up
"""
import threading,json
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
class LiveBudgetProvider189F1D:

    max_retries = 0

    def __init__(self, client, ledger_path, limit):

        self.client = client
        self.ledger_path = Path(ledger_path)

        self.limit = limit

        self.lock = threading.RLock()

        self.enabled = False
        self.attempts = []

        self.responses = SimpleNamespace(
            create=lambda **kwargs: self.execute("llm", **kwargs)
        )

        self.embeddings = SimpleNamespace(
            create=lambda **kwargs: self.execute("embedding", **kwargs)
        )

        self.persist()

    def snapshot(self):

        with self.lock:

            attempts = [
                dict(event) for event in self.attempts
            ]

            return {
                "approved_attempts": self.limit,
                "attempts_used": len(attempts),
                "attempts_remaining": self.limit - len(attempts),
                "provider_enabled": self.enabled,
                "attempts": attempts
            }

    def persist(self):

        with self.lock:

            temporary = self.ledger_path.with_suffix(".tmp")

            temporary.write_text(
                json.dumps(self.snapshot(), indent=2),
                encoding="utf-8"
            )

            temporary.replace(self.ledger_path)

    def enable(self):

        with self.lock:

            assert len(self.attempts) < self.limit

            self.enabled = True

            self.persist()

    def disable(self):

        with self.lock:

            self.enabled = False

            self.persist()

    def execute(self, endpoint, **kwargs):

        expected_model = (

            "gpt-6.1-terra"

            if endpoint == "llm"

            else "text-embedding-3-small"
        )

        if kwargs.get("model") != expected_model:

            raise RuntimeError("Unexpected model configuration")

        if endpoint == "llm":

            kwargs["max_output_tokens"] = min(
                kwargs.get("max_output_tokens") or 4000,
                4000
            )

        # Reserve and persist the attempt BEFORE making the call.

        with self.lock:

            if (
                not self.enabled
                or len(self.attempts) >= self.limit
            ):

                raise RuntimeError(
                    "Authorized live provider budget exhausted or disabled"
                )

            event = {
                "attempt": len(self.attempts) + 1,
                "endpoint": endpoint,
                "model": expected_model,
                "status": "started",
                "input_tokens": None,
                "output_tokens": None,
                "total_tokens": None,
                "elapsed_ms": None
            }

            self.attempts.append(event)

            if len(self.attempts) >= self.limit:

                self.enabled = False

            self.persist()

        started = perf_counter()

        try:

            if endpoint == "llm":

                response = self.client.responses.create(**kwargs)

            else:

                response = self.client.embeddings.create(**kwargs)

            usage = getattr(response, "usage", None)

            input_tokens = getattr(usage, "input_tokens", None)

            if input_tokens is None:

                input_tokens = getattr(usage, "prompt_tokens", None)

            with self.lock:

                event.update(

                    status="success",

                    input_tokens=input_tokens,

                    output_tokens=(
                        getattr(usage, "output_tokens", None)
                        if endpoint == "llm" else 0
                    ),

                    total_tokens=getattr(
                        usage, "total_tokens", None
                    )
                )

            return response

        except Exception as error:

            with self.lock:

                event["status"] = "failed"
                event["error_type"] = type(error).__name__

            raise

        finally:

            with self.lock:

                event["elapsed_ms"] = round(
                    (perf_counter() - started) * 1000,
                    2
                )

                self.persist()

