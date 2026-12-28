"""System V2 answer generation, revision and correction."""

from copy import deepcopy
from types import MappingProxyType
import re

from app.financial.service import validate_answer
from app.context.service import build_compact_context

from app.retrieval.service import (
    EvidenceIntegrityError,
    enforce_source_scope
)

from app.verification.service import (
    normalize,
    parse_audit_168,
    verification_evidence_168
)

def identify_flagged_claims_170(result, evidence):

    answer = result["answer"]

    # Map each individual citation to its parent claim
    citation_to_claim = [
        str(i)
        for i, claim in enumerate(answer["claims"])
        for eid in claim["citations"]
    ]

    individual = parse_audit_168(
        {"results": result["citation_audit"]},
        set(range(len(citation_to_claim))),
        {"direct", "contextual", "unsupported"}
    )

    joint = parse_audit_168(
        {"results": result["joint_audit"]},
        {str(i) for i in range(len(answer["claims"]))},
        {"supported", "partial", "unsupported"}
    )

    flagged = {}

    # Identify individually unsupported citations
    for row in individual:

        if row["verdict"] == "unsupported":

            claim_id = citation_to_claim[row["id"]]

            flagged.setdefault(claim_id, []).append(
                row["reason"]
            )

    # Identify jointly unsupported or partial claims
    for row in joint:

        if row["verdict"] != "supported":

            flagged.setdefault(row["id"], []).append(
                row["reason"]
            )

    return flagged

def needs_conversation_recovery_171(state):

    question = state["question"].lower()
    scope = state["scope"]

    document_types = scope.get("document_types") or []

    # Respect existing document restrictions
    if (
        document_types
        and "earnings_transcript" not in document_types
    ):
        return False

    # Detect conversation correction intent
    correction_intent = bool(re.search(
        r"\b(correct\w*|clarif\w*|revis\w*)\b",
        question
    ))

    conversation_intent = bool(re.search(
        r"\b(management|analyst|speaker|earnings call|conference call)\b",
        question
    ))

    return correction_intent and conversation_intent

def apply_corrections_170(answer, corrections, flagged, evidence):

    corrected = deepcopy(answer)

    ids = [item["id"] for item in corrections]

    if len(ids) != len(flagged) or set(ids) != set(flagged):
        raise ValueError("Unexpected correction IDs")

    for item in corrections:

        if set(item) != {"id", "claim", "citations"}:
            raise ValueError("Invalid correction structure")

        corrected["claims"][int(item["id"])] = {
            "claim": item["claim"],
            "citations": item["citations"]
        }

    errors = validate_answer(corrected, evidence)

    if errors:
        raise ValueError(f"Invalid corrected candidate: {errors}")

    # Already supported claims must remain unchanged.
    for i, claim in enumerate(answer["claims"]):

        if str(i) not in flagged:
            assert corrected["claims"][i] == claim

    return corrected

def coverage_support_171(state):

    evidence_map = {
        e["evidence_id"]: e["text"]
        for e in state["evidence"]
    }

    support = []

    for status, detail in zip(
        state["coverage"], state["coverage_details"]
    ):

        if status not in {"covered", "partial"}:
            continue

        for item in detail["support"]:

            eid = item["evidence_id"]
            quote = item["quote"]

            # Validate citation and supporting quotation
            if (
                eid in evidence_map
                and quote.strip()
                and normalize(quote) in normalize(evidence_map[eid])
            ):
                support.append({
                    "requirement_id": detail["requirement_id"],
                    "evidence_id": eid,
                    "quote": quote
                })

    return support

