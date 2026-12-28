"""Company-isolated retrieval and deterministic comparisons."""

import numpy as np

from app.retrieval.knowledge_access import SourceScope, ScopedKnowledgeAccess
from app.context.scoped_context import ScopedContextService
from app.financial.scoped_financial import ScopedFinancialService, FinancialUnavailable
from app.retrieval.service import EvidenceIntegrityError


class MultiCompanyResearch:

    def __init__(self, resources):

        self.access = ScopedKnowledgeAccess.from_resources(resources)

        self.context = ScopedContextService(
            resources.knowledge_base, self.access
        )

        self.financial = ScopedFinancialService.from_resources(
            resources, self.access
        )

        self.dimensions = resources.knowledge_base.vectors.shape[1]

    @staticmethod
    def _scopes(scopes):

        if (
            not isinstance(scopes, (list, tuple))
            or not 2 <= len(scopes) <= 4
            or not all(isinstance(s, SourceScope) for s in scopes)
            or len({s.company for s in scopes}) != len(scopes)
        ):
            raise ValueError("Require 2–4 distinct explicit company scopes")

        return tuple(scopes)

    def retrieve(self, question, scopes, gateway, *, k=5):

        scopes = self._scopes(scopes)

        if (
            not isinstance(question, str)
            or not question.strip()
            or type(k) is not int
            or not 1 <= k <= 10
        ):
            raise ValueError("Invalid comparison query or retrieval budget")

        question = question.strip()

        # Resolve all source restrictions before provider execution.

        prepared = []

        for scope in scopes:

            exact = scope.allowed_pdf_pages is not None

            chunks = self.access.select_pages(scope) if exact else None

            eligible = (
                bool(chunks) if exact
                else bool(self.access.inventory(scope))
            )

            prepared.append((scope, exact, chunks, eligible))

        # Embed the shared question once, not once per company.

        vector, tokens = None, 0

        if any(
            eligible and not exact
            for _, exact, _, eligible in prepared
        ):

            vectors, tokens = gateway.embed(
                [question], stage="retrieval"
            )

            if (
                not isinstance(vectors, np.ndarray)
                or vectors.dtype != np.float32
                or vectors.shape != (1, self.dimensions)
                or not np.isfinite(vectors).all()
                or isinstance(tokens, (bool, np.bool_))
                or not isinstance(tokens, (int, np.integer))
                or tokens < 0
            ):
                raise EvidenceIntegrityError(
                    "Invalid comparison embedding response"
                )

            vector = vectors[0].copy()
            norm = np.linalg.norm(vector)

            if not np.isfinite(norm) or norm <= 0:
                raise EvidenceIntegrityError(
                    "Invalid comparison embedding norm"
                )

            vector /= norm

        sections = []

        for i, (scope, exact, chunks, eligible) in enumerate(prepared, 1):

            if eligible and not exact:

                chunks = self.access.retrieve(
                    question, vector, scope, k=k
                )

            chunks = chunks or []

            if any(
                c["metadata"]["company"] != scope.company
                for c in chunks
            ):
                raise EvidenceIntegrityError("Cross-company evidence")

            sections.append({

                "company": scope.company,

                "citation_namespace": f"C{i}",

                "status": (
                    "evidence_available" if chunks
                    else "evidence_unavailable"
                ),

                "anchors": chunks,

                # Preserve local citations within each company section.

                "context": self.context.build(
                    question, chunks, scope,
                    max_chars=20000,
                    max_evidence=20,
                    max_added=2
                ) if chunks else None
            })

        return {

            "sections": sections,

            "embedding_tokens": int(tokens),

            "all_companies_have_evidence": all(
                s["anchors"] for s in sections
            ),

            "public_authorized": False
        }

    def compare_financial(
        self, scopes, *,
        operation, metric, basis, periods,
        output_unit=None
    ):

        scopes = self._scopes(scopes)

        # Normalize all companies to a common financial unit.

        if operation == "lookup" and output_unit is None:

            output_unit = (
                "INR_per_share" if metric == "eps"
                else "INR_crore"
            )

        sections = []

        for i, scope in enumerate(scopes, 1):

            try:

                result = self.financial.execute(
                    scope,
                    operation=operation,
                    metric=metric,
                    basis=basis,
                    periods=periods,
                    output_unit=output_unit
                )

            except FinancialUnavailable:

                result = None

            if result is not None and (

                result["company"] != scope.company

                or result["metric"] != metric

                or result["operation"] != operation

                or result["accounting_basis"] != basis

                or result["periods"] != list(periods)

                or result["unit"] != (
                    output_unit if operation == "lookup" else "%"
                )

                or result["public_authorized"] is not False

            ):
                raise EvidenceIntegrityError(
                    "Incompatible comparison result"
                )

            sections.append({

                "company": scope.company,

                "citation_namespace": f"C{i}",

                "status": (
                    "calculated" if result is not None
                    else "financial_record_unavailable"
                ),

                "result": result
            })

        available = sum(
            s["result"] is not None for s in sections
        )

        return {

            "sections": sections,

            "status": (
                "complete" if available == len(scopes)
                else "partial" if available
                else "unavailable"
            ),

            "comparison_ready": available == len(scopes),

            "public_authorized": False
        }
