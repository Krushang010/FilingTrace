"""Search by meaning: Qdrant, a vector database, in a folder of the chat on this computer.

In:  the pieces of one PDF, and a question as a vector
Out: the pieces that are nearest in meaning, best first. BM25 (the words) and RRF (joining both orders) stay as they were

Each PDF of each chat has its own index, in <chat>/qv2. So nothing of another PDF, company or chat is ever in it, and deleting the chat deletes it.
The vectors are also in the saved embeddings of the chat. If the index is lost, it is filled again from there, without paying.
Way back: the line VECTOR_SEARCH=numpy in .env, then start again.
"""
import logging
import time
from copy import deepcopy
from types import SimpleNamespace

import numpy as np
from qdrant_client import models
from rank_bm25 import BM25Okapi

from app.retrieval.service import EvidenceIntegrityError, RetrievalService, enforce_source_scope, financial_tokenize, hybrid_ranking_64
from app.storage.session_vector_store_v2 import SessionVectorStore

LOG = logging.getLogger(__name__)
ENGINE = "qdrant"                                    # or "numpy": the way before 31 December 2026
DEPTH = 20                                           # RRF looks at the best 20 of each order


class QdrantIndex:
    """The index of one PDF. Open while one question is answered, then closed: the folder can be open only once."""

    def __init__(self, root, chat, package, configuration, pieces, embed):
        self.store = SessionVectorStore(root, chat, package, configuration)
        try:
            self.known = self.store._describe(pieces)        # point -> (what is stored with it, the text)
            self.points = list(self.known)
            self.place = {p: i for i, p in enumerate(self.points)}
            have = self.stored()
            old = [p for p, payload in have.items() if payload != self.known[p][0]]
            if old:                                  # a scan was read again: its text is new, so its vector must be too
                self.store.client.delete(self.store.COLLECTION, models.PointIdsList(points=old), wait=True)
            missing = [self.known[p][1] for p in self.points if p not in have or p in old]
            vectors = dict(zip(missing, embed(missing))) if missing else {}      # from the saved embeddings. Only a new text costs something
            if missing:
                self.store.ensure(pieces, lambda texts: np.stack([vectors[t] for t in texts]))
            self.only_these = self.store.count() == len(self.points)
        except BaseException:
            self.store.close()
            raise
        self.added, self.reused, self.searches, self.seconds = len(missing), len(self.points) - len(missing), 0, 0.0

    def stored(self):
        out = {}
        for n in range(0, len(self.points), 256):
            out.update({str(r.id): r.payload for r in self.store.client.retrieve(self.store.COLLECTION, ids=self.points[n:n + 256], with_payload=True, with_vectors=False)})
        return out

    def nearest(self, vector, allowed, k=DEPTH):
        """The numbers of the k nearest pieces, by Qdrant. allowed: the pieces that may be searched."""
        start = time.perf_counter()
        some = None if self.only_these and len(allowed) == len(self.points) else models.Filter(must=[models.HasIdCondition(has_id=[self.points[i] for i in allowed])])
        hits = self.store.client.query_points(self.store.COLLECTION, query=self.store._vector(vector).tolist(), query_filter=some, limit=k, with_payload=True, with_vectors=False).points
        if len(hits) != min(k, len(allowed)) or any(h.payload != self.known[str(h.id)][0] for h in hits):
            raise RuntimeError("The answer of Qdrant does not fit this PDF")
        self.searches, self.seconds = self.searches + 1, self.seconds + time.perf_counter() - start
        return [n for _, n in sorted((-h.score, self.place[str(h.id)]) for h in hits)]

    def close(self):
        self.store.close()


class HybridSearch(RetrievalService):
    """The app's hybrid search with the order by meaning from Qdrant. It holds no vectors itself, so NumPy cannot answer in its place."""

    def __init__(self, pieces, index):
        self._corpus, self._index, self._vectors = deepcopy(pieces), {p["chunk_id"]: i for i, p in enumerate(pieces)}, None
        if len(self._index) != len(pieces):
            raise EvidenceIntegrityError("Two pieces have the same name")
        self._bm25, self.index = BM25Okapi([financial_tokenize(p["text"]) for p in self._corpus]), index

    def retrieve(self, query, vector, scope, k=5):
        """The same rules and the same steps as RetrievalService.retrieve."""
        if "allowed_pdf_pages" in scope or "source_sha256" in scope:      # a limit to some pages must never be lost on the way
            raise EvidenceIntegrityError("Use select_exact_page for exact-page requests")
        vector = np.asarray(vector)
        if vector.shape != (self.index.store.dimensions,):
            raise ValueError("Invalid query embedding shape")
        if vector.dtype != np.float32:
            raise ValueError("Invalid query embedding dtype")
        if not np.isfinite(vector).all():
            raise ValueError("Invalid query embedding values")
        if not isinstance(k, int) or isinstance(k, bool) or k <= 0:
            raise ValueError("k must be a positive integer")
        allowed = np.array([self._index[c["chunk_id"]] for c in enforce_source_scope(self._corpus, {**scope, "accounting_basis": None})], dtype=int)
        if not len(allowed):
            return []
        meaning = self.index.nearest(vector, allowed)
        words = allowed[np.argsort(-self._bm25.get_scores(financial_tokenize(query))[allowed])]
        return deepcopy(enforce_source_scope([self._corpus[i] for i in hybrid_ranking_64(meaning, words)[:20]], scope)[:k])

    def diagnostics(self):
        return dict(indexed_chunks=len(self._corpus), embedding_shape=[len(self._corpus), self.index.store.dimensions], engine="qdrant", bm25_initialized=True)


def with_numpy(pieces, embed):
    """The way before: every vector in memory. For the comparison, for the way back, and if Qdrant cannot be opened."""
    vectors = np.array(embed([p["text"] for p in pieces]))
    vectors.setflags(write=False)
    return RetrievalService(SimpleNamespace(corpus=pieces, vectors=vectors, index_by_id={p["chunk_id"]: i for i, p in enumerate(pieces)}))
