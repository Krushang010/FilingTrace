"""Validated System V2 structured financial service."""

from copy import deepcopy
from decimal import Decimal

import hashlib
import json
import re

from app.retrieval.service import EvidenceIntegrityError
from app.storage.frozen_data import (
    evidence_hash as evidence_hash_164
)

def financial_key_167(record):

    return (
        record["company"],
        record["accounting_basis"].casefold(),
        record["metric"].casefold(),
        record["period"]
    )

def record_hash_167(record):

    return hashlib.sha256(
        json.dumps(
            record, sort_keys=True,
            ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    ).hexdigest()

def calculate_growth(current, previous):
    current = Decimal(current)
    previous = Decimal(previous)

    if previous <= 0:
        raise ValueError("Growth requires a positive base value")

    return (current - previous) / previous * 100

def validate_answer(answer, evidence):
    errors = []
    evidence_ids = {c["evidence_id"] for c in evidence}

    if not isinstance(answer, dict) or set(answer) != {
        "status", "claims", "missing"
    }:
        return ["Invalid answer structure"]

    status = answer["status"]
    claims = answer["claims"]
    missing = answer["missing"]

    if status not in {"sufficient", "partial", "insufficient"}:
        errors.append("Invalid status")

    if not isinstance(claims, list) or not isinstance(missing, list):
        return errors + ["Invalid field types"]

    if status == "sufficient" and (missing or not claims):
        errors.append("Inconsistent sufficient status")

    if status == "partial" and (not claims or not missing):
        errors.append("Inconsistent partial status")

    if status == "insufficient" and not missing:
        errors.append("Missing uncertainty explanation")

    for i, item in enumerate(claims, 1):
        if not isinstance(item, dict) or set(item) != {"claim", "citations"}:
            errors.append(f"Claim {i}: Invalid structure")
            continue

        claim, citations = item["claim"], item["citations"]

        if not isinstance(claim, str) or not claim.strip():
            errors.append(f"Claim {i}: Invalid claim")
        elif re.search(r"\[E\d+\]", claim):
            errors.append(f"Claim {i}: Inline citation duplication")

        if not isinstance(citations, list) or not citations or not all(
            isinstance(eid, str) and eid in evidence_ids for eid in citations
        ):
            errors.append(f"Claim {i}: Invalid citations")

    return errors

def calculate_financial_167(operation, values):

    values = [Decimal(str(v)) for v in values]

    if not all(v.is_finite() for v in values):
        raise ValueError("Non-finite financial value")

    if operation == "lookup":
        return values[0]

    current, denominator = values

    if denominator <= 0:
        raise ValueError("Non-positive comparison denominator")

    if operation == "growth":
        return (current - denominator) / denominator * 100

    if operation == "margin":
        return current / denominator * 100

    raise ValueError("Unsupported financial operation")

def build_special_response_v2(state):

    route = state["effective_route"]

    response = {
        "route": route,
        "answer": None,
        "clarification": None,
        "evidence": [],
        "provenance": [],
        "errors": [],
        "verification_status": "review_required"
    }

    if route == "clarify":
        response.update({
            "clarification": state["clarification"],
            "verification_status": "not_applicable"
        })
        return response

    if route != "structured":
        raise ValueError("Unsupported special route")

    if "structured_result" not in state:
        response["errors"].append(
            state.get("status", "Structured result unavailable")
        )
        return response

    try:
        result = state["structured_result"]

        metric = result["metric"].upper()
        operation = result["operation"]
        periods = result["periods"]
        provenance = result["provenance"]

        values = [
            Decimal(str(r["value"])) for r in provenance
        ]

        value = Decimal(str(result["value"]))
        unit = result["unit"]

        evidence = [
            {**chunk, "evidence_id": f"E{i}"}
            for i, chunk in enumerate(
                state["retrieved_chunks"], 1
            )
        ]

        evidence_map = {
            c["chunk_id"]: c["evidence_id"]
            for c in evidence
        }

        citations = list(dict.fromkeys(
            evidence_map[r["chunk_id"]]
            for r in provenance
        ))

        # Recheck calculation independently

        if operation == "lookup":

            expected = values[0]
            expected_unit = provenance[0]["unit"]

            unit_labels = {
                "INR Cr": "crore",
                "INR/share": "per share"
            }

            if unit not in unit_labels:
                raise ValueError(f"Unsupported unit: {unit}")

            claim = (
                f"Consolidated {metric} for {periods[0]} "
                f"was ₹{value:,.2f} {unit_labels[unit]}."
            )

        elif operation == "growth":

            expected = calculate_growth(values[0], values[1])
            expected_unit = "%"

            claim = (
                f"Consolidated {metric} changed by "
                f"{value:.2f}% in {periods[0]} "
                f"compared with {periods[1]}."
            )

        elif operation == "margin":

            if values[1] <= 0:
                raise ValueError("Invalid revenue denominator")

            expected = values[0] / values[1] * 100
            expected_unit = "%"

            claim = (
                f"Consolidated {metric} margin for {periods[0]} "
                f"was {value:.2f}%, calculated using "
                f"{metric} of ₹{values[0]:,.2f} crore "
                f"and revenue of ₹{values[1]:,.2f} crore."
            )

        else:
            raise ValueError("Unsupported financial operation")

        if abs(value - expected) > Decimal("0.000001"):
            raise ValueError("Calculation verification failed")

        if unit != expected_unit:
            raise ValueError("Financial unit mismatch")

        answer = {
            "status": "sufficient",
            "claims": [{
                "claim": claim,
                "citations": citations
            }],
            "missing": []
        }

        errors = validate_answer(answer, evidence)

        response.update({
            "answer": answer,
            "evidence": evidence,
            "provenance": provenance,
            "errors": errors,
            "verification_status": (
                "deterministic_checks_passed"
                if not errors else "review_required"
            )
        })

    except (ValueError, KeyError, ArithmeticError, IndexError, TypeError) as e:
        response["errors"].append(str(e))

    return response

original_special_167 = build_special_response_v2

class FinancialService:
    """Deterministic financial execution over a validated knowledge base."""

    def __init__(self, knowledge_base):

        self._registry = deepcopy(
            knowledge_base.financial_registry
        )

        self._trusted_records = {
            key: record_hash_167(record)
            for key, record in self._registry.items()
        }

        self._trusted_hashes = dict(
            knowledge_base.trusted_chunk_hashes
        )

        # Retain only chunks required by structured records.
        # The complete corpus remains in the retrieval layer.

        required_ids = list(dict.fromkeys(
            record["chunk_id"]
            for record in self._registry.values()
        ))

        self._corpus = [
            deepcopy(
                knowledge_base.corpus[
                    knowledge_base.index_by_id[chunk_id]
                ]
            )
            for chunk_id in required_ids
        ]

        self._index = {
            chunk["chunk_id"]: i
            for i, chunk in enumerate(self._corpus)
        }

        if len(self._index) != len(required_ids):

            raise EvidenceIntegrityError(
                "Financial evidence identity mismatch"
            )

        for key, record in self._registry.items():

            if financial_key_167(record) != key:

                raise EvidenceIntegrityError(
                    "Invalid financial registry identity"
                )

            chunk = self._corpus[
                self._index[record["chunk_id"]]
            ]

            if chunk["metadata"]["company"] != record["company"]:

                raise EvidenceIntegrityError(
                    "Financial record issuer mismatch"
                )

        self.validate_evidence([
            {**chunk, "evidence_id": f"E{i}"}
            for i, chunk in enumerate(self._corpus, 1)
        ])

    def diagnostics(self):

        return {
            "financial_records": len(self._registry),
            "supporting_chunks": len(self._corpus),
            "trusted_chunk_hashes": len(self._trusted_hashes),
            "supported_operations": [
                "lookup", "growth", "margin"
            ],
            "deterministic_execution": True
        }

    def lookup_record(self, company, basis, metric, period):
        key = (company, basis, metric, period)
        if key not in self._registry:
            raise KeyError('Financial record unavailable')
        record = self._registry[key]
        if record_hash_167(record) != self._trusted_records[key]:
            raise EvidenceIntegrityError('Structured record altered')
        if financial_key_167(record) != key:
            raise EvidenceIntegrityError('Financial identity mismatch')
        return deepcopy(record)

    def validate_evidence(self, evidence):
        seen_chunks, seen_citations = (set(), set())
        for chunk in evidence:
            chunk_id = chunk.get('chunk_id')
            evidence_id = chunk.get('evidence_id')
            if chunk_id not in self._trusted_hashes:
                raise EvidenceIntegrityError('Unknown chunk identity')
            if not evidence_id or evidence_id in seen_citations:
                raise EvidenceIntegrityError('Invalid or duplicate evidence ID')
            if chunk_id in seen_chunks:
                raise EvidenceIntegrityError('Duplicate chunk identity')
            if evidence_hash_164(chunk) != self._trusted_hashes[chunk_id]:
                raise EvidenceIntegrityError('Evidence content or metadata altered')
            seen_chunks.add(chunk_id)
            seen_citations.add(evidence_id)

    def execute(self, state):
        plan = state['plan']
        company = state['company']
        metric = plan['metric'].casefold()
        basis = plan.get('accounting_basis') or 'consolidated'
        periods = plan['periods']
        operation = plan['operation']
        path = state['path'] + ['execute_structured']
        try:
            records = [self.lookup_record(company, basis, metric, period) for period in periods]
            if operation == 'margin':
                records.append(self.lookup_record(company, basis, 'revenue', periods[0]))
            units = {r['unit'] for r in records}
            if len(units) != 1:
                raise ValueError('Incompatible financial units')
            value = calculate_financial_167(operation, [r['value'] for r in records])
        except (ValueError, KeyError):
            return {'evidence_status': 'calculation_unavailable', 'status': 'calculation_unavailable', 'path': path}
        chunks = [deepcopy(self._corpus[self._index[cid]]) for cid in dict.fromkeys((r['chunk_id'] for r in records))]
        self.validate_evidence([{**chunk, 'evidence_id': f'E{i}'} for i, chunk in enumerate(chunks, 1)])
        return {'structured_result': {'metric': metric, 'operation': operation, 'periods': periods, 'value': str(value), 'unit': records[0]['unit'] if operation == 'lookup' else '%', 'provenance': [{**record, 'value': str(record['value'])} for record in records]}, 'retrieved_chunks': chunks, 'evidence_status': 'sufficient', 'status': 'structured_result_ready', 'path': path}

    def build_response(self, state):
        if state['effective_route'] == 'structured' and 'structured_result' in state:
            for record in state['structured_result']['provenance']:
                trusted = self.lookup_record(*financial_key_167(record))
                trusted['value'] = str(trusted['value'])
                if record != trusted:
                    raise EvidenceIntegrityError('Calculation provenance altered')
                if record['company'] != state['company']:
                    raise EvidenceIntegrityError('Issuer mismatch')
            self.validate_evidence([{**chunk, 'evidence_id': f'E{i}'} for i, chunk in enumerate(state['retrieved_chunks'], 1)])
        return original_special_167(state)
