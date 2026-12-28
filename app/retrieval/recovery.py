"""System V2 specialized and semantic evidence recovery."""

from copy import deepcopy
import re
import numpy as np

from app.retrieval.service import (
    EvidenceIntegrityError,
    enforce_source_scope,
    financial_tokenize
)

from app.generation.service import (
    needs_conversation_recovery_171
)

source_patterns_172 = {'annual_report': '\\bannual report\\b', 'investor_presentation': '\\b(investor presentation|presentation)\\b', 'earnings_transcript': '\\b(earnings call|conference call|transcript)\\b'}

def presentation_key_175(chunk):

    metadata = chunk["metadata"]

    if (
        metadata.get("document_type") != "investor_presentation"
        or metadata.get("content_type") != "investor_narrative"
        or metadata.get("chunking_method") != "section_or_recursive"
    ):
        return None

    fields = (
        "company",
        "source_sha256",
        "page",
        "parent_id"
    )

    if any(metadata.get(field) is None for field in fields):
        return None

    return tuple(metadata[field] for field in fields)

def parent_key_172(chunk):

    metadata = chunk["metadata"]

    if not metadata.get("parent_id"):
        return None

    return (
        metadata.get("company"),
        metadata.get("source_sha256") or metadata.get("source"),
        metadata["parent_id"]
    )

def requested_sources_172(text):

    return [
        source
        for source, pattern in source_patterns_172.items()
        if re.search(pattern, text, re.IGNORECASE)
    ]

def row_relevance_172(label, requirement):

    label_words = re.findall(r"\w+", label.lower())

    query_words = re.findall(
        r"\w+", requirement.lower()
    )

    score = len(set(label_words) & set(query_words))

    # Reward matching multi-word financial metric names
    for n in [2, 3, 4]:

        label_phrases = {
            tuple(label_words[i:i+n])
            for i in range(len(label_words) - n + 1)
        }

        query_phrases = {
            tuple(query_words[i:i+n])
            for i in range(len(query_words) - n + 1)
        }

        score += n * len(label_phrases & query_phrases)

    return score

def table_row_label_172(chunk):

    rows = [
        line.strip()
        for line in chunk["text"].splitlines()
        if line.strip().startswith("|")
    ]

    if len(rows) < 3:
        return None

    cells = rows[-1].strip("|").split("|")

    return cells[0].strip()

def narrative_key_172(chunk):

    m = chunk["metadata"]

    match = re.fullmatch(
        r"(.*child_)(\d+)", chunk["chunk_id"]
    )

    source = m.get("source_sha256") or m.get("source")

    if (
        not match
        or not source
        or m.get("page") is None
        or m.get("document_type") not in {
            "annual_report", "investor_presentation"
        }
        or table_row_label_172(chunk) is not None
    ):
        return None

    return (
        m.get("company"),
        source,
        m["page"],
        match.group(1),
        int(match.group(2))
    )

def narrative_terms_172(text):

    stop = {
        "the", "a", "an", "for", "of", "to", "and",
        "is", "it", "was", "what", "how", "determine",
        "identify", "in", "by", "with"
    }

    return set(re.findall(r"\b\w+\b", text.lower())) - stop

def conversation_key_171(chunk):

    metadata = chunk["metadata"]

    if metadata.get("document_type") != "earnings_transcript":
        return None

    turn_id = metadata.get("parent_turn_id") or chunk["chunk_id"]

    match = re.search(r"conversation_turn_(\d+)", turn_id)

    if not match:
        return None

    return (
        metadata["company"],
        metadata.get("source_sha256") or metadata["source"],
        int(match.group(1))
    )

