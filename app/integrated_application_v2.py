"""Bounded source-aware retrieval for management-commentary requests."""

import re

from dataclasses import replace

from app.integrated_application import IntegratedResearchApplication


MANAGEMENT_QUERY = re.compile(

    r"^(?:what|how)\s+"
    r"(?:did|does|has|have|will|would)\s+"
    r"(?:the\s+)?management\s+"
    r"(?:say|said|mention|mentioned|comment|commented|"
    r"discuss|discussed|disclose|disclosed|describe|described)\s+"
    r"(?:about|on|regarding)\s+(.+)$",

    re.I
)


GENERIC_TERMS = {

    "the", "and", "for", "about", "what",

    "their", "its", "this", "that",

    "future", "current", "recent", "latest",

    "new", "next"

}


def topic_terms(text):

    return set(

        re.findall(
            r"\b[a-z][a-z0-9-]{2,}\b",
            text.casefold()
        )

    ) - GENERIC_TERMS


def management_topic(question, company):

    question = question.strip().rstrip("?!.")

    # Remove only the explicitly authorized company prefix.

    prefix = f"For {company},"

    if question.casefold().startswith(prefix.casefold()):

        question = question[len(prefix):].strip()

    match = MANAGEMENT_QUERY.fullmatch(question)

    if match is None:
        return None

    topic = match.group(1).strip()

    return topic if topic_terms(topic) else None


def page_key(chunk):

    metadata = chunk["metadata"]

    source = metadata.get("source_sha256")

    page = metadata.get("page")

    if source is None or page is None:

        return ("chunk", chunk["chunk_id"])

    return ("page", source, page)


def rank_substantive(candidates, terms):

    ranked = []

    for index, chunk in enumerate(candidates):

        words = re.findall(
            r"\b[a-z0-9]+\b",
            chunk["text"].casefold()
        )

        matches = terms & topic_terms(chunk["text"])

        # Conservative initial evidence-quality rule.
        # Do not use short headings as substantive passages.

        if len(words) < 30 or not matches:
            continue

        ranked.append((
            len(matches),
            index,
            chunk
        ))

    # Prefer greater topical overlap.
    # Preserve the original rank when overlap is equal.

    ranked.sort(
        key=lambda item: (-item[0], item[1])
    )

    return [item[2] for item in ranked]


class SourceAwareResearchApplication(IntegratedResearchApplication):

    def _hybrid_evidence(self, question, scope, vector):

        # Preserve all explicitly restricted research paths.

        if (

            scope.get("explicit_source")

            or scope.get("document_types")

            or scope.get("source_sha256")

            or scope.get("allowed_pdf_pages")

            or scope.get("accounting_basis")

        ):

            return super()._hybrid_evidence(
                question, scope, vector
            )

        topic = management_topic(
            question,
            scope["company"]
        )

        # Unchanged retrieval for other research intents.

        if topic is None:

            return super()._hybrid_evidence(
                question, scope, vector
            )

        terms = topic_terms(topic)

        base_scope = self._source_scope(scope)

        # Never introduce a document type outside the authorized scope.

        if (

            base_scope.document_types

            and "earnings_transcript"
                not in base_scope.document_types

        ):

            return super()._hybrid_evidence(
                question, scope, vector
            )

        transcript_scope = replace(

            base_scope,

            document_types=("earnings_transcript",)
        )


        # A. Preferred transcript evidence lane.

        transcript_candidates = self.research.access.retrieve(

            topic,

            vector,

            transcript_scope,

            k=20
        )

        transcript_candidates = (
            self.resources.retrieval.filter_evidence(
                transcript_candidates,
                scope
            )
        )

        preferred = rank_substantive(
            transcript_candidates,
            terms
        )

        # Avoid changing behaviour if no relevant transcript
        # evidence can be identified.

        if not preferred:

            return super()._hybrid_evidence(
                question, scope, vector
            )


        # B. Supporting evidence lane.

        general_candidates = self.research.access.retrieve(

            topic,

            vector,

            base_scope,

            k=20
        )

        general_candidates = (
            self.resources.retrieval.filter_evidence(
                general_candidates,
                scope
            )
        )

        supporting = rank_substantive(
            general_candidates,
            terms
        )


        # C. Bounded evidence selection.

        selected = []

        seen_ids = set()
        seen_pages = set()

        def add_candidates(candidates, limit):

            for chunk in candidates:

                if len(selected) >= limit:
                    break

                cid = chunk["chunk_id"]
                key = page_key(chunk)

                if cid in seen_ids or key in seen_pages:
                    continue

                selected.append(chunk)

                seen_ids.add(cid)
                seen_pages.add(key)

        # Reserve up to three initial evidence slots
        # for substantive management commentary.

        add_candidates(preferred, 3)

        # Fill the remaining slots with supporting evidence.

        add_candidates(supporting, 5)

        # If additional supporting evidence is unavailable,
        # allow other relevant transcript passages.

        add_candidates(preferred, 5)


        # D. Preserve the independent preparation and integrity gate.

        return self._prepare_evidence(

            question,

            scope,

            selected
        )