class GenerationService:

    PROMPT_NAMES = frozenset({
        "generation_prompt_169",
        "revision_prompt_170",
        "correction_prompt_170",
        "correction_prompt_171"
    })

    def __init__(
        self,
        gateway,
        verification_service,
        prompt_registry,
        *,
        prompt_overrides=None
    ):

        self._gateway = gateway
        self._verification = verification_service
        self._prompts = prompt_registry

        overrides = dict(prompt_overrides or {})

        if not set(overrides) <= self.PROMPT_NAMES:
            raise ValueError("Unknown generation prompt")

        if not all(
            isinstance(value, str) and value.strip()
            for value in overrides.values()
        ):
            raise ValueError("Invalid prompt override")

        self._overrides = MappingProxyType(overrides)

    def _prompt(self, name):

        if name in self._overrides:
            return self._overrides[name]

        return self._prompts.get(name)

    def with_prompts(self, **overrides):

        # Preserve the same request-scoped gateway and
        # verifier without modifying existing prompts.

        return GenerationService(
            self._gateway,
            self._verification,
            self._prompts,
            prompt_overrides={
                **self._overrides,
                **overrides
            }
        )

    def diagnostics(self):

        return {
            "generation": True,
            "revision": True,
            "targeted_correction": True,
            "coverage_guided_correction": True,
            "maximum_revision_rounds": 1,
            "request_local_prompts": True
        }

    def validate_state(self, state):
        evidence = state['evidence']
        self._verification.validate_evidence(evidence)
        for chunk in evidence:
            if not re.fullmatch('E[1-9]\\d*', chunk['evidence_id']):
                raise EvidenceIntegrityError('Invalid citation identity')
        allowed_ids = {c['chunk_id'] for c in enforce_source_scope(evidence, state['scope'])}
        if any((c['chunk_id'] not in allowed_ids for c in evidence)):
            raise EvidenceIntegrityError('Evidence outside source scope')

    def generate_verified(self, question, context, evidence, requirements, coverage):
        self._verification.validate_evidence(evidence)
        if context != build_compact_context(evidence):
            raise EvidenceIntegrityError('Context integrity failure')
        assert requirements
        assert len(requirements) == len(coverage)
        answer, tokens = self._gateway.call_json(self._prompt('generation_prompt_169'), {'question': question, 'requirements': requirements, 'coverage': coverage, 'context': context}, stage='answer_generation')
        return self._verification.verify(answer, evidence, tokens)

    def generate(self, state):
        self.validate_state(state)
        evidence = state['evidence']
        result = self.generate_verified(state['question'], build_compact_context(evidence), evidence, state['requirements'], state['coverage'])
        return {'result': result, 'llm_tokens': state['llm_tokens'] + result['total_tokens'], 'trace': state['trace'] + ['generate_answer']}

    def regenerate(self, state):
        self.validate_state(state)
        assert state['revision_rounds'] < 1
        previous = state['result']
        evidence = state['evidence']
        answer, tokens = self._gateway.call_json(self._prompt('revision_prompt_170'), {'question': state['question'], 'requirements': state['requirements'], 'coverage': state['coverage'], 'context': build_compact_context(evidence), 'previous_candidate': previous['answer'], 'feedback': {'errors': previous['errors'], 'citation_audit': previous['citation_audit'], 'joint_audit': previous['joint_audit']}}, stage='answer_revision')
        result = self._verification.verify(answer, evidence, tokens)
        return {'result': result, 'revision_rounds': state['revision_rounds'] + 1, 'llm_tokens': state['llm_tokens'] + result['total_tokens'], 'trace': state['trace'] + ['regenerate_answer']}

    def correct_standard(self, state):
        self.validate_state(state)
        previous = state['result']
        answer = previous['answer']
        evidence = state['evidence']
        assert state['revision_rounds'] < 1
        flagged = identify_flagged_claims_170(previous, evidence)
        assert flagged
        tokens = 0
        try:
            response, tokens = self._gateway.call_json(self._prompt('correction_prompt_170'), {'request': {'question': state['question'], 'requirements': state['requirements'], 'candidate': answer, 'flagged_claims': flagged, 'evidence': [verification_evidence_168(e) for e in evidence]}}, stage='claim_correction')
            if not isinstance(response, dict) or set(response) != {'request'} or (not isinstance(response['request'], list)):
                raise ValueError('Invalid correction response')
            corrected = apply_corrections_170(answer, response['request'], flagged, evidence)
            if corrected == answer:
                raise ValueError('No effective correction')
            result = self._verification.verify(corrected, evidence, tokens)
        except (ValueError, KeyError, TypeError, IndexError):
            result = deepcopy(previous)
            result['errors'].append('Targeted correction unsuccessful')
            result['verification_status'] = 'review_required'
            result['total_tokens'] = tokens
        return {'result': result, 'revision_rounds': state['revision_rounds'] + 1, 'llm_tokens': state['llm_tokens'] + result['total_tokens'], 'trace': state['trace'] + ['correct_claims']}

    def correct(self, state):
        self.validate_state(state)
        if not needs_conversation_recovery_171(state):
            return self.correct_standard(state)
        previous = state['result']
        evidence = state['evidence']
        assert state['revision_rounds'] < 1
        flagged = identify_flagged_claims_170(previous, evidence)
        assert flagged
        tokens = 0
        try:
            response, tokens = self._gateway.call_json(self._prompt('correction_prompt_171'), {'request': {'question': state['question'], 'requirements': state['requirements'], 'candidate': previous['answer'], 'flagged_claims': flagged, 'coverage_support': coverage_support_171(state), 'evidence': [verification_evidence_168(e) for e in evidence]}}, stage='claim_correction')
            if not isinstance(response, dict) or set(response) != {'request'}:
                raise ValueError('Invalid correction response')
            corrected = apply_corrections_170(previous['answer'], response['request'], flagged, evidence)
            if corrected == previous['answer']:
                raise ValueError('No effective correction')
            result = self._verification.verify(corrected, evidence, tokens)
        except (ValueError, KeyError, TypeError, IndexError):
            result = deepcopy(previous)
            result['errors'].append('Coverage-guided correction unsuccessful')
            result['verification_status'] = 'review_required'
            result['total_tokens'] = tokens
        return {'result': result, 'revision_rounds': state['revision_rounds'] + 1, 'llm_tokens': state['llm_tokens'] + result['total_tokens'], 'trace': state['trace'] + ['correct_claims']}
