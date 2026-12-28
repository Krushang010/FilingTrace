
"""Public session-scoped document intake and research endpoints."""

import re
import json
import hashlib
import shutil

from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from fastapi import Request, Header, Query, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from app.backend import UploadStager, session_directory
from app.orchestration.session_v2 import create_intelligent_backend
from app.orchestration.session_documents import classify_session_document
from app.orchestration.document_research import SessionDocumentResearch
from app.orchestration.intent_router import FinancialIntentRouter
from app.resilience import RequestRetryProvider
from app.observability_v2 import timed_call


class DocumentQuestion(BaseModel):

    model_config = ConfigDict(extra="forbid")

    package_sha256: str = Field(
        pattern=r"^[0-9a-f]{64}$"
    )

    question: str = Field(
        min_length=1, max_length=4000
    )

    summarize: bool = False


class MetadataClarification(BaseModel):

    model_config = ConfigDict(extra="forbid")

    pending_id: str = Field(
        pattern=r"^[0-9a-f]{64}$"
    )

    metadata: dict[str, str]


DOCUMENT_INTENT_PROMPT = """
Classify a user's request within a financial document research session.

Allowed intents:
research, followup, summary, capabilities,
external_data, out_of_scope, clarification.

The attached document is the only permitted research source.
Do not require the company to be in a global knowledge base.
Requests for web search or unavailable real-time data are external_data.
Unrelated tasks are out_of_scope.
A followup must refer to the preceding document question.

Return exactly {"intent": "one allowed intent"}.
Do not answer the question or execute tools.
"""


