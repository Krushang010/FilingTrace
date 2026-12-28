"""Validated System V2 context engineering service."""

from copy import deepcopy
import re


stopwords = frozenset("""
a an the is are was were what which how of in on at
to for from and or with by as it its does did sudeep pharma limited
""".split())

def format_fields(fields):
    return " | ".join(
        f"{key}: {value}"
        for key, value in fields.items()
        if value is not None and value != ""
    )

def source_fields(meta):
    return {
        "Company": meta.get("company"),
        "Source": meta.get("source"),
        "Document type": meta.get("document_type"),
        "Document period end": meta.get("document_period_end"),
        "Publication date": meta.get("publication_date"),
        "Issuer continuity verified": meta.get("issuer_continuity_verified")
    }

def context_terms(text):
    return [
        word for word in re.findall(r"\b\w+\b", text.lower())
        if word not in stopwords
    ]

def relevance_score(question, text):
    q = context_terms(question)
    t = context_terms(text)

    words = len(set(q) & set(t))
    phrases = len(set(zip(q, q[1:])) & set(zip(t, t[1:])))

    return words + 2 * phrases if words >= 2 else 0

def order_evidence(question, evidence, method):
    if method == "original":
        return list(evidence)

    ranked = sorted(
        evidence,
        key=lambda c: relevance_score(question, c["text"]),
        reverse=True
    )

    if method == "relevance":
        return ranked

    if method == "edges":
        return ranked[::2] + ranked[1::2][::-1]

def build_compact_context(evidence):
    sources = {}
    blocks = []

    for chunk in evidence:
        meta = chunk["metadata"]
        source = format_fields(source_fields(meta))

        if source not in sources:
            sources[source] = f"D{len(sources) + 1}"

        details = format_fields({
            "Source ID": sources[source],
            "PDF pages": meta.get("pages") or meta.get("page"),
            "Section": meta.get("section_heading"),
            "Speaker": meta.get("speaker")
        })

        blocks.append(
            f"[{chunk['evidence_id']}] {details}\n{chunk['text']}"
        )

    registry = "\n".join(
        f"[{sid}] {source}" for source, sid in sources.items()
    )

    return "SOURCES\n" + registry + "\n\nEVIDENCE\n" + "\n\n".join(blocks)

class ContextService:
    """Prepare compact financial context from retrieved evidence."""

    def __init__(self, knowledge_base):

        # Store only transcript passages required by
        # the original neighboring-passage algorithm.

        self._passage_lookup = {
            (
                chunk["metadata"]["company"],
                chunk["metadata"]["source"],
                chunk["chunk_id"]
            ): deepcopy(chunk)

            for chunk in knowledge_base.corpus

            if chunk["metadata"].get("parent_turn_id")
        }

    def diagnostics(self):

        return {
            "indexed_passages": len(self._passage_lookup),
            "stopword_count": len(stopwords),
            "default_ordering": "relevance",
            "maximum_added_neighbors": 1,
            "additional_llm_required": False
        }

    def find_neighbor_passages(self, evidence):

        return deepcopy(
            self._find_neighbor_passages(evidence)
        )

    def build_live_context(
        self,
        question,
        chunks,
        assessment_status=None
    ):

        evidence, context = self._build_live_context(
            question,
            chunks,
            assessment_status
        )

        # Protect request data and indexed passages
        # against accidental downstream mutation.

        return deepcopy(evidence), context

    @staticmethod
    def build_compact_context(evidence):

        return build_compact_context(evidence)

    @staticmethod
    def order_evidence(question, evidence, method):

        return order_evidence(
            question, evidence, method
        )

    @staticmethod
    def relevance_score(question, text):

        return relevance_score(question, text)

    def _find_neighbor_passages(self, evidence):
        existing = {c['chunk_id'] for c in evidence}
        candidates = {}
        for chunk in evidence:
            meta = chunk['metadata']
            turn_id = meta.get('parent_turn_id')
            if not turn_id:
                continue
            number = int(chunk['chunk_id'].rsplit('::passage_', 1)[-1])
            for n in [number - 1, number + 1]:
                cid = f'{turn_id}::passage_{n}'
                key = (meta['company'], meta['source'], cid)
                if key in self._passage_lookup and cid not in existing:
                    candidates[cid] = self._passage_lookup[key]
        return list(candidates.values())

    def _build_live_context(self, question, chunks, assessment_status=None):
        evidence = [{**chunk, 'evidence_id': f'E{i}'} for i, chunk in enumerate(chunks, 1)]
        if assessment_status in {'partial', 'insufficient'}:
            candidates = self._find_neighbor_passages(evidence)
            score = lambda c: relevance_score(question, c['text'])
            best = max(candidates, key=score, default=None)
            if best is not None and score(best) > 0:
                evidence.append({**best, 'evidence_id': f'E{len(evidence) + 1}'})
        evidence = order_evidence(question, evidence, 'relevance')
        context = build_compact_context(evidence)
        return (evidence, context)
