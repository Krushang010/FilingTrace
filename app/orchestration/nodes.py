"""System V2 integrated nodes and request-scoped guards."""

from copy import deepcopy
from functools import wraps

import json
import re

from app.retrieval.service import (
    EvidenceIntegrityError,
    enforce_source_scope
)

from app.retrieval.recovery import presentation_key_175

from app.generation.service import (
    identify_flagged_claims_170
)

period_pattern_175 = '(?:(?:Q[1-4]|H[12])\\s*)?FY\\s*(?:\\d{4}|\\d{2})'

simple_metrics_175 = 'revenue from operations|operating revenue|revenue|ebitda|pat|profit after tax|net profit|basic eps|diluted eps|eps|earnings per share'

def decide_next_action(
    route="hybrid",
    coverage=None,
    result=None,
    recovery_rounds=0,
    revision_rounds=0,
    recovery_allowed=True
):
    # Special routes bypass hybrid generation
    if route == "structured":
        return "structured_response"

    if route == "clarify":
        return "clarification_response"

    # Evidence assessment required
    if coverage is None and result is None:
        return "assess_coverage"

    has_gap = coverage is not None and any(
        status != "covered" for status in coverage
    )

    # Recover missing evidence within budget
    if has_gap and recovery_allowed and recovery_rounds < 1:
        return "recover_evidence"

    if result is None:
        return "generate_answer"

    # Correct structural or citation problems
    if result["verification_status"] != "checks_passed":

        if revision_rounds >= 1:
            return "stop_review_required"

        if result["errors"]:
            return "regenerate_answer"

        if result.get("citation_audit"):
            return "correct_citations"

        return "stop_review_required"

    # Check question coverage before releasing an answer
    if coverage is None:
        return "assess_coverage"

    status = result["answer"]["status"]

    if status == "sufficient" and not has_gap:
        return "return_answer"

    if status == "partial" and has_gap:
        return "return_partial_answer"

    # Inconsistent evidence and answer status
    if revision_rounds < 1:
        return "regenerate_answer"

    return "stop_review_required"

def choose_action(state):
    return decide_next_action(
        route=state["route"],
        coverage=state.get("coverage"),
        result=state.get("result"),
        recovery_rounds=state["recovery_rounds"],
        revision_rounds=state["revision_rounds"],
        recovery_allowed=state["recovery_allowed"]
    )

def live_decision(state):
    action = choose_action(state)

    # Automatic citation removal was not approved in Experiment 146
    if action == "correct_citations":
        return "stop_review_required"

    return action

original_decision_170 = live_decision

def live_decision_170(state):

    action = choose_action(state)

    if action != "correct_citations":
        return original_decision_170(state)

    result = state["result"]

    try:

        flagged = identify_flagged_claims_170(
            result, state["evidence"]
        )

    except (ValueError, KeyError, TypeError):
        return "stop_review_required"

    if flagged and state["revision_rounds"] < 1:
        return "correct_claims"

    return "stop_review_required"

def live_decision_170b(state):

    action = live_decision_170(state)

    if action != "correct_claims":
        return action

    coverage = state["coverage"]
    status = state["result"]["answer"]["status"]

    if coverage is not None:

        has_gap = any(s != "covered" for s in coverage)

        # Semantic error and completeness disagreement
        if (
            (status == "partial" and not has_gap)
            or (status == "sufficient" and has_gap)
        ):
            return "regenerate_answer"

    return action

def simple_requirement_175(question):

    q = question.strip().replace("’", "'")

    # Reject compound, comparative and explanatory requests

    if re.search(
        r"\b(and|or|versus|vs|compare|growth|change|"
        r"difference|why|how|calculate|margin|ratio|"
        r"forecast|guidance|expected|target|corrected)\b",
        q,
        re.IGNORECASE
    ):
        return None

    # Conservative single-metric, explicit-period pattern

    pattern = (
        r"what\s+(?:was|is)\s+"
        r"(?:the\s+)?"
        r"(?:[\w .&-]+?'s\s+)?"
        r"(?:(?:reported|actual)\s+)?"
        r"(?:(?:standalone|consolidated)\s+)?"
        rf"(?:{simple_metrics_175})"
        r"\s+(?:in|for|during)\s+"
        rf"{period_pattern_175}"
        r"\s*\??"
    )

    if not re.fullmatch(pattern, q, re.IGNORECASE):
        return None

    # Preserve the complete original question.
    # Do not rewrite or remove financial qualifiers.

    return [{
        "requirement": question,
        "search_query": question
    }]

def atomic_requirement_175(question):

    existing = simple_requirement_175(question)

    if existing is not None:
        return existing

    pattern = (
        r"what\s+(?:was|is)\s+"
        rf"{period_pattern_175}\s+"
        r"(?:(?:reported|actual)\s+)?"
        r"(?:(?:standalone|consolidated)\s+)?"
        rf"(?:{simple_metrics_175})"
        r"\s*\??"
    )

    if re.fullmatch(
        pattern, question.strip(), re.IGNORECASE
    ):
        return [{
            "requirement": question,
            "search_query": question
        }]

    return None

