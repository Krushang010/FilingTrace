"""Release runtime with explicit provider-admission accounting."""

from starlette.middleware import Middleware

from app.integrated_application_v3 import GatewayCompatibleApplication
from app.document_backend_v3 import create_release_backend

from app.observability_v2 import MetricsMiddleware as PreviousMiddleware
from app.observability_v3 import MetricsMiddleware, MetricStore


class ProviderAdmissionRejected(RuntimeError):
    """A provider call was blocked before external submission."""


class AccountedResearchApplication(GatewayCompatibleApplication):

    def _execution_telemetry(self, request, transport):

        telemetry = super()._execution_telemetry(
            request, transport
        )

        rejected = sum(

            event.get("error_type") == "ProviderAdmissionRejected"

            for event in telemetry["api_attempts"]
        )

        unknown = telemetry["unknown_usage_attempts"]

        if rejected > unknown:
            raise RuntimeError("Invalid admission accounting")

        return {

            **telemetry,

            "admission_rejections": rejected,

            "admitted_attempts": (
                telemetry["total_attempts"] - rejected
            ),

            "unknown_usage_attempts": unknown - rejected
        }


def create_accounted_backend(application, **options):

    api = create_release_backend(
        application, **options
    )

    store = MetricStore(options["metrics_path"])

    matches = [

        i for i, middleware in enumerate(api.user_middleware)

        if middleware.cls is PreviousMiddleware
    ]

    if len(matches) != 1:
        raise RuntimeError("Unexpected monitoring middleware")

    api.user_middleware[matches[0]] = Middleware(

        MetricsMiddleware,

        store=store
    )

    api.state.metrics = store

    api.router.routes[:] = [

        route for route in api.router.routes

        if getattr(route, "path", None) != "/metrics"
    ]

    @api.get("/metrics")
    def metrics():
        return store.snapshot()

    api.router.routes.insert(0, api.router.routes.pop())

    return api

