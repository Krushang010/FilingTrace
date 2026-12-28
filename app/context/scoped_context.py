
"""Scope-safe context packing and evidence preservation."""

from copy import deepcopy

import json
import re

from app.storage.frozen_data import evidence_hash

from app.retrieval.service import EvidenceIntegrityError

from app.retrieval.knowledge_access import (
    SourceScope,
    ScopedKnowledgeAccess
)

from app.context.service import relevance_score


class ContextBudgetError(ValueError):

    pass


SOURCE_FIELDS = (

    "company",

    "source",

    "source_sha256",

    "document_type",

    "document_period_end",

    "publication_date",

    "issuer_continuity_verified"
)


def render(evidence):

    sources = []

    ids = {}

    blocks = []

    for chunk in evidence:

        metadata = chunk["metadata"]

        source = {
            key: metadata[key]
            for key in SOURCE_FIELDS
            if key in metadata
        }

        key = json.dumps(
            source,
            sort_keys=True,
            ensure_ascii=False
        )

        # A filename alone must not merge
        # potentially different document revisions.

        if not metadata.get("source_sha256"):

            key += "|" + chunk["chunk_id"]

        if key not in ids:

            ids[key] = f"D{len(ids) + 1}"

            sources.append({
                "source_id": ids[key],
                **source
            })

        blocks.append({

            "evidence_id": chunk["evidence_id"],

            "chunk_id": chunk["chunk_id"],

            "source_id": ids[key],

            "text": chunk["text"],

            "provenance": {
                k: v
                for k, v in metadata.items()
                if k not in SOURCE_FIELDS
            }
        })

    return json.dumps(

        {
            "sources": sources,
            "evidence": blocks
        },

        ensure_ascii=False,

        separators=(",", ":"),

        allow_nan=False
    )


def table_header(text):

    # Recognize rectangular Markdown tables.
    # Do not repair, rewrite or infer missing values.

    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip().startswith("|")
    ]

    if len(lines) < 3:

        return None

    if any(
        not line.endswith("|")
        or r"\|" in line
        for line in lines
    ):

        return None

    rows = [

        tuple(
            cell.strip()
            for cell in line[1:-1].split("|")
        )

        for line in lines
    ]

    if (

        len(rows[0]) < 2

        or any(
            len(row) != len(rows[0])
            for row in rows
        )
    ):

        return None

    if not all(
        re.fullmatch(r":?-{3,}:?", cell)
        for cell in rows[1]
    ):

        return None

    return rows[0]


def relationship(chunk):

    metadata = chunk["metadata"]

    sha = metadata.get("source_sha256")

    # No revision-specific expansion without
    # an explicit source fingerprint.

    if (

        not isinstance(sha, str)

        or not re.fullmatch(r"[0-9a-f]{64}", sha)
    ):

        return None

    identity = (

        metadata["company"],

        metadata.get("source"),

        sha,

        metadata["document_type"]
    )

    turn = metadata.get("parent_turn_id")

    if (

        metadata["document_type"] == "earnings_transcript"

        and isinstance(turn, str)

        and turn
    ):

        match = re.fullmatch(

            re.escape(turn) + r"::passage_([1-9][0-9]*)",

            chunk["chunk_id"]
        )

        if match:

            return (
                (
                    "turn",
                    *identity,
                    turn,
                    metadata.get("speaker")
                ),
                int(match[1])
            )

    parent = metadata.get("parent_id")

    if (

        isinstance(parent, str)

        and parent

        and metadata.get("content_type") == "financial_table"
    ):

        header = table_header(chunk["text"])

        if (

            header is not None

            and type(metadata.get("page")) is int
        ):

            return (
                (
                    "table",
                    *identity,
                    parent,
                    metadata["page"],
                    header
                ),
                None
            )

    return None


