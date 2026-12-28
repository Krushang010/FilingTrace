"""Production backend with structured conversational intelligence."""

from app.document_backend_v2 import create_observed_document_backend

from app.orchestration.session_v4 import IntelligentResearchSessionV4


def create_release_backend(application, **options):

    api = create_observed_document_backend(
        application,
        **options
    )

    registry = api.state.sessions

    if registry._entries:
        raise RuntimeError(
            "Session orchestration must be configured "
            "before accepting requests."
        )

    registry.factory = lambda: IntelligentResearchSessionV4(
        application
    )

    return api

