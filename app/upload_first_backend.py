
"""Release 1 upload-first research boundary."""

from fastapi import Header

from app.api import AskRequest
from app.research_policy import conversation_message
from app.orchestration.intent_router import FinancialIntentRouter
from app.persistent_backend_v4 import create_persistent_backend


def create_upload_first_backend(application, **options):

    api = create_persistent_backend(application, **options)

    registry = api.state.sessions

    # Locate the existing mounted core API.
    # Preserve its request validation and body limits.

    from starlette.routing import Mount

    matches = []
    visited = set()

    def discover_core(application, depth=0):

        if id(application) in visited:
            return

        visited.add(id(application))

        router = getattr(application, "router", None)

        if router is None:
            return

        for route in router.routes:

            path = getattr(route, "path", None)
            methods = getattr(route, "methods", None) or set()

            if path == "/ask" and "POST" in methods:

                matches.append(application)

                print(
                    f"Research API located at mount depth {depth}"
                )

            if isinstance(route, Mount):

                discover_core(route.app, depth + 1)

    discover_core(api)

    print("Matching research APIs:", len(matches))

    if len(matches) != 1:
        raise RuntimeError("Unexpected core API contract")

    core = matches[0]

    core.router.routes[:] = [
        route for route in core.router.routes
        if not (
            getattr(route, "path", None) == "/ask"
            and "POST" in getattr(route, "methods", set())
        )
    ]

    @core.post("/ask")
    def ask_without_document(
        body: AskRequest,
        x_session_id: str = Header()
    ):

        with registry.lease(x_session_id):

            message = conversation_message(body.question)

            if message is not None:

                status = "non_research"
                route = "conversation"

            else:

                decision = FinancialIntentRouter().route(
                    body.question,
                    has_context=False,
                    attachment_status="none"
                )

                if decision.route == "external_unavailable":

                    status = "external_unavailable"
                    route = "external_unavailable"

                    message = (
                        "Live market data and web search "
                        "are not available in Release 1."
                    )

                elif decision.route == "out_of_scope":

                    status = "out_of_scope"
                    route = "out_of_scope"
                    message = decision.message

                else:

                    status = "clarification"
                    route = "clarification"

                    message = (
                        "Please upload or select a financial PDF "
                        "in this chat to begin research."
                    )

            # Global research is deliberately never invoked here.

            return {
                "status": status,
                "message": message,
                "response": None,
                "orchestration": {
                    "route": route,
                    "method": "deterministic",
                    "known_llm_tokens": 0,
                    "provider_attempts": 0,
                    "retries_used": 0,
                    "unknown_usage_attempts": 0
                }
            }

    return api
