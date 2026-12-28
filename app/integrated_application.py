"""Opt-in scoped research integration with the original release gate."""

from copy import deepcopy
from decimal import Decimal, Context, localcontext
from types import SimpleNamespace
import re
import numpy as np

from app.cached_application import CachedResilientFinancialResearchApplication
from app.application import page_clarification_176
from app.retrieval.knowledge_access import SourceScope
from app.retrieval.multi_company import MultiCompanyResearch
from app.retrieval.service import EvidenceIntegrityError
from app.financial.scoped_financial import FinancialUnavailable
from app.financial.service import financial_key_167, calculate_financial_167
from app.verification.service import VerificationService
from app.orchestration.routing import FROZEN_COMPANY_ALIASES


class IntegratedResearchApplication(
    CachedResilientFinancialResearchApplication
):

    def __init__(self, *args, **kwargs):

        super().__init__(*args, **kwargs)

        self.research = MultiCompanyResearch(self.resources)

    @staticmethod
    def _source_scope(scope):

        types = (
            [scope["explicit_source"]]
            if scope.get("explicit_source")
            else scope["document_types"]
        )

        return SourceScope(

            scope["company"],

            document_types=tuple(
                "rating_update" if t == "rating" else t
                for t in types
            ),

            source_sha256=scope.get("source_sha256"),

            allowed_pdf_pages=scope.get("allowed_pdf_pages")
        )

    def _prepare_evidence(self, question, scope, chunks):

        if not chunks:
            return []

        prepared = self.research.context.build(

            question,
            chunks,
            self._source_scope(scope),

            max_chars=20000,
            max_evidence=20,
            max_added=2
        )

        if (
            not isinstance(prepared, dict)
            or not isinstance(prepared.get("evidence"), list)
        ):
            raise EvidenceIntegrityError(
                "Unexpected scoped context contract"
            )

        evidence = self.resources.retrieval.filter_evidence(
            prepared["evidence"], scope
        )

        if not {

            c["chunk_id"] for c in chunks

        } <= {

            c["chunk_id"] for c in evidence

        }:
            raise EvidenceIntegrityError(
                "Mandatory evidence removed"
            )

        # Assign initial graph citations before model execution.

        return [

            {**deepcopy(c), "evidence_id": f"E{i}"}

            for i, c in enumerate(evidence, 1)
        ]

    def _hybrid_evidence(self, question, scope, vector):

        candidates = self.research.access.retrieve(

            question,
            vector,
            self._source_scope(scope),

            k=20
        )

        # Preserve the existing accounting-basis ranking policy.

        chunks = self.resources.retrieval.filter_evidence(
            candidates, scope
        )[:5]

        return self._prepare_evidence(question, scope, chunks)

    def _run_hybrid(self, question, company, scope, request):

        vectors, tokens = request.gateway.embed(
            [question], stage="retrieval"
        )

        vector = vectors[0].copy()

        norm = np.linalg.norm(vector)

        if not np.isfinite(norm) or norm <= 0:
            raise EvidenceIntegrityError("Invalid query vector")

        vector /= norm

        evidence = self._hybrid_evidence(
            question, scope, vector
        )

        state = self._initial_state(
            question, company, scope, evidence, tokens
        )

        return request.workflow.invoke(state)

    def _execute_exact(self, question, company, scope, request):

        chunks = self.research.access.select_pages(
            self._source_scope(scope)
        )

        if (
            not chunks
            or len(chunks) > 20
            or sum(len(c["text"]) for c in chunks) > 20000
        ):
            return page_clarification_176(

                question,
                company,

                "Authorized page evidence unavailable or exceeds context budget."
            )

        evidence = self._prepare_evidence(
            question, scope, chunks
        )

        if {

            c["chunk_id"] for c in evidence

        } != {

            c["chunk_id"] for c in chunks

        }:
            raise EvidenceIntegrityError(
                "Exact-page evidence inventory changed"
            )

        state = self._initial_state(

            question, company, scope,

            evidence,

            0,

            exact=True
        )

        final = request.workflow.invoke(state)

        return self._assemble_response(

            question,
            company,
            "hybrid",
            None,
            "Verified exact-page execution",
            scope,
            self._hybrid_output(final, exact=True),
            final["final_action"],
            final["trace"],
            0,

            runtime_state=final
        )

    def _authorize(self, response, request):

        # Additional scoped validation before the original gate.

        if response["final_action"] in self.RELEASE_ACTIONS:

            scope = self._source_scope(response["source_scope"])

            allowed = set(self.research.access.inventory(scope))

            if any(
                c["chunk_id"] not in allowed
                for c in response["evidence"]
            ):
                raise EvidenceIntegrityError(
                    "Scoped release evidence mismatch"
                )

            if response["route"] == "structured":

                plan = response["plan"]

                try:

                    result = self.research.financial.execute(

                        scope,

                        operation=plan["operation"],

                        metric=plan["metric"].casefold(),

                        basis=(
                            plan.get("accounting_basis")
                            or "consolidated"
                        ),

                        periods=plan["periods"]
                    )

                except (FinancialUnavailable, ValueError) as exc:

                    raise EvidenceIntegrityError(
                        "Scoped financial verification failed"
                    ) from exc

                records = [

                    {**r, "value": str(r["value"])}

                    for r in result["provenance"]
                ]

                if records != response["provenance"]:

                    raise EvidenceIntegrityError(
                        "Scoped financial provenance mismatch"
                    )

        return super()._authorize(response, request)

    def ask_comparison(self, question, companies):

        if not isinstance(question, str) or not question.strip():
            raise ValueError("Question cannot be empty")

        if (

            not isinstance(companies, (list, tuple))

            or any(
                not isinstance(c, str) or c not in self._companies
                for c in companies
            )
        ):
            raise ValueError("Unsupported company")

        scopes = self.research._scopes([
            SourceScope(c) for c in companies
        ])

        aliases = [

            alias

            for issuer, names in FROZEN_COMPANY_ALIASES.items()

            for alias in (issuer, *names)
        ]

        if any(

            re.search(r"\b" + re.escape(alias) + r"\b", question, re.I)

            for alias in aliases

        ):
            raise ValueError(
                "Use a company-neutral question with explicit companies"
            )

        sections = [

            {
                "company": s.company,
                "citation_namespace": f"C{i}",
                "response": self.ask(question, s.company)
            }

            for i, s in enumerate(scopes, 1)
        ]

        supported = sum(
            s["response"]["answer"] is not None
            for s in sections
        )

        complete = all(

            s["response"]["final_action"] == "return_answer"

            for s in sections
        )

        return {

            "status": (
                "complete" if complete
                else "partial" if supported
                else "unavailable"
            ),

            "sections": sections
        }

    def ask_financial_comparison(
        self,
        scopes,
        *,
        operation,
        metric,
        basis,
        periods,
        output_unit=None
    ):

        scopes = self.research._scopes(scopes)

        if any(s.company not in self._companies for s in scopes):
            raise ValueError("Unsupported company")

        result = self.research.compare_financial(

            scopes,

            operation=operation,
            metric=metric,
            basis=basis,
            periods=periods,
            output_unit=output_unit
        )

        verifier = VerificationService(

            None,

            self.resources.prompts,

            self.resources.knowledge_base.trusted_chunk_hashes
        )

        sections = []

        for scope, section in zip(scopes, result["sections"]):

            item = section["result"]

            public = None

            if item is not None:

                allowed = set(
                    self.research.access.inventory(scope)
                )

                if any(

                    c["chunk_id"] not in allowed

                    for c in item["evidence"]

                ):
                    raise EvidenceIntegrityError(
                        "Financial comparison evidence mismatch"
                    )

                for record in item["provenance"]:

                    trusted = self.resources.financial.lookup_record(
                        *financial_key_167(record)
                    )

                    if trusted != record:
                        raise EvidenceIntegrityError(
                            "Financial comparison provenance mismatch"
                        )

                with localcontext(Context(prec=28)):

                    expected = calculate_financial_167(
                        operation,
                        item["normalized_operands"]
                    )

                    if Decimal(item["value"]) != expected:

                        raise EvidenceIntegrityError(
                            "Financial comparison calculation mismatch"
                        )

                period_text = " compared with ".join(periods)

                label = (
                    f"{scope.company}: "
                    f"{basis} {metric.upper()} {operation}"
                )

                claim = (
                    f"{label} for {period_text} was "
                    f"{Decimal(item['value']):,.2f} "
                    f"{item['unit']} (rounded)."
                )

                candidate = {

                    "status": "sufficient",

                    "claims": [

                        {
                            "claim": claim,
                            "citations": item["citations"]
                        }
                    ],

                    "missing": []
                }

                legacy = {

                    "company": scope.company,

                    "document_types": [],

                    "accounting_basis": None,

                    "explicit_source": None
                }

                response = self._assemble_response(

                    f"{metric} {operation} for {period_text}",

                    scope.company,

                    "structured",

                    {
                        "metric": metric,
                        "operation": operation,
                        "periods": list(periods),
                        "accounting_basis": basis
                    },

                    "Explicit verified financial comparison",

                    legacy,

                    {
                        "answer": candidate,
                        "evidence": item["evidence"],
                        "provenance": item["provenance"],
                        "verification_status": "deterministic_checks_passed",
                        "errors": []
                    },

                    "return_answer",

                    [
                        "scoped_financial_comparison",
                        "deterministic_validation"
                    ],

                    0
                )

                public = self.public_response(

                    super()._authorize(

                        response,

                        SimpleNamespace(verifier=verifier)
                    )
                )

            sections.append({

                "company": scope.company,

                "citation_namespace": section["citation_namespace"],

                "status": section["status"],

                "response": public
            })

        return {

            "status": result["status"],

            "comparison_ready": result["comparison_ready"],

            "sections": sections
        }
