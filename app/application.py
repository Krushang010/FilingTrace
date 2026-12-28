"""System V2 application execution and answer authorization."""

from copy import deepcopy
from time import perf_counter

import re
import numpy as np

from app.bootstrap import ApplicationResources

from app.retrieval.service import (
    EvidenceIntegrityError,
    build_source_scope
)

from app.financial.service import validate_answer

def resolve_page_scope(question, company, page_registry):
    if not isinstance(question, str):
        return {'status': 'unrestricted'}
    if not re.search('\\b(?:pages?|slides?)\\b', question, re.IGNORECASE):
        return {'status': 'unrestricted'}
    match = re.fullmatch('\\s*using\\s+(?:only|solely)\\s+(physical\\s+pdf\\s+page|slide)\\s+(\\d+)\\s+of\\s+(?:the\\s+)?([^,]+),\\s*(.+)', question, flags=re.IGNORECASE | re.DOTALL)
    if not match:
        return {'status': 'clarify', 'reason': 'Unsupported or ambiguous page restriction.'}
    locator, number, document, remaining = match.groups()
    if re.search('\\b(?:pages?|slides?)\\b', remaining, re.IGNORECASE):
        return {'status': 'clarify', 'reason': 'Multiple page references require clarification.'}
    locator = re.sub('\\s+', ' ', locator).casefold()
    document = re.sub('\\s+', ' ', document).strip().casefold()
    number = int(number)
    matches = [record for record in page_registry if record['company'] == company and document in record['aliases']]
    if len(matches) != 1:
        return {'status': 'clarify', 'reason': 'Requested document cannot be uniquely verified.'}
    record = matches[0]
    if locator == 'slide':
        physical_page = record['printed_to_physical'].get(number)
    else:
        physical_page = number
    if physical_page not in record['verified_physical_pages']:
        return {'status': 'clarify', 'reason': 'Requested page mapping has not been verified.'}
    scope = build_source_scope(question, company)
    scope['document_types'] = sorted(scope['document_types'])
    if record['document_type'] not in scope['document_types']:
        return {'status': 'clarify', 'reason': 'Conflicting document restrictions.'}
    scope.update({'document_types': [record['document_type']], 'source_sha256': record['source_sha256'], 'allowed_pdf_pages': [physical_page]})
    return {'status': 'exact', 'scope': scope}

def page_clarification_176(question, company, reason):

    return {
        "question": question,
        "company": company,
        "route": "clarify",
        "plan": None,
        "validation_reason": reason,
        "source_scope": None,
        "answer": None,
        "candidate_answer": None,
        "clarification": reason,
        "evidence": [],
        "provenance": [],
        "verification_status": "not_applicable",
        "errors": [],
        "final_action": "clarification_response",
        "trace": [
            "page_scope_resolution",
            "clarification_response"
        ],
        "recovery_rounds": 0,
        "revision_rounds": 0,
        "routing_tokens": 0,
        "llm_tokens": 0,
        "embedding_tokens": 0,
        "elapsed_seconds": 0,
        "runtime_state": None,
        "request_status": "completed"
    }

