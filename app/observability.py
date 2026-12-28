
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

CURRENT = ContextVar("request_metrics", default=None)

ROUTES = {
    "/ask",
    "/documents/upload",
    "/documents/auto-upload"
}

STAGES = {
    "routing", "retrieval", "answer_generation",
    "answer_revision", "claim_correction", "claim_verification",
    "requirement_assessment", "recovery_embedding",
    "transcript_recovery_embedding", "document_summary_map",
    "document_classification", "other"
}

OUTCOMES = {
    "return_answer", "return_partial_answer",
    "clarification_response", "clarification_required",
    "preflight_abstention", "stop_review_required",
    "execution_failed", "staged_unverified",
    "http_success", "http_error"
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
            status, outcome, package_hit = 500, None, 0

            async def observed_send(message):

                nonlocal status, outcome, package_hit

                if message["type"] == "http.response.start":
                    status = message["status"]

                elif message["type"] == "http.response.body":

                    body = message.get("body", b"")

                    if not message.get("more_body") and len(body) <= 2 * 1024**2:

                        try:
                            payload = json.loads(body)
                            result = payload.get("response") or payload
                            action = result.get("final_action") or result.get("status")

                            if isinstance(action, str) and action in OUTCOMES:
                                outcome = action

                            package_hit = int(
                                result.get("package_cache_hit") is True
                            )

                        except (ValueError, TypeError, AttributeError):
                            pass

                await send(message)

            try:
                await self.app(scope, receive, observed_send)

            finally:

                record = collector.finish()
                CURRENT.reset(token)

                record.update(
                    route=route,
                    outcome=outcome or (
                        "http_error" if status >= 400 else "http_success"
                    ),
                    elapsed_ms=(perf_counter() - started) * 1000,
                    package_cache_hits=package_hit
                )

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