class ScopedContextService:

    """
    Internal context service using trusted searchable evidence.

    Full parent documents are not automatically citable.
    """

    def __init__(self, knowledge_base, access):

        if (

            not isinstance(access, ScopedKnowledgeAccess)

            or access._retrieval._vectors is not knowledge_base.vectors

            or access._trusted != knowledge_base.trusted_chunk_hashes

            or tuple(
                c["chunk_id"] for c in knowledge_base.corpus
            ) != access._ids
        ):

            raise EvidenceIntegrityError(
                "Knowledge/context binding mismatch"
            )

        self._access = access

        self._trusted = dict(access._trusted)

        self._records = {

            c["chunk_id"]: c

            for c in knowledge_base.corpus
        }

        self._groups = {}

        self._links = {}

        for cid, chunk in self._records.items():

            self._validate(chunk)

            link = relationship(chunk)

            if link:

                key, number = link

                self._links[cid] = link

                self._groups.setdefault(
                    key, []
                ).append((cid, number))


    @classmethod
    def from_resources(cls, resources):

        return cls(

            resources.knowledge_base,

            ScopedKnowledgeAccess.from_resources(resources)
        )


    def _validate(self, chunk):

        cid = chunk.get("chunk_id")

        if (

            cid not in self._trusted

            or evidence_hash(chunk) != self._trusted[cid]
        ):

            raise EvidenceIntegrityError(
                "Unknown or altered context evidence"
            )


    def _neighbors(self, anchors, allowed):

        candidates = set()

        for cid in anchors:

            if cid not in self._links:

                continue

            key, number = self._links[cid]

            for other, other_number in self._groups[key]:

                if other in allowed and other not in anchors:

                    # Table siblings or immediately adjacent
                    # passages within the same speaker turn.

                    if (

                        key[0] == "table"

                        or abs(number - other_number) == 1
                    ):

                        candidates.add(other)

        return candidates


    def build(

        self,

        question,

        chunks,

        scope,

        *,

        max_chars=20000,

        max_evidence=20,

        max_added=2
    ):

        if (

            not isinstance(question, str)

            or not question.strip()

            or not isinstance(scope, SourceScope)

            or not isinstance(chunks, (list, tuple))

            or type(max_chars) is not int

            or max_chars <= 0

            or type(max_evidence) is not int

            or not 1 <= max_evidence <= 20

            or type(max_added) is not int

            or not 0 <= max_added <= 20
        ):

            raise ValueError(
                "Invalid context request or budget"
            )

        if len(chunks) > max_evidence:

            raise ContextBudgetError(
                "Mandatory evidence exceeds count budget"
            )

        allowed = set(
            self._access.inventory(scope)
        )

        evidence = []

        anchor_ids = set()

        assigned = set()

        # Validate every mandatory evidence unit.

        for chunk in chunks:

            if not isinstance(chunk, dict):

                raise EvidenceIntegrityError(
                    "Invalid evidence record"
                )

            self._validate(chunk)

            cid = chunk["chunk_id"]

            if cid not in allowed or cid in anchor_ids:

                raise EvidenceIntegrityError(
                    "Out-of-scope or duplicate context evidence"
                )

            anchor_ids.add(cid)

            # Preserve existing citation identifiers.

            if "evidence_id" in chunk:

                eid = chunk["evidence_id"]

                if (

                    not isinstance(eid, str)

                    or not re.fullmatch(r"E[1-9][0-9]*", eid)

                    or eid in assigned
                ):

                    raise EvidenceIntegrityError(
                        "Invalid or duplicate citation"
                    )

                assigned.add(eid)

        def next_id():

            n = 1

            while f"E{n}" in assigned:

                n += 1

            return f"E{n}"

        for chunk in chunks:

            item = deepcopy(chunk)

            if "evidence_id" not in item:

                item["evidence_id"] = next_id()

                assigned.add(item["evidence_id"])

            evidence.append(item)

        context = render(evidence)

        # Never silently truncate mandatory evidence.

        if len(context) > max_chars:

            raise ContextBudgetError(
                "Mandatory evidence exceeds character budget"
            )

        # Exact-page requests receive no optional expansion.

        candidates = (

            []

            if scope.allowed_pdf_pages is not None or not max_added

            else sorted(

                self._neighbors(anchor_ids, allowed),

                key=lambda cid: (
                    -relevance_score(
                        question,
                        self._records[cid]["text"]
                    ),
                    cid
                )
            )
        )

        added = []

        omitted = []

        for cid in candidates:

            if (

                len(added) >= max_added

                or len(evidence) >= max_evidence
            ):

                omitted.append(cid)

                continue

            item = deepcopy(self._records[cid])

            self._validate(item)

            item["evidence_id"] = next_id()

            proposed = render(evidence + [item])

            # Evaluate the complete serialized context,
            # including provenance and citation overhead.

            if len(proposed) > max_chars:

                omitted.append(cid)

                continue

            assigned.add(item["evidence_id"])

            evidence.append(item)

            context = proposed

            added.append(cid)

        return {

            "evidence": evidence,

            "context": context,

            "anchor_ids": [
                c["chunk_id"] for c in chunks
            ],

            "added_ids": added,

            "omitted_optional_ids": omitted,

            "context_chars": len(context),

            "max_chars": max_chars,

            "max_evidence": max_evidence,

            "parent_documents_expanded": 0
        }