class IntegratedNodeService:

    IMMUTABLE_FIELDS = (
        "question",
        "company",
        "scope",
        "route",
        "initial_ids"
    )

    def __init__(
        self,
        retrieval,
        recovery,
        recovery_indexes,
        verifier,
        generator,
        prompt_registry,
        page_registry
    ):

        self._retrieval = retrieval
        self._recovery = recovery
        self._indexes = recovery_indexes
        self._verifier = verifier
        self._generator = generator
        self._prompts = prompt_registry

        # The verified registry is supplied explicitly.
        self._page_registry = deepcopy(page_registry)

    def validate_state(self, state):

        # Preserve the base FN057 validation.
        self._generator.validate_state(state)

        # Preserve FN055: additional exact-source validation.
        allowed = self._retrieval.filter_evidence(
            state["evidence"],
            state["scope"]
        )

        if {
            c["chunk_id"] for c in allowed
        } != {
            c["chunk_id"] for c in state["evidence"]
        }:

            raise EvidenceIntegrityError(
                "Evidence outside authorized page scope"
            )

        # Preserve FN054: recovery disabled for exact pages.
        if "allowed_pdf_pages" in state["scope"]:

            if state.get("recovery_allowed") is not False:

                raise EvidenceIntegrityError(
                    "Exact-page recovery must remain disabled"
                )

            if state.get("recovery_rounds", 0) != 0:

                raise EvidenceIntegrityError(
                    "Unexpected exact-page recovery"
                )

    def guard(self, execute):

        @wraps(execute)
        def guarded(state):

            self.validate_state(state)

            snapshot = {
                key: deepcopy(state[key])
                for key in self.IMMUTABLE_FIELDS
            }

            previous_ids = {
                c["chunk_id"]: c["evidence_id"]
                for c in state["evidence"]
            }

            working = deepcopy(state)

            update = execute(working)

            if not isinstance(update, dict):

                raise EvidenceIntegrityError(
                    "Invalid node update"
                )

            for key, original in snapshot.items():

                if key not in working or working[key] != original:

                    raise EvidenceIntegrityError(
                        f"Immutable request field modified: {key}"
                    )

                if key in update and update[key] != original:

                    raise EvidenceIntegrityError(
                        f"Immutable request update rejected: {key}"
                    )

            merged = {**state, **update}

            self.validate_state(merged)

            for chunk in merged["evidence"]:

                old_id = previous_ids.get(chunk["chunk_id"])

                if old_id and old_id != chunk["evidence_id"]:

                    raise EvidenceIntegrityError(
                        "Existing citation identity changed"
                    )

            return deepcopy(update)

        return guarded

    def _assess(self, state):

        # Preserve FN131: final assessment guidance.
        additions = {}

        if state.get("requirements") is None:

            additions["decomposition_prompt"] = (
                self._prompts.get("decomposition_prompt")
                + "\n"
                + self._prompts.get("requirement_guidance_176")
            )

        location = self.locator_guidance(state)

        if location:

            additions["coverage_prompt"] = (
                self._prompts.get("coverage_prompt")
                + "\n"
                + location
            )

        # Preserve FN067: deterministic decomposition.
        prepared = deepcopy(state)

        if (
            prepared.get("requirements") is None
            and prepared.get("coverage") is None
            and prepared.get("result") is None
            and prepared.get("recovery_rounds", 0) == 0
            and prepared.get("revision_rounds", 0) == 0
        ):

            requirements = atomic_requirement_175(
                prepared["question"]
            )

            if requirements is not None:

                prepared["requirements"] = requirements

                prepared["trace"].append(
                    "deterministic_decomposition"
                )

        update = self._verifier.assess(
            prepared,
            **additions
        )

        update, restored, chars = (
            self.preserve_presentation_context(
                prepared, update
            )
        )

        return update

    def _generation_service(self, state, prompt_names,
                            location_names):

        # Preserve original composition order:
        # 1. Frozen base prompt
        # 2. Exact-page location guidance
        # 3. Presentation dependency guidance

        overrides = {}

        location = self.locator_guidance(state)

        if location:

            for name in location_names:

                overrides[name] = (
                    self._prompts.get(name)
                    + "\n"
                    + location
                )

        dependencies = self.presentation_dependencies(state)

        if dependencies:

            guidance = (
                self._prompts.get("dependency_guidance_175")
                + "\n"
                + json.dumps(dependencies, ensure_ascii=False)
            )

            for name in prompt_names:

                base = overrides.get(
                    name, self._prompts.get(name)
                )

                # FN115 appended guidance directly.
                overrides[name] = base + guidance

        if not overrides:
            return self._generator

        return self._generator.with_prompts(**overrides)

    def _generate(self, state):

        generator = self._generation_service(
            state,
            ["generation_prompt_169"],
            ["generation_prompt_169"]
        )

        return generator.generate(state)

    def _regenerate(self, state):

        generator = self._generation_service(
            state,
            ["revision_prompt_170"],
            ["generation_prompt_169", "revision_prompt_170"]
        )

        return generator.regenerate(state)

    def _correct(self, state):

        names = [
            "correction_prompt_170",
            "correction_prompt_171"
        ]

        generator = self._generation_service(
            state, names, names
        )

        return generator.correct(state)

    def nodes(self):

        return {
            "assess_coverage": self.guard(self._assess),

            "recover_evidence":
                self.guard(self._recovery.recover),

            "generate_answer": self.guard(self._generate),

            "regenerate_answer": self.guard(self._regenerate),

            "correct_claims": self.guard(self._correct)
        }

    @staticmethod
    def decide(state):

        return live_decision_170b(state)

    def diagnostics(self):

        return {
            "execution_nodes": 5,
            "request_fields_protected": len(self.IMMUTABLE_FIELDS),
            "deterministic_decomposition": True,
            "presentation_context_preservation": True,
            "presentation_dependency_guidance": True,
            "exact_page_guidance": True,
            "global_prompt_replacement": False
        }

    def preserve_presentation_context(self, before_state, assessment_update, max_added=2, max_chars=3000):
        self.validate_state(before_state)
        update = deepcopy(assessment_update)
        evidence = deepcopy(update['evidence'])
        before_map = {c['chunk_id']: c for c in before_state['evidence']}
        retained_ids = {c['chunk_id'] for c in evidence}
        initial_ids = set(before_state['initial_ids'])
        restored = []
        restored_chars = 0
        for anchor in list(evidence):
            if anchor['chunk_id'] in initial_ids:
                continue
            key = presentation_key_175(anchor)
            if key is None:
                continue
            siblings = self._indexes._presentation.get(key, [])
            if not siblings:
                continue
            opening_id = siblings[0]['chunk_id']
            if opening_id not in before_map:
                continue
            if opening_id in retained_ids:
                continue
            opening = before_map[opening_id]
            if not re.match('^\\s*#{1,6}\\s+\\S', opening['text']):
                continue
            if not enforce_source_scope([opening], before_state['scope']):
                continue
            if len(restored) >= max_added:
                break
            if restored_chars + len(opening['text']) > max_chars:
                continue
            evidence.append(deepcopy(opening))
            retained_ids.add(opening_id)
            restored.append(opening_id)
            restored_chars += len(opening['text'])
        update['evidence'] = evidence
        if restored:
            update['trace'] = update['trace'] + ['presentation_context_preserved']
        self.validate_state({**before_state, **update})
        return (update, restored, restored_chars)

    def presentation_dependencies(self, state):
        self.validate_state(state)
        evidence_by_chunk = {c['chunk_id']: c for c in state['evidence']}
        initial_ids = set(state['initial_ids'])
        dependencies = []
        for anchor in state['evidence']:
            if anchor['chunk_id'] in initial_ids:
                continue
            key = presentation_key_175(anchor)
            if key is None:
                continue
            siblings = self._indexes._presentation.get(key, [])
            if not siblings:
                continue
            opening_id = siblings[0]['chunk_id']
            if opening_id == anchor['chunk_id']:
                continue
            opening = evidence_by_chunk.get(opening_id)
            if opening is None:
                continue
            if not re.match('^\\s*#{1,6}\\s+\\S', opening['text']):
                continue
            if presentation_key_175(opening) != key:
                continue
            dependencies.append({'fact_evidence_id': anchor['evidence_id'], 'context_evidence_id': opening['evidence_id'], 'relationship': 'same_document_page_and_parent'})
        return dependencies

    def locator_guidance(self, state):
        self.validate_state(state)
        scope = state['scope']
        if 'allowed_pdf_pages' not in scope:
            return ''
        records = [r for r in self._page_registry if r['company'] == state['company'] and r['source_sha256'] == scope['source_sha256']]
        if len(records) != 1:
            raise EvidenceIntegrityError('Verified page metadata unavailable')
        record = records[0]
        mapping = [{'printed_slide': printed, 'physical_pdf_page': physical} for printed, physical in record['printed_to_physical'].items() if physical in scope['allowed_pdf_pages']]
        verified_metadata = {'source': record['source'], 'source_sha256': record['source_sha256'], 'authorized_pdf_pages': scope['allowed_pdf_pages'], 'verified_slide_mapping': mapping}
        return "\n\nVERIFIED SOURCE LOCATION METADATA:\n\nThe following mapping was independently verified\nagainst the original source PDF.\n\nPhysical PDF page numbers and printed slide numbers\ncan differ. Use the verified mapping when interpreting\nthe user's requested location.\n\nDo not require the printed slide number to appear\ninside the extracted evidence text.\n\nThis metadata establishes source location only.\nFinancial claims must still be supported by evidence.\n\nPreserve business attribution and cite contextual\nevidence alongside factual evidence when necessary.\n\n" + json.dumps(verified_metadata, ensure_ascii=False)
