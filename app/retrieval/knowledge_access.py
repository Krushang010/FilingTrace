
"""Explicit source constraints over a trusted knowledge snapshot."""

from dataclasses import dataclass
from datetime import date
from copy import deepcopy

import re
import numpy as np

from app.storage.frozen_data import evidence_hash

from app.retrieval.service import (
    RetrievalService,
    EvidenceIntegrityError,
    financial_tokenize,
    hybrid_ranking_64
)

from app.ingestion.registry import SUPPORTED_DOCUMENT_TYPES


def require(condition, message):

    if not condition:

        raise EvidenceIntegrityError(message)


def valid_text(value):

    return (
        isinstance(value, str)
        and bool(value)
        and value == value.strip()
    )


def valid_hash(value):

    return (
        isinstance(value, str)
        and re.fullmatch(r"[0-9a-f]{64}", value) is not None
    )


def valid_pages(values):

    return (
        isinstance(values, (tuple, list))
        and bool(values)
        and all(type(n) is int and n > 0 for n in values)
        and len(values) == len(set(values))
    )


@dataclass(frozen=True)
class SourceScope:

    company: str

    document_types: tuple = ()

    source_name: str | None = None

    source_sha256: str | None = None

    document_period_end: str | None = None

    publication_date: str | None = None

    allowed_pdf_pages: tuple | None = None


    def __post_init__(self):

        require(
            valid_text(self.company),
            "Explicit company required"
        )

        require(
            isinstance(self.document_types, (list, tuple))
            and all(
                isinstance(t, str)
                and t in SUPPORTED_DOCUMENT_TYPES
                for t in self.document_types
            ),
            "Invalid document type"
        )

        require(
            len(self.document_types) == len(set(self.document_types)),
            "Duplicate document types"
        )

        object.__setattr__(
            self,
            "document_types",
            tuple(self.document_types)
        )

        if self.source_name is not None:

            require(
                valid_text(self.source_name),
                "Invalid source name"
            )

        if self.source_sha256 is not None:

            require(
                valid_hash(self.source_sha256),
                "Invalid source fingerprint"
            )

        for value in (
            self.document_period_end,
            self.publication_date
        ):

            if value is not None:

                require(
                    isinstance(value, str)
                    and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value),
                    "Invalid source date"
                )

                try:

                    date.fromisoformat(value)

                except ValueError as exc:

                    raise EvidenceIntegrityError(
                        "Invalid source date"
                    ) from exc

        if self.allowed_pdf_pages is not None:

            require(
                valid_pages(self.allowed_pdf_pages)
                and self.source_sha256 is not None,
                "Page scope requires verified source fingerprint and pages"
            )

            object.__setattr__(
                self,
                "allowed_pdf_pages",
                tuple(self.allowed_pdf_pages)
            )


