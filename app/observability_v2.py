
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from contextvars import ContextVar
from datetime import datetime, timezone
from math import ceil, isfinite
from pathlib import Path
from threading import Lock
from time import perf_counter

from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware
from langsmith import tracing_context

from app.document_intake import create_intake_backend

from app.observability import CURRENT

ROUTES = {
    "/ask",
    "/documents/upload",
    "/documents/auto-upload",
    "/documents/clarify",
    "/documents/ask"
}

STAGES = {
    "routing", "retrieval", "answer_generation",
    "answer_revision", "claim_correction", "claim_verification",
    "requirement_assessment", "recovery_embedding",
    "transcript_recovery_embedding", "document_summary_map",
    "document_classification",
    "conversation_semantic", "document_intent",
    "document_research_embedding", "document_research_answer",
    "document_summary", "cached_embedding",
    "document_classification_total", "document_ingestion",
    "document_evidence_preparation", "document_research_total",
    "other"
}

OUTCOMES = {
    "return_answer", "return_partial_answer",
    "clarification_response", "clarification_required",
    "preflight_abstention", "stop_review_required",
    "execution_failed", "staged_unverified",
    "http_success", "http_error",
    "text_evidence_ready", "non_research",
    "external_unavailable", "out_of_scope",
    "document_not_ready", "unclassified_response",
    "document_unavailable"
}

COUNTS = (
    "known_llm_tokens",
    "known_embedding_tokens",
    "total_attempts",
    "unknown_usage_attempts",
    "retries_used",
    "requested_embeddings",
    "computed_embeddings",
    "cache_hits",
    "embedding_gateway_calls",
    "package_cache_hits"
)

def count(value):
    return value if type(value) is int and 0 <= value <= 10**12 else 0

def number(value):
    if type(value) in (int, float) and isfinite(value) and 0 <= value <= 86400000:
        return float(value)
    return 0.0

def empty_stage():
    return {
        "calls": 0,
        "known_tokens": 0,
        "seconds": 0.0,
        "cache_hits": 0,
        "cache_seconds": 0.0
    }

def sanitize(record):

    stages = {}

    for name, values in record.get("stages", {}).items():

        if name not in STAGES or not isinstance(values, dict):
            continue

        stages[name] = {
            "calls": count(values.get("calls")),
            "known_tokens": count(values.get("known_tokens")),
            "seconds": number(values.get("seconds")),
            "cache_hits": count(values.get("cache_hits")),
            "cache_seconds": number(values.get("cache_seconds"))
        }

    return {
        "route": record.get("route") if record.get("route") in ROUTES else "other",
        "outcome": record.get("outcome") if record.get("outcome") in OUTCOMES else "http_error",
        "elapsed_ms": number(record.get("elapsed_ms")),
        "telemetry_incomplete": record.get("telemetry_incomplete") is True,
        **{key: count(record.get(key)) for key in COUNTS},
        "stages": stages
    }


class Collector:

    def __init__(self):
        self.snapshots = {}
        self.incomplete = False

    def capture(self, request, transport, telemetry):

        stats = {key: count(telemetry.get(key)) for key in COUNTS}
        stages = defaultdict(empty_stage)

        for event in telemetry.get("model_events", []):

            name = event.get("stage")
            stage = stages[name if name in STAGES else "other"]

            stage["calls"] += 1
            stage["known_tokens"] += count(event.get("total_tokens"))
            stage["seconds"] += number(event.get("elapsed_seconds"))

        for event in telemetry.get("query_cache_events", []):

            name = event.get("stage")
            stage = stages[name if name in STAGES else "other"]

            stage["cache_hits"] += count(event.get("cache_hits"))
            stage["cache_seconds"] += number(event.get("elapsed_seconds"))

            stats["requested_embeddings"] += count(event.get("requested"))
            stats["computed_embeddings"] += count(event.get("computed_embeddings"))
            stats["cache_hits"] += count(event.get("cache_hits"))
            stats["embedding_gateway_calls"] += count(event.get("gateway_calls"))

        self.snapshots[(id(request), id(transport))] = (
            request, transport, stats, dict(stages)
        )

    def finish(self):

        totals = dict.fromkeys(COUNTS, 0)
        stages = defaultdict(empty_stage)

        for _, _, stats, stage_rows in self.snapshots.values():

            for key in COUNTS:
                totals[key] += stats[key]

            for name, values in stage_rows.items():
                for key, value in values.items():
                    stages[name][key] += value

        return {
            **totals,
            "stages": dict(stages),
            "telemetry_incomplete": self.incomplete
        }


