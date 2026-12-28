"""Validated System V2 retrieval service."""

from copy import deepcopy

import re
import numpy as np
from rank_bm25 import BM25Okapi


class EvidenceIntegrityError(RuntimeError):
    """Raised when evidence restrictions cannot be enforced."""

def financial_tokenize(text):
    text = text.casefold()
    text = re.sub(
        r"\bq([1-4])[\s-]*fy[\s-]*(\d{2,4})\b",
        r"q\1fy\2", text
    )

    tokens = re.findall(
        r"\d+(?:,\d{3})*(?:\.\d+)?%?|"
        r"[a-z0-9]+(?:[-/][a-z0-9]+)*",
        text
    )

    replacements = {
        "inventories": "inventory",
        "valued": "value",
        "valuation": "value",
        "guiding": "guidance",
        "guide": "guidance",
        "year-on-year": "yoy",
        "quarter-on-quarter": "qoq"
    }

    tokens = [
        replacements.get(
            t, t.replace(",", "") if re.match(r"^\d", t) else t
        )
        for t in tokens
    ]

    for phrase, alias in {
        "profit after tax": "pat",
        "earnings per share": "eps",
        "year on year": "yoy",
        "quarter on quarter": "qoq"
    }.items():
        if phrase in text:
            tokens.append(alias)

    return tokens

def hybrid_ranking_64(dense_rank, sparse_rank, depth=20, k=60):

    scores = {}

    for ranking in [dense_rank, sparse_rank]:

        for rank, idx in enumerate(ranking[:depth], start=1):

            scores[idx] = scores.get(idx, 0) + 1 / (k + rank)

    return sorted(scores, key=scores.get, reverse=True)

def get_accounting_basis_116c(chunk):

    heading = (
        chunk["text"].split("\n", 1)[0]
    ).lower()

    if "standalone financial statements" in heading:
        return "standalone"

    if "consolidated financial statements" in heading:
        return "consolidated"

    return "unknown"

def get_document_type_116c(chunk):

    meta = chunk["metadata"]

    dtype = meta["document_type"]

    if "rating" in meta["source"].lower():
        return "rating"

    return dtype

def filter_candidates_116c(chunks, constraints):

    filtered = list(chunks)

    document_types = constraints["document_types"]
    basis = constraints["accounting_basis"]

    # Document-specific filtering
    if document_types:

        filtered = [
            c for c in filtered
            if get_document_type_116c(c) in document_types
        ]

    # Accounting-basis filtering
    if basis:

        matching = [
            c for c in filtered
            if get_accounting_basis_116c(c) == basis
        ]

        unknown = [
            c for c in filtered
            if get_accounting_basis_116c(c) == "unknown"
        ]

        # Prefer explicitly matching evidence.
        # Retain unknown-basis evidence as fallback.
        # Exclude explicitly incompatible evidence.

        filtered = matching + unknown

    return filtered

def extract_constraints_116c(question):

    text = question.lower()

    document_types = set()

    if "annual report" in text:
        document_types.add("annual_report")

    if "presentation" in text:
        document_types.add("investor_presentation")

    if "earnings call" in text or "conference call" in text:
        document_types.add("earnings_transcript")

    if "rating update" in text or "rating withdrawal document" in text:
        document_types.add("rating")

    basis = None

    if "standalone" in text and "consolidated" not in text:
        basis = "standalone"

    elif "consolidated" in text and "standalone" not in text:
        basis = "consolidated"

    return {
        "document_types": document_types,
        "accounting_basis": basis
    }

def explicit_source_123b(question):

    text = question.casefold()

    if "solely" in text:

        if "rating" in text:
            return "rating_update"

        if "presentation" in text:
            return "investor_presentation"

    return None

def build_source_scope(question, company):

    constraints = extract_constraints_116c(question)

    return {
        "company": company,
        "document_types": constraints["document_types"],
        "accounting_basis": constraints["accounting_basis"],
        "explicit_source": explicit_source_123b(question)
    }

def enforce_source_scope(chunks, scope):

    candidates = [
        c for c in chunks
        if c["metadata"]["company"] == scope["company"]
    ]

    explicit = scope["explicit_source"]

    if explicit:
        candidates = [
            c for c in candidates
            if c["metadata"]["document_type"] == explicit
        ]

    return filter_candidates_116c(
        candidates,
        {
            "document_types": (
                set() if explicit else scope["document_types"]
            ),
            "accounting_basis": scope["accounting_basis"]
        }
    )

base_enforce_scope_176 = enforce_source_scope