class ScopedKnowledgeAccess:

    """
    Trusted internal knowledge-access service.

    Does not activate documents or authorize public answers.
    Reuses the existing retrieval indexes.
    """

    def __init__(
        self,
        knowledge_base,
        retrieval,
        page_registry=()
    ):

        require(
            isinstance(retrieval, RetrievalService),
            "Invalid retrieval service"
        )

        require(
            retrieval._vectors is knowledge_base.vectors
            and not retrieval._vectors.flags.writeable
            and retrieval._index == knowledge_base.index_by_id
            and retrieval._bm25.corpus_size == len(retrieval._corpus)
            and len(retrieval._corpus) == len(knowledge_base.corpus),

            "Knowledge and retrieval binding mismatch"
        )

        self._retrieval = retrieval

        self._trusted = dict(
            knowledge_base.trusted_chunk_hashes
        )

        self._metadata = []

        ids = []

        for i, chunk in enumerate(retrieval._corpus):

            cid = chunk["chunk_id"]

            require(

                cid == knowledge_base.corpus[i]["chunk_id"]

                and retrieval._index.get(cid) == i

                and self._trusted.get(cid) == evidence_hash(chunk)

                and self._trusted.get(cid) == evidence_hash(
                    knowledge_base.corpus[i]
                ),

                "Untrusted or misaligned snapshot evidence"
            )

            ids.append(cid)

            self._metadata.append(
                deepcopy(chunk["metadata"])
            )

        require(
            len(ids) == len(set(ids))
            and set(ids) == set(self._trusted),

            "Snapshot inventory mismatch"
        )

        self._ids = tuple(ids)

        self._pages = {}

        for record in page_registry:

            key = (
                record["company"],
                record["source_sha256"]
            )

            require(
                valid_text(record["company"])

                and valid_hash(record["source_sha256"])

                and valid_text(record["source"])

                and record["document_type"] in SUPPORTED_DOCUMENT_TYPES

                and valid_pages(record["verified_physical_pages"])

                and key not in self._pages,

                "Invalid page authorization registry"
            )

            self._pages[key] = deepcopy(record)


    @classmethod
    def from_resources(cls, resources):

        return cls(
            resources.knowledge_base,
            resources.retrieval,
            resources.page_registry()
        )


    def _eligible(self, scope):

        require(
            isinstance(scope, SourceScope),
            "Explicit SourceScope required"
        )

        authority = None

        if scope.allowed_pdf_pages is not None:

            authority = self._pages.get(
                (scope.company, scope.source_sha256)
            )

            require(

                authority is not None

                and set(scope.allowed_pdf_pages)
                    <= set(authority["verified_physical_pages"])

                and (
                    not scope.document_types
                    or authority["document_type"] in scope.document_types
                )

                and (
                    scope.source_name is None
                    or scope.source_name == authority["source"]
                ),

                "Page scope not authorized"
            )

        positions = []

        for i, meta in enumerate(self._metadata):

            if meta.get("company") != scope.company:

                continue

            if (
                scope.document_types
                and meta.get("document_type") not in scope.document_types
            ):

                continue

            constraints = (

                ("source", scope.source_name),

                ("source_sha256", scope.source_sha256),

                ("document_period_end", scope.document_period_end),

                ("publication_date", scope.publication_date)
            )

            if any(
                value is not None and meta.get(field) != value
                for field, value in constraints
            ):

                continue

            if authority is not None:

                if (

                    meta.get("source") != authority["source"]

                    or meta.get("document_type") != authority["document_type"]

                    or type(meta.get("page")) is not int

                    or meta["page"] not in scope.allowed_pdf_pages

                    or meta.get("exact_page_authorized") is False
                ):

                    continue

                spans = meta.get("pages")

                if spans is not None and (

                    not valid_pages(spans)

                    or not set(spans) <= set(scope.allowed_pdf_pages)
                ):

                    continue

            positions.append(i)

        return positions


    def _checked(self, positions):

        result = []

        for i in positions:

            chunk = self._retrieval._corpus[i]

            require(
                chunk["chunk_id"] == self._ids[i]

                and evidence_hash(chunk)
                    == self._trusted[self._ids[i]],

                "Evidence changed after snapshot binding"
            )

            result.append(
                deepcopy(chunk)
            )

        return result


    def inventory(self, scope):

        return tuple(
            c["chunk_id"]

            for c in self._checked(
                self._eligible(scope)
            )
        )


    def select_pages(self, scope):

        require(
            isinstance(scope, SourceScope)
            and scope.allowed_pdf_pages is not None,

            "Explicit authorized page scope required"
        )

        return self._checked(
            self._eligible(scope)
        )


    def retrieve(self, query, vector, scope, k=5):

        require(
            isinstance(scope, SourceScope)
            and scope.allowed_pdf_pages is None,

            "Use select_pages for exact-page requests"
        )

        if not isinstance(query, str) or not query.strip():

            raise ValueError("Invalid retrieval query")

        v = np.asarray(vector)

        r = self._retrieval

        if (

            v.shape != (r._vectors.shape[1],)

            or v.dtype != r._vectors.dtype

            or not np.isfinite(v).all()

            or not np.any(v)

            or type(k) is not int

            or not 1 <= k <= 20
        ):

            raise ValueError(
                "Invalid retrieval vector or result budget"
            )

        # Apply all source restrictions before ranking.

        allowed = np.asarray(
            self._eligible(scope),
            dtype=int
        )

        if not len(allowed):

            return []

        # Reuse existing dense and sparse indexes.

        dense = allowed[
            np.argsort(
                -(r._vectors[allowed] @ v)
            )
        ]

        sparse = allowed[
            np.argsort(
                -r._bm25.get_scores(
                    financial_tokenize(query)
                )[allowed]
            )
        ]

        ranked = hybrid_ranking_64(
            dense,
            sparse
        )[:k]

        return self._checked(ranked)