def observed_class(base):

    class ObservedApplication(base):

        def _execution_telemetry(self, request, transport):

            telemetry = super()._execution_telemetry(request, transport)
            collector = CURRENT.get()

            if collector is not None:
                try:
                    collector.capture(request, transport, telemetry)
                except Exception:
                    collector.incomplete = True

            return telemetry

    return ObservedApplication


class MetricStore:

    def __init__(self, path, max_rows=1000):

        if type(max_rows) is not int or not 1 <= max_rows <= 10000:
            raise ValueError("Invalid retention limit")

        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_rows = max_rows
        self.lock = Lock()
        self.dropped = 0

        with closing(sqlite3.connect(self.path)) as connection, connection:

            connection.execute(
                "CREATE TABLE IF NOT EXISTS metrics "
                "(sequence INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL)"
            )

    def record(self, record):

        try:
            body = json.dumps(sanitize(record), allow_nan=False)

            with self.lock, closing(sqlite3.connect(self.path)) as connection, connection:

                connection.execute(
                    "INSERT INTO metrics(body) VALUES (?)",
                    (body,)
                )

                connection.execute(
                    "DELETE FROM metrics WHERE sequence NOT IN "
                    "(SELECT sequence FROM metrics "
                    "ORDER BY sequence DESC LIMIT ?)",
                    (self.max_rows,)
                )

        except Exception:
            with self.lock:
                self.dropped += 1

    def rows(self):

        with self.lock, closing(sqlite3.connect(self.path)) as connection:

            return [
                sanitize(json.loads(row[0]))
                for row in connection.execute(
                    "SELECT body FROM metrics ORDER BY sequence"
                )
            ]

    def snapshot(self):

        rows = self.rows()
        timings = sorted(row["elapsed_ms"] for row in rows)

        stages = defaultdict(empty_stage)
        routes = defaultdict(list)

        for row in rows:

            routes[row["route"]].append(row["elapsed_ms"])

            for name, values in row["stages"].items():
                for key, value in values.items():
                    stages[name][key] += value

        return {
            "requests": len(rows),
            "retention_limit": self.max_rows,
            "dropped_records": self.dropped,
            "incomplete_records": sum(
                row["telemetry_incomplete"] for row in rows
            ),
            "p95_ms": timings[ceil(.95 * len(timings)) - 1] if timings else 0,
            "outcomes": dict(Counter(row["outcome"] for row in rows)),
            **{
                key: sum(row[key] for row in rows)
                for key in COUNTS
            },
            "stages": [
                {"stage": name, **values}
                for name, values in sorted(stages.items())
            ],
            "routes": [
                {
                    "route": name,
                    "requests": len(values),
                    "mean_ms": sum(values) / len(values),
                    "p95_ms": sorted(values)[ceil(.95 * len(values)) - 1]
                }
                for name, values in sorted(routes.items())
            ]
        }




STATUS_OUTCOMES = {
    "complete": "return_answer",
    "partial": "return_partial_answer",
    "clarification": "clarification_response",
    "clarification_required": "clarification_required",
    "failed": "execution_failed",
    "unavailable": "stop_review_required",
    "non_research": "non_research",
    "conversation": "non_research",
    "external_unavailable": "external_unavailable",
    "external_data": "external_unavailable",
    "out_of_scope": "out_of_scope",
    "document_not_ready": "document_not_ready",
    "text_evidence_ready": "text_evidence_ready",
    "staged_unverified": "staged_unverified",
    "unreadable_document": "document_unavailable"
}


def timed_call(stage, function, *args, **kwargs):

    started = perf_counter()

    try:
        return function(*args, **kwargs)

    finally:

        collector = CURRENT.get()

        if collector is not None:

            if not hasattr(collector, "component_timings"):
                collector.component_timings = defaultdict(empty_stage)

            row = collector.component_timings[stage]

            row["calls"] += 1
            row["seconds"] += perf_counter() - started


def response_outcome(payload, status):

    if status >= 400:
        return "http_error"

    result = payload.get("response") or payload

    if not isinstance(result, dict):
        return "unclassified_response"

    action = result.get("final_action")

    if action in OUTCOMES and action not in {"http_success", "http_error"}:
        return action

    for value in (payload.get("status"), result.get("status")):

        if value in STATUS_OUTCOMES:
            return STATUS_OUTCOMES[value]

        if value in OUTCOMES and value not in {"http_success", "http_error"}:
            return value

    return "unclassified_response"


