"""Attach deterministic document calculations to cited answers."""

from functools import wraps

from app.document_context_backend_recovery import (
    create_document_context_backend
)

from app.financial.document_calculation_v2 import (
    supported_question,
    calculate_document_revenue_growth
)


def create_calculation_backend(application, **options):

    from app.observability_v3 import STAGES
    STAGES.update({"session_document_summary_map", "document_summary_reduce",
                   "session_document_qa", "session_document_retrieval"})
    api = create_document_context_backend(
        application,
        **options
    )

    routes = [
        route
        for route in api.routes
        if getattr(route, "path", None) == "/documents/ask"
        and "POST" in getattr(route, "methods", set())
    ]

    if len(routes) != 1:
        raise RuntimeError("Unexpected document endpoint contract")

    route = routes[0]

    original = route.endpoint

    if route.dependant.call is not original:
        raise RuntimeError("Unexpected endpoint binding")

    @wraps(original)
    def calculation_endpoint(body, x_session_id):

        result = original(body, x_session_id)

        response = result.get("response")

        question = (
            result.get("resolved_question")
            or body.question
        )

        if (
            isinstance(response, dict)
            and not body.summarize
            and supported_question(question)
        ):

            response["document_calculation"] = (
                calculate_document_revenue_growth(
                    question,
                    response
                )
            )

        return result

    route.endpoint = calculation_endpoint
    route.dependant.call = calculation_endpoint

    @api.get("/")
    def service_root():
        return {
            "service": "Financial Intelligence backend",
            "health": "/health", "metrics": "/metrics",
            "message": "Open the Streamlit research or monitoring URL printed by deployment."
        }
    api.router.routes.insert(0, api.router.routes.pop())

    return api
