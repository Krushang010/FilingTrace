"""Source-scoped deterministic financial calculations; internal results only."""

from copy import deepcopy
from decimal import Decimal, Context, InvalidOperation, localcontext
import re

from app.financial.service import (
    FinancialService,
    financial_key_167,
    record_hash_167,
    calculate_financial_167,
)

from app.retrieval.knowledge_access import (
    SourceScope,
    ScopedKnowledgeAccess,
)

from app.retrieval.service import EvidenceIntegrityError


# Powers of ten relative to INR.
# Support existing frozen and ingestion unit conventions.

_UNITS = {
    "INR Cr": ("money", 7),
    "INR_crore": ("money", 7),
    "INR_million": ("money", 6),
    "INR_lakh": ("money", 5),
    "INR_thousand": ("money", 3),
    "INR/share": ("per_share", 0),
    "INR_per_share": ("per_share", 0),
}


class FinancialUnavailable(LookupError):
    """Required trusted financial evidence is unavailable."""


def _period(period):

    if not isinstance(period, str):
        raise ValueError("Invalid financial period")

    match = re.fullmatch(
        r"(Q[1-4]|H[12])?FY([0-9]{2})",
        period
    )

    if not match:
        raise ValueError(
            "Require canonical QnFYyy, HnFYyy or FYyy"
        )

    part, year = match.groups()

    return (
        part[0] if part else "FY",
        int(year),
        int(part[1]) if part else 0
    )


def _value(value):

    if isinstance(value, bool) or not isinstance(
        value, (int, float, str, Decimal)
    ):
        raise ValueError("Invalid financial value")

    try:
        decimal_value = Decimal(str(value))

    except InvalidOperation as exc:
        raise ValueError("Invalid financial value") from exc

    if not decimal_value.is_finite():
        raise ValueError("Non-finite financial value")

    return decimal_value


def _convert(value, source, target, metric):

    expected = "per_share" if metric == "eps" else "money"

    if (
        not isinstance(source, str)
        or not isinstance(target, str)
        or source not in _UNITS
        or target not in _UNITS
        or _UNITS[source][0] != expected
        or _UNITS[target][0] != expected
    ):
        raise ValueError(
            "Incompatible or unresolved financial unit"
        )

    decimal_value = _value(value)

    # Exact decimal exponent shift.
    # Do not round the original source value.

    parts = decimal_value.as_tuple()

    return Decimal((
        parts.sign,
        parts.digits,
        parts.exponent
        + _UNITS[source][1]
        - _UNITS[target][1]
    ))


