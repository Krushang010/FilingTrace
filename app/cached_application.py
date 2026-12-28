"""Opt-in query-cached request construction.

Preserves the existing frozen application, retry policy,
response authorization and native provider accounting.
"""

from hashlib import sha256
from inspect import getfile
from pathlib import Path
from time import sleep
from types import SimpleNamespace

from app.bootstrap import (
    ModelGateway,
    RoutingService,
    VerificationService,
    GenerationService,
    RecoveryService,
    IntegratedNodeService,
    HybridWorkflow
)

from app.resilience import (
    ResilientFinancialResearchApplication
)

from app.generation.query_cache_gateway import (
    CachedQueryGateway
)

from app.storage.processing_cache import (
    ProcessingCache
)


class CachedRequestResources:

    def __init__(
        self,
        base,
        cache_path,
        *,
        namespace,
        provider_identity,
        model_epoch
    ):

        self._base = base

        for value in (
            namespace,
            provider_identity,
            model_epoch
        ):

            if not isinstance(value, str) or not value.strip():

                raise ValueError(
                    "Explicit cache identity required"
                )

        self._cache = ProcessingCache(
            Path(cache_path)
        )

        self._cache_config = dict(

            model=base.settings.embedding_model,

            dimensions=base.settings.embedding_dimensions,

            namespace=namespace,

            provider=provider_identity,

            model_epoch=model_epoch,

            gateway_epoch=sha256(
                Path(
                    getfile(ModelGateway)
                ).read_bytes()
            ).hexdigest()
        )


    def __getattr__(self, name):

        # Delegate unchanged resource access.
        # Do not rebuild existing retrieval indexes.

        return getattr(self._base, name)


    def create_request(self, provider):

        # One gateway and telemetry collection per request.
        # Persistent cache shared across requests.

        gateway = CachedQueryGateway(

            ModelGateway(
                provider,
                self.settings
            ),

            self._cache,

            **self._cache_config
        )

        # Preserve the validated bootstrap wiring.

        router = RoutingService(
            self.knowledge_base,
            gateway,
            self.prompts
        )

        verifier = VerificationService(
            gateway,
            self.prompts,
            self.knowledge_base.trusted_chunk_hashes
        )

        generator = GenerationService(
            gateway,
            verifier,
            self.prompts
        )

        recovery = RecoveryService(
            self.recovery_indexes,
            self.retrieval,
            self.context,
            gateway,
            verifier,
            generator.validate_state
        )

        nodes = IntegratedNodeService(
            self.retrieval,
            recovery,
            self.recovery_indexes,
            verifier,
            generator,
            self.prompts,
            self.page_registry()
        )

        return SimpleNamespace(
            gateway=gateway,
            router=router,
            verifier=verifier,
            generator=generator,
            recovery=recovery,
            nodes=nodes,
            workflow=HybridWorkflow(nodes)
        )


class CachedResilientFinancialResearchApplication(
    ResilientFinancialResearchApplication
):

    def __init__(
        self,
        root,
        provider_factory,
        *,
        cache_path,
        namespace,
        provider_identity,
        model_epoch,
        wait=sleep
    ):

        # Reuse existing application initialization.

        super().__init__(
            root,
            provider_factory,
            wait=wait
        )

        self.resources = CachedRequestResources(
            self.resources,
            cache_path,
            namespace=namespace,
            provider_identity=provider_identity,
            model_epoch=model_epoch
        )


    def _execution_telemetry(self, request, transport):

        # Preserve existing model and retry accounting.
        # Add cache activity separately.

        telemetry = super()._execution_telemetry(
            request,
            transport
        )

        return {
            **telemetry,

            "query_cache_events": (
                request.gateway.cache_telemetry()
                if request is not None
                else []
            )
        }
