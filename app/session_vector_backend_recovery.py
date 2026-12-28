"""Integrate persistent Qdrant retrieval without replacing research logic."""

from contextvars import ContextVar
from functools import wraps
from copy import deepcopy

from app.financial_synthesis_backend_recovery import create_synthesis_backend
from app.storage.session_vector_store_v2 import SessionVectorStore


def bind_session_vectors(research):

    if getattr(research, "_session_vectors_bound", False):
        raise RuntimeError("Vector retrieval already configured")

    original_research = research.research

    scope = ContextVar(
        "authorized_document_vector_scope",
        default=None
    )

    @wraps(original_research)
    def scoped_research(
        session_id,
        package_sha256,
        *args,
        **kwargs
    ):

        token = scope.set(
            (session_id, package_sha256)
        )

        try:
            return original_research(
                session_id,
                package_sha256,
                *args,
                **kwargs
            )
        finally:
            scope.reset(token)

    def retrieve(service, chunks, question, k):

        current = scope.get()

        if current is None:
            raise RuntimeError(
                "Document retrieval has no authorized research scope"
            )

        session_id, package_sha256 = current

        if not chunks:
            return []

        query_vector = None

        def embed_missing(texts):

            nonlocal query_vector

            # Combine the first missing document batch with
            # the query where possible to avoid extra provider calls.

            if query_vector is None:

                vectors = service.embed(
                    list(texts) + [question],
                    stage="session_document_retrieval"
                )

                query_vector = vectors[-1]

                return vectors[:-1]

            return service.embed(
                texts,
                stage="session_document_retrieval"
            )

        with SessionVectorStore(
            research.root,
            session_id,
            package_sha256,
            service.cache.configuration()
        ) as store:

            store.ensure(
                chunks,
                embed_missing
            )

            # Warm index: only embed the question.
            # Existing query embeddings are reused by the cache.

            if query_vector is None:

                query_vector = service.embed(
                    [question],
                    stage="session_document_retrieval"
                )[0]

            dense_results = store.rank(
                chunks,
                query_vector,
                k=len(chunks)
            )

        dense_order = [
            result["position"]
            for result in dense_results
        ]

        # Preserve existing lexical retrieval behaviour.

        query_terms = research._tokens(question)

        lexical_scores = [
            len(
                query_terms
                & research._tokens(chunk["text"])
            )
            for chunk in chunks
        ]

        lexical_order = sorted(
            range(len(chunks)),
            key=lambda i: (-lexical_scores[i], i)
        )

        # Preserve existing reciprocal rank fusion.

        ranks = [0.0] * len(chunks)

        for rank, index in enumerate(dense_order, 1):
            ranks[index] += 1 / (60 + rank)

        for rank, index in enumerate(lexical_order, 1):
            ranks[index] += 1 / (60 + rank)

        order = sorted(
            range(len(chunks)),
            key=lambda i: (-ranks[i], i)
        )[:k]

        selected = [
            deepcopy(chunks[i])
            for i in order
        ]

        for i, item in enumerate(selected, 1):
            item["evidence_id"] = f"E{i}"

        return selected

    research.research = scoped_research
    research._retrieve = retrieve
    research._session_vectors_bound = True

    return scope


def create_vector_backend(application, **options):

    api = create_synthesis_backend(
        application,
        **options
    )

    research = api.state.document_research_service

    api.state.document_vector_scope = bind_session_vectors(
        research
    )

    return api