class ScopedFinancialService:
    """Reuse the trusted registry without activation or LLM calls."""

    def __init__(self, kb, access, financial):

        if (
            not isinstance(access, ScopedKnowledgeAccess)
            or not isinstance(financial, FinancialService)
            or access._retrieval._vectors is not kb.vectors
            or access._trusted != kb.trusted_chunk_hashes
            or financial._trusted_hashes != kb.trusted_chunk_hashes
        ):
            raise EvidenceIntegrityError(
                "Financial snapshot binding mismatch"
            )

        self._access = access
        self._financial = financial

        self._hashes = {
            key: record_hash_167(record)
            for key, record in kb.financial_registry.items()
        }

        if self._hashes != financial._trusted_records:
            raise EvidenceIntegrityError(
                "Financial registry binding mismatch"
            )

        self._chunks = {

            cid: deepcopy(kb.corpus[kb.index_by_id[cid]])

            for cid in {
                record["chunk_id"]
                for record in kb.financial_registry.values()
            }
        }

        financial.validate_evidence([

            {**chunk, "evidence_id": f"E{i}"}

            for i, chunk in enumerate(
                self._chunks.values(), 1
            )
        ])

    @classmethod
    def from_resources(cls, resources, access=None):

        return cls(
            resources.knowledge_base,

            access if access is not None
            else ScopedKnowledgeAccess.from_resources(resources),

            resources.financial
        )

    def execute(
        self,
        scope,
        *,
        operation,
        metric,
        basis,
        periods,
        output_unit=None
    ):

        # A. Validate explicit calculation plan.

        if not isinstance(scope, SourceScope):
            raise ValueError("Explicit source scope required")

        if operation not in ("lookup", "growth", "margin"):
            raise ValueError("Unsupported financial operation")

        if metric not in ("revenue", "ebitda", "pat", "eps"):
            raise ValueError("Unsupported financial metric")

        if basis not in ("standalone", "consolidated"):
            raise ValueError("Explicit accounting basis required")

        if (
            not isinstance(periods, (list, tuple))
            or len(periods) != (2 if operation == "growth" else 1)
        ):
            raise ValueError("Invalid number of financial periods")

        periods = tuple(periods)
        parsed = tuple(_period(period) for period in periods)

        if operation == "growth" and (
            parsed[0][0] != parsed[1][0]
            or parsed[0][1:] <= parsed[1][1:]
        ):
            raise ValueError(
                "Growth requires comparable periods in descending order"
            )

        if operation == "margin" and metric not in ("ebitda", "pat"):
            raise ValueError("Unsupported margin numerator")

        if operation != "lookup" and output_unit not in (None, "%"):
            raise ValueError("Ratios must use percent units")

        # B. Resolve canonical trusted financial records.

        keys = [
            (scope.company, basis, metric, period)
            for period in periods
        ]

        if operation == "margin":
            keys.append((
                scope.company,
                basis,
                "revenue",
                periods[0]
            ))

        records = []

        for key in keys:

            if key not in self._hashes:
                raise FinancialUnavailable(
                    "Trusted financial record unavailable"
                )

            try:
                record = self._financial.lookup_record(*key)

            except KeyError as exc:
                raise EvidenceIntegrityError(
                    "Trusted record disappeared"
                ) from exc

            if (
                financial_key_167(record) != key
                or record_hash_167(record) != self._hashes[key]
            ):
                raise EvidenceIntegrityError(
                    "Financial record altered"
                )

            if (
                record.get("status") == "candidate_unverified"
                or record.get("source_fidelity_verified") is False
                or record.get("financial_fact_authorized") is False
                or record.get("activation_ready") is False
            ):
                raise FinancialUnavailable(
                    "Record is not authorized"
                )

            records.append(record)

        # C. Enforce source scope and verify evidence.

        allowed = set(self._access.inventory(scope))

        if any(
            record["chunk_id"] not in allowed
            for record in records
        ):
            raise FinancialUnavailable(
                "Required evidence outside source scope"
            )

        chunk_ids = list(dict.fromkeys(
            record["chunk_id"]
            for record in records
        ))

        evidence = [

            {
                **deepcopy(self._chunks[cid]),
                "evidence_id": f"E{i}"
            }

            for i, cid in enumerate(chunk_ids, 1)
        ]

        self._financial.validate_evidence(evidence)

        # D. Normalize compatible financial units.

        target = (
            records[0]["unit"]

            if output_unit is None or operation != "lookup"

            else output_unit
        )

        values = [

            _convert(
                record["value"],
                record["unit"],
                target,
                record["metric"].casefold()
            )

            for record in records
        ]

        # E. Reuse previously validated financial mathematics.
        # Fixed precision makes execution reproducible.

        with localcontext(Context(prec=28)):

            result = calculate_financial_167(
                operation,
                values
            )

        # F. Return internal result with original provenance.
        # Existing independent public release gate remains mandatory.

        return {
            "status": "calculated_internal",
            "company": scope.company,
            "accounting_basis": basis,
            "metric": metric,
            "operation": operation,
            "periods": list(periods),
            "value": str(result),
            "unit": target if operation == "lookup" else "%",
            "normalized_operand_unit": target,
            "normalized_operands": [str(v) for v in values],
            "provenance": records,
            "evidence": evidence,
            "citations": [
                chunk["evidence_id"]
                for chunk in evidence
            ],
            "public_authorized": False,
        }
