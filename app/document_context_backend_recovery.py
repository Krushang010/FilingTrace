"""Resolve document follow-ups before invoking existing research."""

from functools import wraps
from fastapi import HTTPException

from app.session_vector_backend_recovery import create_vector_backend

from app.orchestration.document_context import (
    resolve,
    frame_from_history
)


def bind_document_context(api):

    matches = [
        route
        for route in api.routes
        if getattr(route, "path", None) == "/documents/ask"
        and "POST" in getattr(route, "methods", set())
    ]

    if len(matches) != 1:
        raise RuntimeError(
            "Unexpected document research endpoint contract"
        )

    route = matches[0]

    original = route.endpoint

    if route.dependant.call is not original:
        raise RuntimeError("Unexpected endpoint binding")

    store = api.state.research_store
    registry = api.state.sessions
    research = api.state.document_research_service

    @wraps(original)
    def contextual_endpoint(body, x_session_id):

        # Preserve summarization and independent questions.
        if body.summarize:

            return original(
                body,
                x_session_id
            )

        initial = resolve(body.question, None)

        if initial["action"] == "unchanged":

            return original(
                body,
                x_session_id
            )

        try:

            state = store.load(x_session_id)

        except KeyError:

            # Existing endpoint retains authorization responsibility.
            return original(
                body,
                x_session_id
            )

        frame = frame_from_history(
            state,
            body.package_sha256
        )

        decision = resolve(
            body.question,
            frame
        )

        if decision["action"] == "clarification":

            # Preserve normal admission and document authorization.
            with registry.lease(x_session_id) as session:

                try:

                    research.evidence.load(
                        x_session_id,
                        body.package_sha256
                    )

                except KeyError:

                    raise HTTPException(
                        404,
                        "Session document unavailable"
                    ) from None

                session._clear_active()

                return {
                    "status": "clarification",
                    "intent": "document_research",
                    "resolved_question": body.question,
                    "message": decision["message"],
                    "response": None,
                    "orchestration": {
                        "known_llm_tokens": 0,
                        "provider_attempts": 0,
                        "unknown_usage_attempts": 0,
                        "retries_used": 0
                    }
                }

        # The HTTP request remains unchanged, preserving the
        # user's original question in persistent chat history.

        resolved_body = body.model_copy(
            update={
                "question": decision["question"]
            }
        )

        return original(
            resolved_body,
            x_session_id
        )

    # Preserve FastAPI dependencies and surrounding middleware.
    route.endpoint = contextual_endpoint
    route.dependant.call = contextual_endpoint

    return api


def create_document_context_backend(application, **options):

    api = create_vector_backend(
        application,
        **options
    )

    return bind_document_context(api)