def create_document_backend(
    application,
    *,
    data_root,
    metrics_path,
    provider_identity,
    model_epoch,
    classification_enabled=False,
    max_upload_bytes=50 * 1024**2,
    structured_converter=None,
    converter_identity=None,
    **api_options
):

    api = create_intelligent_backend(
        application,
        data_root=data_root,
        metrics_path=metrics_path,
        classification_enabled=classification_enabled,
        max_upload_bytes=max_upload_bytes,
        structured_converter=structured_converter,
        converter_identity=converter_identity,
        **api_options
    )

    registry = api.state.sessions

    stager = UploadStager(
        data_root,
        max_upload_bytes,
        structured_converter,
        converter_identity
    )

    research = SessionDocumentResearch(
        application,
        data_root,
        provider_identity=provider_identity,
        model_epoch=model_epoch
    )

    existing_routes = list(api.router.routes)

    def stage_and_check(session, directory, path, metadata):

        staged = timed_call(
            "document_ingestion",
            stager.stage,
            directory, path, metadata
        )

        snapshot = timed_call(
            "document_evidence_preparation",
            research.evidence.load,
            session._document_session_id,
            staged["package_sha256"]
        )

        ready = snapshot["status"] == "text_evidence_ready"

        session._clear_active()
        session._document_last = None

        return {
            **staged,
            "status": snapshot["status"],
            "staging_status": "staged_unverified",
            "research_ready": ready,
            "identified_metadata": metadata,
            "metadata_verified": False,
            "physical_pages": snapshot["physical_pages"],
            "evidence_chunks": len(snapshot["chunks"]),
            "unreadable_text_pages": snapshot[
                "unreadable_text_pages"
            ],
            "native_text_only": True,
            "embedding_index_state": "lazy",
            "global_activation_authorized": False,
            "financial_facts_authorized": False
        }

    @api.post("/documents/auto-upload")
    async def upload(
        request: Request,
        x_session_id: str = Header(),
        filename: str = Query(min_length=5, max_length=150)
    ):

        if not classification_enabled:
            raise HTTPException(503, "Document classification disabled")

        if (
            not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9 ._-]*\.pdf",
                filename,
                re.I
            )
            or PureWindowsPath(filename).is_reserved()
        ):
            raise HTTPException(422, "Invalid PDF filename")

        if request.headers.get(
            "content-type", ""
        ).split(";")[0].strip().lower() != "application/pdf":
            raise HTTPException(415, "PDF required")

        with registry.lease(x_session_id) as session:

            session._document_session_id = x_session_id
            session._document_last = None

            directory = session_directory(
                stager.root, x_session_id
            )

            directory.mkdir(parents=True, exist_ok=True)

            with TemporaryDirectory(dir=directory) as temp:

                path = Path(temp) / filename
                size = 0

                with path.open("wb") as file:

                    async for part in request.stream():

                        size += len(part)

                        if size > max_upload_bytes:
                            raise HTTPException(413, "PDF too large")

                        file.write(part)

                if not size:
                    raise HTTPException(422, "Empty PDF")

                try:

                    classification = await run_in_threadpool(
                        timed_call,
                        "document_classification_total",
                        classify_session_document,
                        application,
                        path
                    )

                    if classification["status"] != "metadata_identified":

                        digest = hashlib.sha256(
                            path.read_bytes()
                        ).hexdigest()

                        pending = directory / "pending" / digest

                        pending.mkdir(
                            parents=True,
                            exist_ok=True
                        )

                        shutil.copyfile(
                            path,
                            pending / "original.pdf"
                        )

                        record = {
                            "filename": filename,
                            "metadata": classification.get(
                                "metadata", {}
                            ),
                            "missing_fields": classification.get(
                                "missing_fields", []
                            )
                        }

                        temporary = pending / "metadata.tmp"

                        temporary.write_text(
                            json.dumps(record),
                            encoding="utf-8"
                        )

                        temporary.replace(
                            pending / "metadata.json"
                        )

                        return {
                            **classification,
                            "pending_id": digest,
                            "research_ready": False
                        }

                    result = await run_in_threadpool(
                        stage_and_check,
                        session,
                        directory,
                        path,
                        classification["metadata"]
                    )

                    result["classification_llm_tokens"] = (
                        classification["llm_tokens"]
                    )

                    return result

                except Exception:

                    raise HTTPException(
                        422,
                        "Document could not be processed safely"
                    ) from None

    @api.post("/documents/clarify")
    def clarify(
        body: MetadataClarification,
        x_session_id: str = Header()
    ):

        with registry.lease(x_session_id) as session:

            session._document_session_id = x_session_id

            directory = session_directory(
                stager.root, x_session_id
            )

            pending = directory / "pending" / body.pending_id

            record_path = pending / "metadata.json"
            source_path = pending / "original.pdf"

            if not record_path.is_file() or not source_path.is_file():
                raise HTTPException(404, "Pending document unavailable")

            try:

                record = json.loads(
                    record_path.read_text(encoding="utf-8")
                )

                if hashlib.sha256(
                    source_path.read_bytes()
                ).hexdigest() != body.pending_id:
                    raise ValueError("Pending source integrity failure")

                missing = set(record["missing_fields"])

                permitted = {
                    "company",
                    "document_type",
                    "document_period_end",
                    "publication_date"
                }

                if (
                    not body.metadata
                    or not set(body.metadata) <= missing
                    or not set(body.metadata) <= permitted
                    or any(
                        not v.strip() or len(v) > 200
                        for v in body.metadata.values()
                    )
                ):
                    raise ValueError("Invalid metadata clarification")

                metadata = {
                    **record["metadata"],
                    **body.metadata
                }

                from app.ingestion.registry import PERIOD_DOCUMENT_TYPES

                required = {"company", "document_type"}

                if metadata.get("document_type") in PERIOD_DOCUMENT_TYPES:
                    required.add("document_period_end")

                if metadata.get("document_type") == "rating_update":
                    required.add("publication_date")

                remaining = sorted(
                    required.difference(metadata)
                )

                if remaining:

                    record["metadata"] = metadata
                    record["missing_fields"] = remaining

                    temporary = pending / "metadata.tmp"

                    temporary.write_text(
                        json.dumps(record),
                        encoding="utf-8"
                    )

                    temporary.replace(record_path)

                    return {
                        "status": "clarification_required",
                        "pending_id": body.pending_id,
                        "missing_fields": remaining,
                        "metadata": metadata,
                        "research_ready": False
                    }

                with TemporaryDirectory(dir=directory) as temp:

                    path = Path(temp) / record["filename"]

                    shutil.copyfile(source_path, path)

                    result = stage_and_check(
                        session,
                        directory,
                        path,
                        metadata
                    )

                result["metadata_user_declared"] = list(
                    body.metadata
                )

                shutil.rmtree(pending)

                return result

            except Exception:

                raise HTTPException(
                    422, "Metadata could not be accepted safely"
                ) from None

    @api.post("/documents/ask")
    def ask_document(
        body: DocumentQuestion,
        x_session_id: str = Header()
    ):

        with registry.lease(x_session_id) as session:

            try:

                snapshot = research.evidence.load(
                    x_session_id,
                    body.package_sha256
                )

                session._clear_active()

                previous = getattr(
                    session, "_document_last", None
                )

                if previous is not None and (
                    previous["package"] != body.package_sha256
                ):
                    previous = None

                question = body.question.strip()
                summarize = body.summarize

                usage = {
                    "known_llm_tokens": 0,
                    "provider_attempts": 0,
                    "unknown_usage_attempts": 0,
                    "retries_used": 0
                }

                def classify_intent(q, **kwargs):

                    transport = None
                    request = None

                    try:

                        transport = RequestRetryProvider(
                            application._provider_factory(),
                            wait=application._retry_wait
                        )

                        request = application.resources.create_request(
                            transport
                        )

                        candidate, tokens = request.gateway.call_json(
                            DOCUMENT_INTENT_PROMPT,
                            {
                                "question": q,
                                "document_context": snapshot["document"],
                                "previous_question": (
                                    previous["question"]
                                    if previous else None
                                )
                            },
                            model=application.resources.settings.routing_model,
                            stage="document_intent"
                        )

                        application._validate_accounting(
                            {
                                "llm_tokens": tokens,
                                "embedding_tokens": 0
                            },
                            application._execution_telemetry(
                                request, transport
                            )
                        )

                        if set(candidate) != {"intent"}:
                            return "clarification"

                        return candidate["intent"]

                    finally:

                        telemetry = application._execution_telemetry(
                            request, transport
                        )

                        usage.update({
                            "known_llm_tokens":
                                telemetry["known_llm_tokens"],
                            "provider_attempts":
                                telemetry["total_attempts"],
                            "unknown_usage_attempts":
                                telemetry["unknown_usage_attempts"],
                            "retries_used":
                                telemetry["retries_used"]
                        })

                if re.fullmatch(
                    r"(?:do it again|repeat|repeat that|try again)[.!? ]*",
                    question,
                    re.I
                ):

                    if previous is None:

                        return {
                            "status": "clarification",
                            "message": (
                                "What would you like me to research again?"
                            ),
                            "response": None
                        }

                    question = previous["question"]
                    summarize = previous["summarize"]

                router = FinancialIntentRouter(classify_intent)

                decision = router.route(
                    "Summarize this PDF" if summarize else question,
                    has_context=previous is not None,
                    attachment_status=(
                        "ready"
                        if snapshot["status"] == "text_evidence_ready"
                        else "failed"
                    )
                )

                summarize = decision.route == "document_summary"

                if decision.route not in {
                    "document_summary", "document_research"
                }:

                    if decision.route != "conversation":
                        session._document_last = None

                    return {
                        "status": (
                            "non_research"
                            if decision.route == "conversation"
                            else decision.route
                        ),
                        "message": decision.message,
                        "response": None,
                        "orchestration": usage
                    }

                session._document_last = None

                response = timed_call(
                    "document_research_total",
                    research.research,
                    x_session_id,
                    body.package_sha256,
                    question,
                    summarize=summarize
                )

                action = response["final_action"]

                status = {
                    "return_answer": "complete",
                    "return_partial_answer": "partial",
                    "clarification_response": "clarification",
                    "stop_review_required": "unavailable",
                    "execution_failed": "failed"
                }.get(action, "unavailable")

                if status in {"complete", "partial"}:

                    session._document_last = {
                        "package": body.package_sha256,
                        "question": question,
                        "summarize": summarize
                    }

                return {
                    "status": status,
                    "intent": (
                        "document_summary"
                        if summarize else "document_research"
                    ),
                    "resolved_question": question,
                    "companies": [
                        snapshot["document"]["company"]
                    ],
                    "response": response,
                    "orchestration": usage
                }

            except KeyError:

                raise HTTPException(
                    404, "Session document unavailable"
                ) from None

            except Exception:

                raise HTTPException(
                    422, "Document research failed safely"
                ) from None

    # Register new public routes before the existing root mount.
    # Preserve the original backend and monitoring middleware.

    added_routes = [
        route for route in api.router.routes
        if route not in existing_routes
    ]

    api.router.routes[:] = added_routes + existing_routes

    return api


def create_observed_document_backend(application, **options):

    from starlette.middleware import Middleware

    from app.observability import MetricsMiddleware as OriginalMiddleware

    from app.observability_v2 import MetricsMiddleware, MetricStore

    api = create_document_backend(application, **options)

    store = MetricStore(options["metrics_path"])

    matches = [
        index for index, middleware in enumerate(api.user_middleware)
        if middleware.cls is OriginalMiddleware
    ]

    if len(matches) != 1:
        raise RuntimeError("Original monitoring middleware contract changed")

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
