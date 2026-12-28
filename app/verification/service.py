"""System V2 requirement assessment and claim verification."""

from copy import deepcopy

from app.financial.service import validate_answer
from app.context.service import order_evidence
from app.retrieval.service import EvidenceIntegrityError
from app.storage.frozen_data import (
    evidence_hash as evidence_hash_164
)

VERIFIER_FIELDS_168 = ('company', 'source', 'document_type', 'document_period_end', 'page', 'pages', 'section_heading', 'accounting_basis', 'speaker', 'issuer_continuity_verified', 'source_sha256')

normalize = lambda text: " ".join(text.split())

def parse_audit_168(response, expected_ids, verdicts):

    if not isinstance(response, dict) or set(response) != {"results"}:
        raise ValueError("Invalid verification response")

    rows = response["results"]

    if not isinstance(rows, list):
        raise ValueError("Invalid verification records")

    if not all(
        isinstance(row, dict)
        and set(row) == {"id", "verdict", "reason"}
        and row["verdict"] in verdicts
        and isinstance(row["reason"], str)
        and row["reason"].strip()
        for row in rows
    ):
        raise ValueError("Invalid verification record")

    ids = [row["id"] for row in rows]

    if len(ids) != len(expected_ids) or set(ids) != set(expected_ids):
        raise ValueError("Missing or duplicate verification IDs")

    return rows

def verification_evidence_168(chunk):

    return {
        "id": chunk["evidence_id"],
        "text": chunk["text"],
        "metadata": {
            field: chunk["metadata"][field]
            for field in VERIFIER_FIELDS_168
            if field in chunk["metadata"]
            and chunk["metadata"][field] is not None
        }
    }

def build_joint_cases_168(answer, evidence):

    evidence_map = {e["evidence_id"]: e for e in evidence}

    return [
        {
            "id": str(i),
            "claim": claim["claim"],
            "evidence": [
                verification_evidence_168(evidence_map[eid])
                for eid in dict.fromkeys(claim["citations"])
            ]
        }
        for i, claim in enumerate(answer["claims"])
    ]

def individual_cases_168(answer, evidence):

    evidence_map = {e["evidence_id"]: e for e in evidence}
    cases = []

    for claim in answer["claims"]:

        for eid in claim["citations"]:

            chunk = evidence_map[eid]

            cases.append({
                "id": len(cases),
                "claim": claim["claim"],
                "evidence": chunk["text"],
                "metadata": verification_evidence_168(chunk)["metadata"],
                "issuer_continuity_verified":
                    chunk["metadata"].get("issuer_continuity_verified")
            })

    return cases

class VerificationService:

    def __init__(
        self,
        gateway,
        prompt_registry,
        trusted_chunk_hashes
    ):

        self._gateway = gateway
        self._prompts = prompt_registry

        self._trusted_hashes = dict(
            trusted_chunk_hashes
        )

    def _assessment_json(self, prompt, payload):

        return self._gateway.call_json(
            prompt,
            payload,
            stage="requirement_assessment"
        )

    def _verification_json(self, prompt, payload):

        return self._gateway.call_json(
            prompt,
            payload,
            stage="claim_verification"
        )

    def diagnostics(self):

        return {
            "trusted_chunk_hashes":
                len(self._trusted_hashes),

            "verifier_metadata_fields":
                len(VERIFIER_FIELDS_168),

            "individual_verification": True,
            "joint_verification": True,
            "request_scoped_gateway": True
        }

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

    def assess(self, state, *, decomposition_prompt=None, coverage_prompt=None):
        if decomposition_prompt is None:
            decomposition_prompt = self._prompts.get('decomposition_prompt')
        if coverage_prompt is None:
            coverage_prompt = self._prompts.get('coverage_prompt')
        question = state['question']
        requirements = state.get('requirements')
        tokens = 0
        request_id = 'Q001'
        output_contract = f'\n\n    MANDATORY OUTPUT CONTRACT:\n    Return a JSON object with exactly one top-level key:\n    "{request_id}".\n\n    Its value must be a list of result objects.\n    Preserve the supplied request ID exactly.\n    Do not use example IDs or alternative wrapper keys.\n    '
        if requirements is None:
            decomposition, used = self._assessment_json(decomposition_prompt + output_contract, {request_id: question})
            tokens += used
            if request_id not in decomposition:
                raise ValueError(f'Unexpected decomposition response: {decomposition}')
            requirements = decomposition[request_id]
        assert isinstance(requirements, list) and requirements
        assert all((isinstance(r, dict) and isinstance(r.get('requirement'), str) and isinstance(r.get('search_query'), str) for r in requirements)), 'Invalid decomposition structure'
        payload = {request_id: {'question': question, 'requirements': [{'requirement_id': i, **r} for i, r in enumerate(requirements, 1)], 'evidence': state['evidence']}}
        assessments, used = self._assessment_json(coverage_prompt + output_contract, payload)
        tokens += used
        if request_id not in assessments:
            raise ValueError(f'Unexpected coverage response: {assessments}')
        items = sorted(assessments[request_id], key=lambda x: x['requirement_id'])
        assert [a['requirement_id'] for a in items] == list(range(1, len(requirements) + 1))
        evidence_map = {c['evidence_id']: c['text'] for c in state['evidence']}
        statuses, accepted_ids = ([], set())
        for item in items:
            status = item['status']
            support = item['support']
            assert status in {'covered', 'partial', 'missing'}
            valid = bool(support) and all((s['evidence_id'] in evidence_map and bool(s['quote'].strip()) and (normalize(s['quote']) in normalize(evidence_map[s['evidence_id']])) for s in support))
            if status in {'covered', 'partial'} and (not valid):
                status = 'review_required'
            statuses.append(status)
            if status in {'covered', 'partial'}:
                accepted_ids.update((s['evidence_id'] for s in support))
        evidence = [c for c in state['evidence'] if c['chunk_id'] in state['initial_ids'] or c['evidence_id'] in accepted_ids]
        evidence = order_evidence(question, evidence, 'relevance')
        return {'requirements': requirements, 'coverage': statuses, 'coverage_details': items, 'evidence': evidence, 'llm_tokens': state['llm_tokens'] + tokens, 'trace': state['trace'] + ['assess_coverage']}

    def verify(self, answer, evidence, tokens=0):
        metadata_individual_prompt_168 = self._prompts.get('metadata_individual_prompt_168')
        metadata_joint_prompt_168 = self._prompts.get('metadata_joint_prompt_168')
        self.validate_evidence(evidence)
        result = {'answer': answer, 'errors': validate_answer(answer, evidence), 'citation_audit': [], 'joint_audit': [], 'total_tokens': tokens, 'verification_status': 'review_required'}
        if result['errors'] or not answer['claims']:
            return result
        verification_tasks = [('citation_audit', metadata_individual_prompt_168, individual_cases_168(answer, evidence), {'direct', 'contextual', 'unsupported'}), ('joint_audit', metadata_joint_prompt_168, build_joint_cases_168(answer, evidence), {'supported', 'partial', 'unsupported'})]
        try:
            for field, prompt, cases, verdicts in verification_tasks:
                audit, used = self._verification_json(prompt, cases)
                result['total_tokens'] += used
                result[field] = parse_audit_168(audit, {c['id'] for c in cases}, verdicts)
        except ValueError:
            result['errors'].append('Invalid semantic verification response')
            return result
        if all((r['verdict'] != 'unsupported' for r in result['citation_audit'])) and all((r['verdict'] == 'supported' for r in result['joint_audit'])):
            result['verification_status'] = 'checks_passed'
        return result
