"""Request-scoped provider resilience and safe application failure handling."""

from copy import deepcopy
from time import sleep, perf_counter
from types import SimpleNamespace

import json

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError
)

from langgraph.errors import GraphRecursionError

from app.retrieval.service import EvidenceIntegrityError

from app.application import FinancialResearchApplication

def is_transient_166(error):

    if isinstance(error, (TimeoutError, APIConnectionError)):
        return True

    if isinstance(error, APIStatusError):
        return error.status_code in {408, 500, 502, 503, 504}

    return False

def classify_failure_166(error):

    if isinstance(error, EvidenceIntegrityError):
        return (
            "evidence_integrity_failure",
            "The financial evidence could not be validated.",
            False
        )

    if isinstance(error, (TimeoutError, APITimeoutError)):
        return (
            "request_timeout",
            "The request timed out. Please try again.",
            True
        )

    if isinstance(error, APIConnectionError):
        return (
            "provider_connection_failure",
            "The AI service is temporarily unavailable.",
            True
        )

    if isinstance(error, APIStatusError):

        retryable = (
            error.status_code in {408, 429}
            or error.status_code >= 500
        )

        return (
            "provider_request_failure",
            "The AI service could not complete this request.",
            retryable
        )

    if isinstance(error, json.JSONDecodeError):
        return (
            "invalid_model_response",
            "The AI response could not be processed reliably.",
            True
        )

    if isinstance(error, GraphRecursionError):
        return (
            "workflow_limit_reached",
            "The research workflow could not complete safely.",
            False
        )

    raise error

class ProviderConfigurationError(RuntimeError):
    pass


class RequestRetryProvider:

    MAX_RETRIES = 1
    RETRY_DELAY_SECONDS = 0.5

    def __init__(self, provider, wait=sleep):

        # Avoid multiplying our retry budget through
        # the provider SDK's own automatic retries.

        sdk_retries = getattr(
            provider, "max_retries", None
        )

        if sdk_retries is not None and sdk_retries != 0:

            raise ProviderConfigurationError(
                "Provider SDK automatic retries must be disabled"
            )

        self._remaining = self.MAX_RETRIES
        self._events = []
        self._wait = wait
        self._logical_calls = 0

        self.responses = SimpleNamespace(
            create=self._wrap(
                provider.responses.create,
                "llm"
            )
        )

        self.embeddings = SimpleNamespace(
            create=self._wrap(
                provider.embeddings.create,
                "embedding"
            )
        )

    def _wrap(self, create, endpoint):

        def execute(**kwargs):

            self._logical_calls += 1
            logical_call_id = self._logical_calls

            attempt = 0

            while True:

                attempt += 1
                started = perf_counter()

                event = {
                    "logical_call_id": logical_call_id,
                    "endpoint": endpoint,
                    "model": kwargs.get("model"),
                    "attempt": attempt,
                    "status": "failed",
                    "retry_scheduled": False,
                    "total_tokens": None
                }

                try:

                    response = create(**kwargs)

                    event["status"] = "success"

                    usage = getattr(
                        response, "usage", None
                    )

                    tokens = getattr(
                        usage, "total_tokens", None
                    )

                    if type(tokens) is int and tokens >= 0:

                        event["total_tokens"] = tokens

                    return response

                except Exception as error:

                    event["error_type"] = (
                        type(error).__name__
                    )

                    retry = (
                        is_transient_166(error)
                        and self._remaining > 0
                    )

                    event["retry_scheduled"] = retry

                    if not retry:
                        raise

                    self._remaining -= 1

                finally:

                    event["elapsed_seconds"] = (
                        perf_counter() - started
                    )

                    self._events.append(event)

                self._wait(self.RETRY_DELAY_SECONDS)

        return execute

    def telemetry(self):

        return deepcopy(self._events)

    def usage_summary(self):

        events = self._events

        return {
            "total_attempts": len(events),

            "logical_provider_calls":
                self._logical_calls,

            "successful_attempts": sum(
                e["status"] == "success"
                for e in events
            ),

            "failed_attempts": sum(
                e["status"] == "failed"
                for e in events
            ),

            "retries_used": (
                self.MAX_RETRIES - self._remaining
            ),

            "known_llm_tokens": sum(
                e["total_tokens"]
                for e in events

                if e["endpoint"] == "llm"
                and e["total_tokens"] is not None
            ),

            "known_embedding_tokens": sum(
                e["total_tokens"]
                for e in events

                if e["endpoint"] == "embedding"
                and e["total_tokens"] is not None
            ),

            "unknown_usage_attempts": sum(
                e["total_tokens"] is None
                for e in events
            )
        }