def reconcile_usage(record, payload, route):

    result = payload.get("response") or payload
    orchestration = payload.get("orchestration") or {}

    if not isinstance(result, dict):
        record["telemetry_incomplete"] = True
        return

    # Model totals are captured from the actual provider telemetry.
    # Response totals are used to detect discrepancies, not added again.

    if route in {"/ask", "/documents/ask"}:

        expected_llm = (
            count(result.get("llm_tokens"))
            + count(orchestration.get("known_llm_tokens"))
        )

        expected_embedding = count(result.get("embedding_tokens"))

        if (
            "llm_tokens" in result
            or "known_llm_tokens" in orchestration
        ):

            if record["known_llm_tokens"] != expected_llm:
                record["telemetry_incomplete"] = True

        if "embedding_tokens" in result:

            if record["known_embedding_tokens"] != expected_embedding:
                record["telemetry_incomplete"] = True

    elif route == "/documents/auto-upload":

        expected = result.get(
            "classification_llm_tokens",
            result.get("llm_tokens")
        )

        if type(expected) is int:

            if record["known_llm_tokens"] != expected:
                record["telemetry_incomplete"] = True

    # Session document research uses its own embedding-cache service.

    cache = result.get("cache")

    if route == "/documents/ask" and isinstance(cache, dict):

        candidates = [cache]

        candidates.extend(
            value for value in cache.values()
            if isinstance(value, dict)
        )

        matches = [
            entry for entry in candidates
            if "requested_embeddings" in entry
            and "cache_hits" in entry
        ]

        if matches:

            entry = matches[0]

            cache_counts = {
                "requested_embeddings": count(
                    entry.get("requested_embeddings")
                ),
                "computed_embeddings": count(
                    entry.get("computed_embeddings")
                ),
                "cache_hits": count(
                    entry.get("cache_hits")
                ),
                "embedding_gateway_calls": count(
                    entry.get("gateway_calls")
                )
            }

            if (
                cache_counts["cache_hits"]
                > cache_counts["requested_embeddings"]
            ):
                record["telemetry_incomplete"] = True

            else:

                # Do not add the response cache totals to captured totals.

                for key, value in cache_counts.items():

                    if record[key] not in {0, value}:
                        record["telemetry_incomplete"] = True

                    record[key] = value

    record["package_cache_hits"] = int(
        result.get("package_cache_hit") is True
    )


class MetricsMiddleware:

    def __init__(self, app, store):

        self.app = app
        self.store = store

    async def __call__(self, scope, receive, send):

        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        with tracing_context(enabled=False):

            route = scope["path"]

            if scope["method"] != "POST" or route not in ROUTES:
                return await self.app(scope, receive, send)

            collector = Collector()
            token = CURRENT.set(collector)

            started = perf_counter()
            status = 500
            body = bytearray()
            overflow = False
            completed = False

            async def observed_send(message):

                nonlocal status, overflow, completed

                if message["type"] == "http.response.start":

                    status = message["status"]

                elif message["type"] == "http.response.body":

                    chunk = message.get("body", b"")

                    if not overflow:

                        if len(body) + len(chunk) <= 2 * 1024**2:
                            body.extend(chunk)

                        else:
                            overflow = True
                            body.clear()

                    completed = not message.get("more_body", False)

                await send(message)

            try:

                await self.app(scope, receive, observed_send)

            finally:

                record = collector.finish()
                CURRENT.reset(token)

                payload = {}

                if completed and not overflow:

                    try:

                        parsed = json.loads(body)

                        if isinstance(parsed, dict):
                            payload = parsed

                    except (ValueError, TypeError):
                        pass

                outcome = response_outcome(
                    payload,
                    status if completed else 500
                )

                record.update(
                    route=route,
                    outcome=outcome,
                    elapsed_ms=(perf_counter() - started) * 1000
                )

                if outcome == "unclassified_response":
                    record["telemetry_incomplete"] = True

                if status < 400:

                    reconcile_usage(record, payload, route)

                for name, values in getattr(
                    collector, "component_timings", {}
                ).items():

                    row = record["stages"].setdefault(
                        name, empty_stage()
                    )

                    for key, value in values.items():
                        row[key] += value

                await run_in_threadpool(self.store.record, record)


def create_monitored_backend(application, *, data_root, metrics_path, **options):

    core = create_intake_backend(
        application,
        data_root=data_root,
        **options
    )

    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    store = MetricStore(metrics_path)

    api.state.metrics = store

    api.add_middleware(MetricsMiddleware, store=store)

    api.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["localhost", "127.0.0.1", "testserver"]
    )

    @api.get("/metrics")
    def metrics():
        return store.snapshot()

    api.mount("/", core)

    return api


def export_metric_run(client, record, *, authorized=False):

    if authorized is not True:
        raise PermissionError("External tracing not authorized")

    now = datetime.now(timezone.utc)

    client.create_run(
        name="financial_research_metrics",
        inputs={},
        outputs=sanitize(record),
        run_type="chain",
        project_name="financial-rag-metrics",
        start_time=now,
        end_time=now
    )