def enforce_scope_v2_176(chunks, scope):

    allowed = base_enforce_scope_176(chunks, scope)

    has_page = "allowed_pdf_pages" in scope
    has_source = "source_sha256" in scope

    if not has_page and not has_source:
        return allowed

    # Incomplete restrictions must not become unrestricted.

    if not has_page or not has_source:

        raise EvidenceIntegrityError(
            "Incomplete exact-page scope"
        )

    retained = []

    for chunk in allowed:

        metadata = chunk["metadata"]

        if metadata.get("source_sha256") != scope["source_sha256"]:
            continue

        if metadata.get("page") not in scope["allowed_pdf_pages"]:
            continue

        pages = metadata.get("pages")

        if pages is not None:

            if not isinstance(pages, (list, tuple)):
                continue

            if not set(pages).issubset(
                scope["allowed_pdf_pages"]
            ):
                continue

        retained.append(chunk)

    return retained

class RetrievalService:
    """Validated retrieval over a frozen knowledge base."""

    def __init__(self, knowledge_base):

        self._corpus = deepcopy(
            knowledge_base.corpus
        )

        self._vectors = knowledge_base.vectors

        self._index = dict(
            knowledge_base.index_by_id
        )

        if self._vectors.flags.writeable:

            raise EvidenceIntegrityError(
                "Knowledge base vectors must be read-only"
            )

        if len(self._corpus) != len(self._vectors):

            raise EvidenceIntegrityError(
                "Corpus and vectors are misaligned"
            )

        if self._index != {
            chunk["chunk_id"]: i
            for i, chunk in enumerate(self._corpus)
        }:

            raise EvidenceIntegrityError(
                "Corpus index alignment failed"
            )

        # Initialize once, not once per user query.

        self._bm25 = BM25Okapi([
            financial_tokenize(chunk["text"])
            for chunk in self._corpus
        ])


    def build_scope(self, question, company):

        return build_source_scope(
            question, company
        )


    def filter_evidence(self, chunks, scope):

        # The exact-page wrapper also supports normal
        # scopes when no page restriction is present.

        return deepcopy(
            enforce_scope_v2_176(chunks, scope)
        )


    def select_exact_page(self, scope):

        # Direct selection, without embedding or ranking.

        if (
            "allowed_pdf_pages" not in scope
            or "source_sha256" not in scope
        ):

            raise EvidenceIntegrityError(
                "Complete exact-page scope is required"
            )

        return deepcopy(
            enforce_scope_v2_176(
                self._corpus, scope
            )
        )


    def retrieve(self, query, vector, scope, k=5):

        # Exact-page requests must use their dedicated
        # path rather than silently losing restrictions.

        if (
            "allowed_pdf_pages" in scope
            or "source_sha256" in scope
        ):

            raise EvidenceIntegrityError(
                "Use select_exact_page for exact-page requests"
            )

        vector = np.asarray(vector)

        if vector.shape != (self._vectors.shape[1],):

            raise ValueError(
                "Invalid query embedding shape"
            )

        if vector.dtype != self._vectors.dtype:

            raise ValueError(
                "Invalid query embedding dtype"
            )

        if not np.isfinite(vector).all():

            raise ValueError(
                "Invalid query embedding values"
            )

        if (
            not isinstance(k, int)
            or isinstance(k, bool)
            or k <= 0
        ):

            raise ValueError(
                "k must be a positive integer"
            )

        # Preserve the original FN037 ranking logic.

        ranking_scope = {
            **scope,
            "accounting_basis": None
        }

        eligible = enforce_source_scope(
            self._corpus,
            ranking_scope
        )

        allowed = np.array([
            self._index[chunk["chunk_id"]]
            for chunk in eligible
        ], dtype=int)

        if len(allowed) == 0:

            return []

        dense_scores = (
            self._vectors[allowed] @ vector
        )

        sparse_scores = self._bm25.get_scores(
            financial_tokenize(query)
        )[allowed]

        dense_rank = allowed[
            np.argsort(-dense_scores)
        ]

        sparse_rank = allowed[
            np.argsort(-sparse_scores)
        ]

        ranked = hybrid_ranking_64(
            dense_rank,
            sparse_rank
        )[:20]

        candidates = [
            self._corpus[i]
            for i in ranked
        ]

        selected = enforce_source_scope(
            candidates,
            scope
        )[:k]

        # Protect stored evidence from caller mutation.

        return deepcopy(selected)


    def diagnostics(self):

        return {
            "indexed_chunks": len(self._corpus),
            "embedding_shape": list(self._vectors.shape),
            "embedding_read_only":
                not self._vectors.flags.writeable,
            "bm25_initialized": True,
            "rrf_constant": 60,
            "candidate_depth": 20,
            "standard_scope": "FN020",
            "exact_page_scope": "FN056"
        }
