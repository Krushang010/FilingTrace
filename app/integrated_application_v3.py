"""Research application supporting both gateway contracts."""

from app.integrated_application_v2 import SourceAwareResearchApplication
from app.generation.gateway import ModelGateway
from app.resilience import ResilientFinancialResearchApplication


class GatewayCompatibleApplication(SourceAwareResearchApplication):

    def _execution_telemetry(self, request, transport):

        # Preserve the original cached gateway contract.

        if request is None:

            return super()._execution_telemetry(
                request, transport
            )

        gateway = request.gateway

        cache_telemetry = getattr(
            gateway, "cache_telemetry", None
        )

        if callable(cache_telemetry):

            return super()._execution_telemetry(
                request, transport
            )

        # Plain document gateways still provide model usage
        # and provider-attempt telemetry.

        if isinstance(gateway, ModelGateway):

            telemetry = (
                ResilientFinancialResearchApplication
                ._execution_telemetry(request, transport)
            )

            return {
                **telemetry,
                "query_cache_events": []
            }

        # Reject unknown gateway contracts rather than
        # silently discarding their accounting information.

        raise TypeError("Unsupported gateway telemetry contract")