class FinancialResearchApplication:

    RELEASE_ACTIONS = frozenset({
        "return_answer",
        "return_partial_answer"
    })

    def __init__(self, root, provider_factory):

        if not callable(provider_factory):

            raise ValueError(
                "A provider factory is required"
            )

        self.resources = ApplicationResources(root)
        self._provider_factory = provider_factory

    @staticmethod
    def _scope(question, company):

        scope = build_source_scope(question, company)

        scope["document_types"] = sorted(
            scope["document_types"]
        )

        return scope

    @staticmethod
    def _initial_state(
        question, company, scope,
        evidence, embedding_tokens, exact=False
    ):

        return {
            "question": question,
            "company": company,
            "route": "hybrid",
            "scope": deepcopy(scope),

            "evidence": deepcopy(evidence),

            "initial_ids": [
                c["chunk_id"] for c in evidence
            ],

            "requirements": None,
            "coverage": None,
            "coverage_details": [],
            "result": None,

            "recovery_rounds": 0,
            "revision_rounds": 0,

            "recovery_allowed": not exact,

            "llm_tokens": 0,
            "embedding_tokens": embedding_tokens,

            "trace": (
                [
                    "verified_page_resolution",
                    "direct_page_retrieval",
                    "context_preparation"
                ]
                if exact else [
                    "query_embedding",
                    "scoped_retrieval",
                    "context_preparation"
                ]
            )
        }

    def _run_hybrid(self, question, company, scope, request):

        vectors, tokens = request.gateway.embed(
            [question],
            stage="retrieval"
        )

        vector = vectors[0].copy()
        vector /= np.linalg.norm(vector)

        chunks = self.resources.retrieval.retrieve(
            question,
            vector,
            scope,
            k=5
        )

        evidence, context = (
            self.resources.context.build_live_context(
                question, chunks
            )
        )

        state = self._initial_state(
            question, company, scope,
            evidence, tokens
        )

        started = perf_counter()

        final = request.workflow.invoke(state)

        final["elapsed_seconds"] = (
            perf_counter() - started
        )

        return final

    def _authorize(self, response, request):

        # Independently enforce the final release decision.
        # A candidate's existence does not authorize release.

        action = response["final_action"]
        route = response["route"]
        candidate = response.get("candidate_answer")

        if action not in self.RELEASE_ACTIONS:

            response["answer"] = None

            return response

        required_verification = (
            "deterministic_checks_passed"
            if route == "structured"
            else "checks_passed"
        )

        if (
            route not in {"structured", "hybrid"}
            or response["verification_status"]
                != required_verification
            or response.get("errors")
            or not isinstance(candidate, dict)
        ):

            raise EvidenceIntegrityError(
                "Answer release authorization failed"
            )

        evidence = response["evidence"]
        scope = response["source_scope"]

        if scope["company"] != response["company"]:

            raise EvidenceIntegrityError(
                "Release company scope mismatch"
            )

        request.verifier.validate_evidence(evidence)

        allowed = self.resources.retrieval.filter_evidence(
            evidence, scope
        )

        if {
            c["chunk_id"] for c in allowed
        } != {
            c["chunk_id"] for c in evidence
        }:

            raise EvidenceIntegrityError(
                "Unauthorized release evidence"
            )

        if validate_answer(candidate, evidence):

            raise EvidenceIntegrityError(
                "Invalid final answer or citations"
            )

        expected_status = (
            "sufficient"
            if action == "return_answer"
            else "partial"
        )

        if candidate["status"] != expected_status:

            raise EvidenceIntegrityError(
                "Release status mismatch"
            )

        response["answer"] = deepcopy(candidate)

        return response

    def _assemble_response(
        self, question, company, route,
        plan, reason, scope, output,
        action, trace, routing_tokens,
        runtime_state=None
    ):

        runtime = runtime_state or {}

        return {
            "question": question,
            "company": company,
            "route": route,

            "plan": deepcopy(plan),
            "validation_reason": reason,
            "source_scope": deepcopy(scope),

            "answer": None,

            "candidate_answer": deepcopy(
                output.get("answer")
            ),

            "clarification": output.get("clarification"),

            "evidence": deepcopy(
                output.get("evidence", [])
            ),

            "provenance": deepcopy(
                output.get("provenance", [])
            ),

            "verification_status":
                output["verification_status"],

            "errors": deepcopy(
                output.get("errors", [])
            ),

            "final_action": action,
            "trace": list(trace),

            "recovery_rounds":
                runtime.get("recovery_rounds", 0),

            "revision_rounds":
                runtime.get("revision_rounds", 0),

            "routing_tokens": routing_tokens,

            "llm_tokens": (
                routing_tokens
                + runtime.get("llm_tokens", 0)
            ),

            "embedding_tokens":
                runtime.get("embedding_tokens", 0),

            "elapsed_seconds": 0,
            "runtime_state": deepcopy(runtime_state),
            "request_status": "completed"
        }

    def _hybrid_output(self, final, exact=False):

        output = {
            **deepcopy(final["output"]),
            "evidence": deepcopy(final["evidence"]),
            "clarification": None,
            "provenance": []
        }

        # Preserve the original exact-page provenance
        # contract. Ordinary hybrid provenance remains
        # available through the evidence metadata.

        if exact:

            output["provenance"] = [
                {
                    "evidence_id": c["evidence_id"],
                    "chunk_id": c["chunk_id"],
                    "metadata": deepcopy(c["metadata"])
                }

                for c in final["evidence"]
            ]

        return output

    def _execute_exact(
        self, question, company, scope, request
    ):

        chunks = (
            self.resources.retrieval.select_exact_page(
                scope
            )
        )

        if not chunks:

            return page_clarification_176(
                question,
                company,
                "No authorized page evidence available."
            )

        # Preserve the selected V2 exact-page budget.
        # Never silently truncate the authorized page.

        if (
            len(chunks) > 20
            or sum(len(c["text"]) for c in chunks) > 20000
        ):

            return page_clarification_176(
                question,
                company,
                "Authorized page exceeds current context budget."
            )

        evidence = [
            {
                **deepcopy(chunk),
                "evidence_id": f"E{i}"
            }

            for i, chunk in enumerate(chunks, 1)
        ]

        state = self._initial_state(
            question,
            company,
            scope,
            evidence,
            embedding_tokens=0,
            exact=True
        )

        started = perf_counter()

        final = request.workflow.invoke(state)

        final["elapsed_seconds"] = (
            perf_counter() - started
        )

        output = self._hybrid_output(
            final, exact=True
        )

        return self._assemble_response(
            question=question,
            company=company,
            route="hybrid",
            plan=None,
            reason="Verified exact-page execution",
            scope=scope,
            output=output,
            action=final["final_action"],
            trace=final["trace"],
            routing_tokens=0,
            runtime_state=final
        )

    def _execute_normal(self, question, company, request):

        scope = self._scope(question, company)

        plans, routing_tokens = (
            request.router.generate_plans({
                "Q001": {
                    "question": question,
                    "company": company
                }
            })
        )

        state = {
            "question_id": "Q001",
            "question": question,
            "company": company,
            "plan": plans["Q001"],
            "path": ["plan_query"]
        }

        state.update(
            request.router.validate_plan(state)
        )

        route = state["effective_route"]
        trace = list(state["path"])
        runtime_state = None

        if route == "structured":

            state.update(
                self.resources.financial.execute(state)
            )

            chunks = state.get("retrieved_chunks", [])

            allowed = (
                self.resources.retrieval.filter_evidence(
                    chunks, scope
                )
            )

            source_valid = {
                c["chunk_id"] for c in chunks
            } == {
                c["chunk_id"] for c in allowed
            }

            if not source_valid:

                route = "hybrid"

                state["effective_route"] = "hybrid"

                state["validation_reason"] = (
                    "Structured source mismatch; "
                    "fallback to hybrid retrieval"
                )

                trace.append("structured_source_fallback")

            else:

                output = (
                    self.resources.financial.build_response(
                        state
                    )
                )

                trace = state["path"] + [
                    "deterministic_validation"
                ]

                action = (
                    "return_answer"
                    if output["verification_status"]
                        == "deterministic_checks_passed"
                    else "stop_review_required"
                )

        if route == "clarify":

            state.update(
                request.router.execute_clarification(state)
            )

            output = (
                self.resources.financial.build_response(state)
            )

            trace = state["path"]
            action = "clarification_response"

        elif route == "hybrid":

            runtime_state = self._run_hybrid(
                question, company, scope, request
            )

            output = self._hybrid_output(runtime_state)

            trace += runtime_state["trace"]

            action = runtime_state["final_action"]

        return self._assemble_response(
            question=question,
            company=company,
            route=route,
            plan=state["plan"],
            reason=state["validation_reason"],
            scope=scope,
            output=output,
            action=action,
            trace=trace,
            routing_tokens=routing_tokens,
            runtime_state=runtime_state
        )

    def _dispatch(self, question, company, request):

        resolution = resolve_page_scope(
            question,
            company,
            self.resources.page_registry()
        )

        status = resolution["status"]

        if status == "unrestricted":

            # Preserve the original fail-closed handling
            # for common abbreviated page references.

            if re.search(
                r"\b(?:p|pp|pg|pgs)\.\s*\d+",
                question,
                re.IGNORECASE
            ):

                return page_clarification_176(
                    question,
                    company,
                    "Please specify an exact physical PDF page or slide."
                )

            return self._execute_normal(
                question, company, request
            )

        if status == "clarify":

            return page_clarification_176(
                question,
                company,
                resolution["reason"]
            )

        if status != "exact":

            raise EvidenceIntegrityError(
                "Unexpected page resolution status"
            )

        return self._execute_exact(
            question,
            company,
            resolution["scope"],
            request
        )

    def ask_detailed(self, question, company):

        # Trusted internal interface for evaluation.
        # Do not directly expose this response through UI/API.

        started = perf_counter()

        if not isinstance(question, str) or not question.strip():

            raise ValueError("Question cannot be empty")

        question = question.strip()

        provider = self._provider_factory()

        request = self.resources.create_request(provider)

        response = request.router.preflight_ask(
            question,
            company,
            lambda q, c: self._dispatch(q, c, request)
        )

        response = self._authorize(response, request)

        # Successful execution token accounting.
        # Failed-provider attempt accounting is added
        # in the resilience integration experiment.

        events = request.gateway.telemetry()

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
            or response["embedding_tokens"] != embedding_tokens
        ):

            raise EvidenceIntegrityError(
                "Request token accounting mismatch"
            )

        response["request_status"] = "completed"

        response["execution_telemetry"] = {
            "model_events": events,
            **request.gateway.usage_summary()
        }

        response["elapsed_seconds"] = (
            perf_counter() - started
        )

        return response

    @staticmethod
    def public_response(response):

        # Explicit allowlist: never expose internal
        # candidate_answer, runtime_state, raw model
        # errors, prompts, or provider diagnostics.

        public_fields = (
            "question",
            "company",
            "route",
            "request_status",
            "answer",
            "clarification",
            "verification_status",
            "final_action",
            "routing_tokens",
            "llm_tokens",
            "embedding_tokens",
            "elapsed_seconds"
        )

        public = {
            key: deepcopy(response.get(key))
            for key in public_fields
        }

        public["evidence"] = []
        public["provenance"] = []

        if public["answer"] is not None:

            cited_ids = {
                eid

                for claim in public["answer"]["claims"]
                for eid in claim["citations"]
            }

            public["evidence"] = [
                deepcopy(chunk)

                for chunk in response["evidence"]

                if chunk["evidence_id"] in cited_ids
            ]

            cited_chunk_ids = {
                chunk["chunk_id"]
                for chunk in public["evidence"]
            }

            public["provenance"] = [
                deepcopy(record)

                for record in response.get("provenance", [])

                if record.get("chunk_id") in cited_chunk_ids
            ]

        elif response["final_action"] == "stop_review_required":

            public["message"] = (
                "The available evidence could not support "
                "a reliably verified answer."
            )

        elif response.get("message"):

            public["message"] = response["message"]

        return public

    def ask(self, question, company):

        return self.public_response(
            self.ask_detailed(question, company)
        )