class ResilientFinancialResearchApplication(
    FinancialResearchApplication
):

    def __init__(self, root, provider_factory, wait=sleep):

        super().__init__(root, provider_factory)

        self._retry_wait = wait

        self._companies = frozenset(
            chunk["metadata"]["company"]

            for chunk in self.resources.knowledge_base.corpus
        )

    @staticmethod
    def _classify_error(error):

        known_errors = (
            EvidenceIntegrityError,
            TimeoutError,
            APIConnectionError,
            APIStatusError,
            json.JSONDecodeError,
            GraphRecursionError
        )

        if isinstance(error, known_errors):

            return classify_failure_166(error)

        if isinstance(error, ProviderConfigurationError):

            return (
                "provider_configuration_error",
                "The AI service is not configured correctly.",
                False
            )

        if isinstance(error, (
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            AssertionError
        )):

            # These can represent malformed model data
            # or internal contract violations.
            # Do not assume the model caused every error.

            return (
                "execution_contract_failure",
                "The research result could not be processed safely.",
                False
            )

        return (
            "unexpected_execution_failure",
            "The research workflow could not complete safely.",
            False
        )

    @staticmethod
    def _execution_telemetry(request, transport):

        if request is None:

            gateway_events = []

            gateway_summary = {
                "provider_invocations": 0,
                "successful_invocations": 0,
                "failed_invocations": 0,
                "reported_total_tokens": 0,
                "unknown_usage_invocations": 0,
                "model_seconds": 0
            }

        else:

            gateway_events = request.gateway.telemetry()

            gateway_summary = (
                request.gateway.usage_summary()
            )

        if transport is None:

            attempts = []

            attempt_summary = {
                "total_attempts": 0,
                "logical_provider_calls": 0,
                "successful_attempts": 0,
                "failed_attempts": 0,
                "retries_used": 0,
                "known_llm_tokens": 0,
                "known_embedding_tokens": 0,
                "unknown_usage_attempts": 0
            }

        else:

            attempts = transport.telemetry()

            attempt_summary = transport.usage_summary()

        return {
            "model_events": gateway_events,
            **gateway_summary,
            "api_attempts": attempts,
            **attempt_summary
        }

    @staticmethod
    def _validate_accounting(response, telemetry):

        # Successful completion requires known logical
        # invocation usage and reconciled provider usage.

        events = telemetry["model_events"]

        if any(
            event["total_tokens"] is None
            for event in events
        ):

            raise EvidenceIntegrityError(
                "Incomplete logical invocation accounting"
            )

        llm_tokens = sum(
            event["total_tokens"]

            for event in events
            if event["kind"] == "llm"
        )

        embedding_tokens = sum(
            event["total_tokens"]

            for event in events
            if event["kind"] == "embedding"
        )

        if (
            response["llm_tokens"] != llm_tokens

            or response["embedding_tokens"]
                != embedding_tokens

            or llm_tokens
                != telemetry["known_llm_tokens"]

            or embedding_tokens
                != telemetry["known_embedding_tokens"]

            or telemetry["provider_invocations"]
                != telemetry["logical_provider_calls"]

            or telemetry["total_attempts"]
                != telemetry["logical_provider_calls"]
                    + telemetry["retries_used"]
        ):

            raise EvidenceIntegrityError(
                "Provider and workflow accounting mismatch"
            )

    def _failure_response(
        self, question, company, error, telemetry
    ):

        code, message, retryable = (
            self._classify_error(error)
        )

        return {
            "question": question,
            "company": company,

            "route": None,
            "plan": None,
            "validation_reason": None,
            "source_scope": None,

            "request_status": "failed",

            "answer": None,
            "candidate_answer": None,
            "clarification": None,

            "evidence": [],
            "provenance": [],
            "errors": [],

            "verification_status": "not_completed",
            "final_action": "execution_failed",

            "message": message,

            "failure": {
                "code": code,
                "message": message,
                "retryable": retryable,
                "error_type": type(error).__name__
            },

            "trace": ["execution_failed"],

            # Do not claim completed workflow totals
            # when execution terminated unexpectedly.

            "recovery_rounds": None,
            "revision_rounds": None,

            "routing_tokens": None,
            "llm_tokens": None,
            "embedding_tokens": None,

            "elapsed_seconds": 0,
            "runtime_state": None,

            "execution_telemetry": telemetry
        }

    def ask_detailed(self, question, company):

        started = perf_counter()

        # Invalid caller inputs remain explicit errors,
        # rather than being reported as provider failures.

        if not isinstance(question, str) or not question.strip():

            raise ValueError("Question cannot be empty")

        if (
            not isinstance(company, str)
            or company not in self._companies
        ):

            raise ValueError("Unsupported company")

        question = question.strip()

        request = None
        transport = None

        try:

            provider = self._provider_factory()

            transport = RequestRetryProvider(
                provider,
                wait=self._retry_wait
            )

            request = self.resources.create_request(
                transport
            )

            # Reuse the previously validated execution
            # routes and independent release gate.

            response = request.router.preflight_ask(
                question,
                company,

                lambda q, c: self._dispatch(
                    q, c, request
                )
            )

            response = self._authorize(
                response, request
            )

            telemetry = self._execution_telemetry(
                request, transport
            )

            self._validate_accounting(
                response, telemetry
            )

            response["request_status"] = "completed"
            response["execution_telemetry"] = telemetry

        except Exception as error:

            telemetry = self._execution_telemetry(
                request, transport
            )

            response = self._failure_response(
                question,
                company,
                error,
                telemetry
            )

        response["elapsed_seconds"] = (
            perf_counter() - started
        )

        return response

    @staticmethod
    def public_response(response):

        public = (
            FinancialResearchApplication.public_response(
                response
            )
        )

        if response["request_status"] == "failed":

            # Expose safe failure metadata only.
            # No exception message or runtime state.

            public["failure_code"] = (
                response["failure"]["code"]
            )

            public["retryable"] = (
                response["failure"]["retryable"]
            )

            public["answer"] = None
            public["evidence"] = []
            public["provenance"] = []

        return public