class RecoveryIndexes:

    def __init__(self, knowledge_base, sparse_index):

        self._corpus = deepcopy(knowledge_base.corpus)
        self._sparse = sparse_index

        if self._sparse.corpus_size != len(self._corpus):
            raise EvidenceIntegrityError(
                "Sparse index size mismatch"
            )

        self._presentation = {}
        self._conversation = {}
        self._narrative = {}

        for chunk in self._corpus:

            key = presentation_key_175(chunk)

            if key is not None:
                self._presentation.setdefault(
                    key, []
                ).append(chunk)

            key = conversation_key_171(chunk)

            if key is not None:
                self._conversation.setdefault(
                    key, []
                ).append(chunk)

            key = narrative_key_172(chunk)

            if key is not None:
                self._narrative[key] = chunk

    def diagnostics(self):

        return {
            "corpus_chunks": len(self._corpus),
            "presentation_groups": len(self._presentation),
            "conversation_groups": len(self._conversation),
            "narrative_chunks": len(self._narrative)
        }

class RecoveryService:

    IMMUTABLE_FIELDS = (
        "question",
        "company",
        "scope",
        "route",
        "initial_ids"
    )

    def __init__(
        self,
        indexes,
        retrieval,
        context,
        gateway,
        verifier,
        validate_state
    ):

        self._indexes = indexes
        self._retrieval = retrieval
        self._context = context
        self._gateway = gateway
        self._verifier = verifier
        self._validate_state = validate_state

    def recover(self, state):

        self._validate_state(state)

        # Explicit runtime protection, independent
        # of the eventual LangGraph decision policy.

        if (
            state.get("recovery_allowed") is not True
            or state["recovery_rounds"] >= 1
            or "allowed_pdf_pages" in state["scope"]
            or "source_sha256" in state["scope"]
        ):

            raise EvidenceIntegrityError(
                "Recovery is not authorized"
            )

        working = deepcopy(state)

        snapshot = {
            key: deepcopy(state[key])
            for key in self.IMMUTABLE_FIELDS
        }

        previous_ids = {
            c["chunk_id"]: c["evidence_id"]
            for c in state["evidence"]
        }

        update = self._recover_integrated(working)

        if not isinstance(update, dict):
            raise EvidenceIntegrityError(
                "Invalid recovery update"
            )

        merged = {**state, **update}

        for key, original in snapshot.items():

            if (
                working.get(key) != original
                or merged.get(key) != original
            ):
                raise EvidenceIntegrityError(
                    "Recovery changed request boundaries"
                )

        self._validate_state(merged)

        if merged["recovery_rounds"] != (
            state["recovery_rounds"] + 1
        ):
            raise EvidenceIntegrityError(
                "Invalid recovery round count"
            )

        for chunk in merged["evidence"]:

            old_id = previous_ids.get(chunk["chunk_id"])

            if old_id and old_id != chunk["evidence_id"]:
                raise EvidenceIntegrityError(
                    "Existing citation identity changed"
                )

        return deepcopy(update)

    def diagnostics(self):

        return {
            **self._indexes.diagnostics(),
            "maximum_recovery_rounds": 1,
            "exact_page_recovery": False,
            "global_client_replacement": False
        }

    def _recover_integrated(self, state, fallback=None):
        self._validate_state(state)
        if fallback is None:
            fallback = self._recover_domain
        update = fallback(state)
        recovered_state = {**state, **update}
        evidence, added, chars = self.expand_presentation_context(recovered_state)
        if not added:
            return update
        return {**update, 'evidence': evidence, 'trace': recovered_state['trace'] + ['presentation_context_recovery']}

    def expand_presentation_context(self, state, max_added=2, max_chars=3000):
        self._validate_state(state)
        evidence = deepcopy(state['evidence'])
        initial_ids = set(state['initial_ids'])
        seen = {c['chunk_id'] for c in evidence}
        next_id = max((int(c['evidence_id'][1:]) for c in evidence), default=0) + 1
        added = []
        added_chars = 0
        for anchor in state['evidence']:
            if anchor['chunk_id'] in initial_ids:
                continue
            key = presentation_key_175(anchor)
            if key is None:
                continue
            siblings = self._indexes._presentation.get(key, [])
            if not siblings:
                continue
            opening = siblings[0]
            if opening['chunk_id'] in seen:
                continue
            if not re.match('^\\s*#{1,6}\\s+\\S', opening['text']):
                continue
            if not enforce_source_scope([opening], state['scope']):
                continue
            if len(added) >= max_added:
                break
            if added_chars + len(opening['text']) > max_chars:
                continue
            companion = {**deepcopy(opening), 'evidence_id': f'E{next_id}'}
            evidence.append(companion)
            added.append(companion)
            seen.add(opening['chunk_id'])
            added_chars += len(opening['text'])
            next_id += 1
        expanded = {**state, 'evidence': evidence}
        self._validate_state(expanded)
        return (evidence, added, added_chars)

    def _recover_domain(self, state, fallback=None):
        self._validate_state(state)
        if fallback is None:
            fallback = self._recover_conversation
        if needs_conversation_recovery_171(state):
            return fallback(state)
        added, methods, chars = self._combined_candidates(state)
        if not added:
            return fallback(state)
        if state['recovery_rounds'] >= 1:
            raise ValueError('Recovery budget exhausted')
        evidence = deepcopy(state['evidence'])
        next_id = max((int(c['evidence_id'][1:]) for c in evidence), default=0) + 1
        for chunk in added:
            evidence.append({**deepcopy(chunk), 'evidence_id': f'E{next_id}'})
            next_id += 1
        self._verifier.validate_evidence(evidence)
        assert len(enforce_source_scope(evidence, state['scope'])) == len(evidence)
        return {'evidence': evidence, 'coverage': None, 'result': None, 'search_queries': [], 'recovery_rounds': state['recovery_rounds'] + 1, 'llm_tokens': state['llm_tokens'], 'embedding_tokens': state['embedding_tokens'], 'trace': state['trace'] + ['recover_evidence', 'financial_recovery']}

    def _combined_candidates(self, state):
        added, methods, chars = self._financial_candidates(state)
        if not added:
            return self._narrative_candidates(state)
        return (added, methods, chars)

    def _financial_candidates(self, state, max_added=6, max_chars=6000):
        evidence = state['evidence']
        scope = state['scope']
        seen = {c['chunk_id'] for c in evidence}
        allowed = enforce_source_scope(self._indexes._corpus, scope)
        allowed_ids = {c['chunk_id'] for c in allowed}
        candidates = []
        methods = {}
        parent_keys = {parent_key_172(c) for c in evidence if table_row_label_172(c) is not None and parent_key_172(c) is not None}
        for req, status in zip(state['requirements'], state['coverage']):
            if status == 'covered':
                continue
            requirement = req['requirement']
            query = req['search_query']
            ranked_rows = []
            for chunk in allowed:
                if chunk['chunk_id'] in seen:
                    continue
                if parent_key_172(chunk) not in parent_keys:
                    continue
                label = table_row_label_172(chunk)
                if not label:
                    continue
                score = row_relevance_172(label, requirement)
                if score >= 3:
                    ranked_rows.append((score, chunk))
            ranked_rows.sort(key=lambda item: item[0], reverse=True)
            for score, chunk in ranked_rows[:3]:
                candidates.append((chunk, 'financial_table'))
            sources = requested_sources_172(requirement)
            if not sources:
                continue
            scores = self._indexes._sparse.get_scores(financial_tokenize(query))
            for source in sources:
                selected = 0
                for i in np.argsort(-scores):
                    chunk = self._indexes._corpus[i]
                    if chunk['chunk_id'] not in allowed_ids or chunk['chunk_id'] in seen or scores[i] <= 0 or (chunk['metadata'].get('document_type') != source):
                        continue
                    candidates.append((chunk, 'source_specific'))
                    selected += 1
                    if selected >= 2:
                        break
        added = []
        used_chars = 0
        for chunk, method in candidates:
            cid = chunk['chunk_id']
            if cid in seen:
                continue
            if len(added) >= max_added:
                break
            if used_chars + len(chunk['text']) > max_chars:
                continue
            added.append(chunk)
            seen.add(cid)
            used_chars += len(chunk['text'])
            methods[cid] = method
        return (added, methods, used_chars)

    def _narrative_candidates(self, state, max_added=6, max_chars=6000):
        seen = {c['chunk_id'] for c in state['evidence']}
        gaps = [req['requirement'] for req, status in zip(state['requirements'], state['coverage']) if status != 'covered']
        if not gaps:
            return ([], {}, 0)
        terms = narrative_terms_172(' '.join(gaps))
        ranked = []
        for anchor in state['evidence']:
            key = narrative_key_172(anchor)
            if key is None:
                continue
            anchor_terms = narrative_terms_172(anchor['text'])
            anchor_overlap = anchor_terms & terms
            if not anchor_overlap:
                continue
            for offset in [-1, 1, -2, 2]:
                neighbor_key = (*key[:-1], key[-1] + offset)
                chunk = self._indexes._narrative.get(neighbor_key)
                if chunk is None or chunk['chunk_id'] in seen:
                    continue
                candidate_terms = narrative_terms_172(chunk['text'])
                new_terms = (candidate_terms & terms) - anchor_terms
                if not new_terms:
                    continue
                score = 3 * len(new_terms) + len(anchor_overlap) + len(candidate_terms & terms)
                ranked.append((score, abs(offset), chunk))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        added = []
        methods = {}
        chars = 0
        for _, _, chunk in ranked:
            cid = chunk['chunk_id']
            if cid in seen:
                continue
            if not enforce_source_scope([chunk], state['scope']):
                continue
            if len(added) >= max_added:
                break
            if chars + len(chunk['text']) > max_chars:
                continue
            added.append(chunk)
            seen.add(cid)
            methods[cid] = 'neighboring_context'
            chars += len(chunk['text'])
        return (added, methods, chars)

    def _recover_conversation(self, state):
        self._validate_state(state)
        if not needs_conversation_recovery_171(state):
            return self._recover_semantic(state)
        evidence = deepcopy(state['evidence'])
        scope = state['scope']
        seen = {c['chunk_id'] for c in evidence}
        next_id = max((int(c['evidence_id'][1:]) for c in evidence), default=0) + 1
        embedding_tokens = 0
        search_queries = []
        anchors = [c for c in evidence if conversation_key_171(c) is not None]
        if not anchors:
            anchors, embedding_tokens = self._retrieve_transcript(state['question'], scope)
            anchors = enforce_source_scope(anchors, scope)
            search_queries = [state['question']]
        expanded, added, chars = self._expand_conversation(anchors, scope)
        allowed = enforce_source_scope(expanded, scope)
        for chunk in allowed:
            if chunk['chunk_id'] in seen:
                continue
            evidence.append({**chunk, 'evidence_id': f'E{next_id}'})
            seen.add(chunk['chunk_id'])
            next_id += 1
        if len(evidence) == len(state['evidence']):
            return self._recover_semantic({**state, 'embedding_tokens': state['embedding_tokens'] + embedding_tokens})
        self._verifier.validate_evidence(evidence)
        return {'evidence': evidence, 'search_queries': search_queries, 'coverage': None, 'result': None, 'recovery_rounds': state['recovery_rounds'] + 1, 'llm_tokens': state['llm_tokens'], 'embedding_tokens': state['embedding_tokens'] + embedding_tokens, 'trace': state['trace'] + ['recover_evidence', 'conversation_recovery']}

    def _expand_conversation(self, anchors, scope, radius=2, max_added=12, max_chars=6000):
        expanded = list(anchors)
        seen = {c['chunk_id'] for c in anchors}
        added = []
        used_chars = 0
        candidates = []
        for rank, anchor in enumerate(anchors):
            key = conversation_key_171(anchor)
            if key is None:
                continue
            for neighbor in self._adjacent_turns(anchor, radius):
                distance = abs(conversation_key_171(neighbor)[2] - key[2])
                candidates.append((distance, rank, neighbor))
        candidates.sort(key=lambda x: (x[0], x[1]))
        allowed = {c['chunk_id'] for c in enforce_source_scope([item[2] for item in candidates], scope)}
        for distance, rank, chunk in candidates:
            cid = chunk['chunk_id']
            if len(added) >= max_added:
                break
            if cid in seen or cid not in allowed:
                continue
            if used_chars + len(chunk['text']) > max_chars:
                continue
            added.append(chunk)
            seen.add(cid)
            used_chars += len(chunk['text'])
        return (expanded + added, added, used_chars)

    def _adjacent_turns(self, chunk, radius=1):
        key = conversation_key_171(chunk)
        if key is None:
            return []
        company, source, turn = key
        neighbors = []
        for offset in range(-radius, radius + 1):
            if offset == 0:
                continue
            neighbors.extend(self._indexes._conversation.get((company, source, turn + offset), []))
        return neighbors

    def _retrieve_transcript(self, question, scope):

        transcript_scope = {
            **scope,
            "document_types": ["earnings_transcript"]
        }

        vectors, tokens = self._gateway.embed(
            [question],
            stage="transcript_recovery_embedding"
        )

        vector = vectors[0].copy()
        vector /= np.linalg.norm(vector)

        chunks = self._retrieval.retrieve(
            question, vector, transcript_scope, k=5
        )

        return chunks, tokens


    def _recover_semantic(self, state):

        question = state["question"]
        scope = state["scope"]

        evidence = list(state["evidence"])
        seen = {c["chunk_id"] for c in evidence}

        next_id = max(
            (int(c["evidence_id"][1:]) for c in evidence),
            default=0
        ) + 1

        def add_evidence(chunk):

            nonlocal next_id

            if chunk["chunk_id"] not in seen:

                evidence.append({
                    **chunk,
                    "evidence_id": f"E{next_id}"
                })

                seen.add(chunk["chunk_id"])
                next_id += 1

        neighbors = enforce_source_scope(
            self._context.find_neighbor_passages(evidence),
            scope
        )

        best = max(
            neighbors,
            key=lambda c: self._context.relevance_score(
                question, c["text"]
            ),
            default=None
        )

        if best is not None and self._context.relevance_score(
            question, best["text"]
        ) > 0:

            add_evidence(best)

        gaps = [
            r for r, status in zip(
                state["requirements"], state["coverage"]
            )
            if status != "covered"
        ]

        query_prompt = '\n    Generate up to two focused retrieval queries for the\n    missing requirements.\n\n    Preserve the original company, project, financial period\n    and source restrictions. Do not invent financial figures.\n\n    Return JSON: {"queries": ["..."]}\n    '

        planned, tokens = self._gateway.call_json(
            query_prompt,
            {
                "original_question": question,
                "missing_requirements": gaps
            },
            stage="recovery_query_planning"
        )

        queries = list(dict.fromkeys(
            q.strip()
            for q in planned["queries"]
            if q.strip()
        ))[:2]

        embedding_tokens = 0

        if queries:

            vectors, embedding_tokens = self._gateway.embed(
                queries,
                stage="recovery_embedding"
            )

            for query, raw_vector in zip(queries, vectors):

                vector = raw_vector.copy()
                vector /= np.linalg.norm(vector)

                chunks = self._retrieval.retrieve(
                    query, vector, scope, k=5
                )

                for chunk in chunks:
                    add_evidence(chunk)

        return {
            "evidence": evidence,
            "search_queries": queries,
            "recovery_rounds": state["recovery_rounds"] + 1,
            "coverage": None,
            "result": None,
            "llm_tokens": state["llm_tokens"] + tokens,
            "embedding_tokens": (
                state["embedding_tokens"] + embedding_tokens
            ),
            "trace": state["trace"] + ["recover_evidence"]
        }
