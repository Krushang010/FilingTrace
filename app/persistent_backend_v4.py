
"""Durable conversational state for local research threads."""

from contextlib import contextmanager
from dataclasses import asdict

from fastapi import HTTPException

from app.orchestration.conversation import ResolvedQuery
from app.orchestration.session_v3 import FinancialContext
from app.release_runtime import create_accounted_backend
from app.research_store import ResearchStore


def encode_query(query):

    if query is None:
        return None

    return {
        "question": query.question,
        "companies": list(query.companies),
        "intent": query.intent
    }


def capture_context(session, chat_id):

    conversation = session._conversation

    document_id = getattr(
        session, "_document_session_id", None
    )

    if document_id is not None and document_id != chat_id:
        raise ValueError("Document identity mismatch")

    return {
        "schema": 1,
        "active": encode_query(conversation._active),
        "selected_company": conversation._selected_company,
        "history": [
            encode_query(query)
            for query in conversation._history
        ],
        "financial_context": (
            asdict(session.financial_context)
            if session.financial_context is not None
            else None
        ),
        "document_last": getattr(
            session, "_document_last", None
        ),
        "document_bound": document_id == chat_id
    }


def restore_context(session, state, chat_id):

    if not state or set(state) == {"admission_window"}:
        return

    if state.get("schema") != 1:
        raise ValueError("Unsupported context schema")

    conversation = session._conversation

    def decode_query(value):

        if value is None:
            return None

        companies = tuple(value["companies"])

        if not set(companies).issubset(conversation._companies):
            raise ValueError("Invalid restored company scope")

        return ResolvedQuery(
            question=value["question"],
            companies=companies,
            intent=value["intent"]
        )

    selected = state["selected_company"]

    if selected is not None and selected not in conversation._companies:
        raise ValueError("Invalid selected company")

    active = decode_query(state["active"])

    frame_data = state["financial_context"]

    frame = (
        FinancialContext(**frame_data)
        if frame_data is not None
        else None
    )

    if frame is not None:

        if active is None or frame.company not in active.companies:
            raise ValueError("Financial context scope mismatch")

    history = [
        decode_query(query)
        for query in state["history"]
    ]

    conversation._active = active
    conversation._selected_company = selected

    conversation._history.clear()
    conversation._history.extend(history)

    session.financial_context = frame
    session._document_last = state["document_last"]

    if state["document_bound"]:
        session._document_session_id = chat_id


def bind_persistent_sessions(api, store, *, budget_clock=None):

    from time import time as wall_time

    budget_clock = budget_clock or wall_time

    registry = api.state.sessions

    if registry._entries:
        raise RuntimeError("Persistence requires a fresh backend")

    original_lease = registry.lease

    def create():

        # Permanent research identity.
        # Runtime session is instantiated only when needed.

        return store.create()

    def get(chat_id):

        registry._expire()

        try:
            saved = store.load(chat_id)

        except KeyError:
            raise HTTPException(
                404, "Research thread unavailable"
            ) from None

        bucket = int(budget_clock() // 3600)

        previous_window = saved["context"].get(
            "admission_window"
        )

        if previous_window is None:

            # Preserve consumption when migrating older chats.

            window = {
                "bucket": bucket,
                "used": saved["request_count"]
            }

            if saved["request_count"]:

                store.checkpoint(
                    chat_id,
                    revision=saved["revision"],
                    title=saved["title"],
                    context={
                        **saved["context"],
                        "admission_window": window
                    },
                    documents=saved["documents"],
                    request_count=saved["request_count"]
                )

        else:

            if (
                type(previous_window.get("bucket")) is not int
                or type(previous_window.get("used")) is not int
                or not 0 <= previous_window["used"] <= saved["request_count"]
            ):
                raise ValueError("Invalid persisted admission window")

            window = (
                {"bucket": bucket, "used": 0}
                if bucket > previous_window["bucket"]
                else previous_window
            )

        if chat_id in registry._entries:

            item = registry._entries[chat_id]

            if not item["busy"]:

                item["used"] = window["used"]
                item["window_bucket"] = window["bucket"]

            return item

        # Idle runtime objects may be evicted.
        # Durable conversations remain untouched.

        if len(registry._entries) >= registry.max_sessions:

            idle = [
                (key, item["last"])
                for key, item in registry._entries.items()
                if not item["busy"]
            ]

            if not idle:
                raise HTTPException(
                    429, "Session capacity reached"
                )

            oldest = min(idle, key=lambda item: item[1])[0]

            del registry._entries[oldest]

        session = registry.factory()

        restore_context(
            session,
            saved["context"],
            chat_id
        )

        item = {
            "session": session,
            "last": registry.clock(),
            "used": window["used"],
            "window_bucket": window["bucket"],
            "busy": False
        }

        registry._entries[chat_id] = item

        return item

    @contextmanager
    def lease(chat_id):

        # Reuse existing concurrency and admission controls.

        with original_lease(chat_id) as session:

            try:

                saved = store.load(chat_id)

                item = registry._entries[chat_id]

                used = item["used"]

                lifetime_count = saved["request_count"] + 1

                window = {
                    "bucket": item["window_bucket"],
                    "used": used
                }

                # Persist admission before executing research.

                revision = store.checkpoint(
                    chat_id,
                    revision=saved["revision"],
                    title=saved["title"],
                    context={
                        **saved["context"],
                        "admission_window": window
                    },
                    documents=saved["documents"],
                    request_count=lifetime_count
                )

                try:
                    yield session

                finally:

                    # Persist the latest conversational state.

                    checkpoint = {
                        "chat_id": chat_id,
                        "revision": revision,
                        "title": saved["title"],
                        "context": {
                            **capture_context(session, chat_id),
                            "admission_window": window
                        },
                        "documents": saved["documents"],
                        "request_count": lifetime_count
                    }

                    envelope = PENDING.get()

                    if envelope is None:
                        store.checkpoint(**checkpoint)

                    else:
                        if (
                            envelope["chat_id"] != chat_id
                            or envelope["checkpoint"] is not None
                        ):
                            raise RuntimeError("Invalid persistence envelope")

                        envelope["checkpoint"] = checkpoint

            except BaseException:

                # Discard runtime state after an exceptional request.
                # The next request restores durable state.

                with registry._lock:
                    registry._entries.pop(chat_id, None)

                raise

    registry.create = create
    registry._get = get
    registry.lease = lease

    api.state.research_store = store

    return api


def create_persistent_backend(
    application,
    *,
    research_db,
    budget_clock=None,
    **options
):

    api = create_accounted_backend(
        application, **options
    )

    store = ResearchStore(research_db)

    return bind_persistent_sessions(
        api,
        store,
        budget_clock=budget_clock
    )


import json
import logging

from contextvars import ContextVar
from threading import Lock
from urllib.parse import parse_qs

from starlette.responses import JSONResponse
from app.observability_v3 import MetricsMiddleware


PENDING = ContextVar("persistent_response", default=None)

QUESTION_ROUTES = {
    "/ask",
    "/documents/ask"
}

DOCUMENT_ROUTES = {
    "/documents/upload",
    "/documents/auto-upload",
    "/documents/clarify"
}


class PersistentResponseMiddleware:

    def __init__(self, app, store, registry, gate):

        self.app = app
        self.store = store
        self.registry = registry

        # Single-process local application.
        # Serialize durable research mutations.

        self.gate = gate

    async def __call__(self, scope, receive, send):

        route = scope.get("path")

        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or route not in QUESTION_ROUTES | DOCUMENT_ROUTES
        ):
            return await self.app(scope, receive, send)

        if not self.gate.acquire(blocking=False):
            return await JSONResponse(
                {"detail": "Research request already running"},
                status_code=409
            )(scope, receive, send)

        headers = dict(scope["headers"])

        chat_id = headers.get(
            b"x-session-id", b""
        ).decode("latin-1")

        envelope = {
            "chat_id": chat_id,
            "checkpoint": None
        }

        token = PENDING.set(envelope)

        request_body = bytearray()
        response_messages = []
        response_body = bytearray()

        capture_request = (
            route in QUESTION_ROUTES
            or route == "/documents/clarify"
        )

        async def captured_receive():

            message = await receive()

            if capture_request and message["type"] == "http.request":

                request_body.extend(message.get("body", b""))

                if len(request_body) > 65536:
                    raise ValueError("Request exceeds persistence limit")

            return message

        async def captured_send(message):

            if message["type"] == "http.response.body":

                response_body.extend(message.get("body", b""))

                if len(response_body) > 16 * 1024**2:
                    raise ValueError("Response exceeds persistence limit")

            response_messages.append(message)

        try:

            await self.app(
                scope, captured_receive, captured_send
            )

            status = next(
                message["status"]
                for message in response_messages
                if message["type"] == "http.response.start"
            )

            checkpoint = envelope["checkpoint"]

            if checkpoint is not None:

                turn = None

                if 200 <= status < 300:

                    payload = json.loads(response_body)

                    if not isinstance(payload, dict):
                        raise ValueError("Invalid research response")

                    if route in QUESTION_ROUTES:

                        request = json.loads(request_body)

                        question = request["question"]

                        turn = (question, payload)

                        if (
                            checkpoint["title"] == "New research"
                            and payload.get("status") in {
                                "complete", "partial"
                            }
                        ):
                            checkpoint["title"] = question[:120]

                    elif route in DOCUMENT_ROUTES:

                        documents = checkpoint["documents"]

                        package = payload.get("package_sha256")
                        pending = payload.get("pending_id")

                        if package or pending:

                            filename = parse_qs(
                                scope.get(
                                    "query_string", b""
                                ).decode()
                            ).get("filename", [""])[0]

                            if route == "/documents/clarify":

                                previous_id = json.loads(
                                    request_body
                                ).get("pending_id")

                                previous = next(
                                    (
                                        doc for doc in documents
                                        if doc.get("pending_id") == previous_id
                                    ),
                                    {}
                                )

                                filename = previous.get(
                                    "name", filename
                                )

                                documents = [
                                    doc for doc in documents
                                    if doc.get("pending_id") != previous_id
                                ]

                            document = {
                                **payload,
                                "name": (
                                    filename
                                    or payload.get("source")
                                    or "Uploaded PDF"
                                )
                            }

                            documents = [
                                doc for doc in documents
                                if not (
                                    package
                                    and doc.get("package_sha256") == package
                                )
                                and not (
                                    pending
                                    and doc.get("pending_id") == pending
                                )
                            ]

                            documents.append(document)

                            checkpoint["documents"] = documents

                            if checkpoint["title"] == "New research":
                                checkpoint["title"] = document["name"]

                # Save context and public turn in one transaction.
                # Nothing has been sent to the user yet.

                self.store.checkpoint(
                    **checkpoint,
                    turn=turn
                )

            elif 200 <= status < 300:

                raise RuntimeError(
                    "Successful research without checkpoint"
                )

        except Exception:

            logging.getLogger(__name__).exception(
                "Durable research checkpoint failed"
            )

            with self.registry._lock:
                self.registry._entries.pop(chat_id, None)

            return await JSONResponse(
                {
                    "detail": (
                        "Research could not be saved safely. "
                        "Please try again."
                    )
                },
                status_code=503
            )(scope, receive, send)

        finally:

            PENDING.reset(token)
            self.gate.release()

        for message in response_messages:
            await send(message)


# Preserve the previously validated backend factory.

create_persistent_backend_v1 = create_persistent_backend


def create_persistent_backend(application, **options):

    api = create_persistent_backend_v1(
        application, **options
    )

    store = api.state.research_store

    gate = Lock()

    api.state.persistence_gate = gate

    api.add_middleware(
        PersistentResponseMiddleware,
        store=store,
        registry=api.state.sessions,
        gate=gate
    )

    # Keep observability outside the persistence boundary.

    middleware = api.user_middleware.pop(0)

    positions = [
        index
        for index, item in enumerate(api.user_middleware)
        if item.cls is MetricsMiddleware
    ]

    if len(positions) != 1:
        raise RuntimeError("Unexpected monitoring configuration")

    api.user_middleware.insert(
        positions[0] + 1,
        middleware
    )

    @api.get("/research/chats")
    def list_research_chats():

        return {"chats": store.list_chats()}

    api.router.routes.insert(0, api.router.routes.pop())

    @api.get("/research/chats/{chat_id}")
    def load_research_chat(chat_id: str):

        try:
            saved = store.load(chat_id)

        except KeyError:
            raise HTTPException(404, "Chat unavailable") from None

        return {
            key: saved[key]
            for key in (
                "chat_id",
                "title",
                "documents",
                "history",
                "updated_at"
            )
        }

    api.router.routes.insert(0, api.router.routes.pop())

    return api


import re
import shutil

from pathlib import Path
from time import time
from app.backend import session_directory


create_previous_backend = create_persistent_backend


def create_persistent_backend(application, **options):

    api = create_previous_backend(
        application, **options
    )

    store = api.state.research_store
    registry = api.state.sessions
    gate = api.state.persistence_gate

    data_root = Path(options["data_root"]).resolve()

    with store.connect() as db:

        db.execute("""
            CREATE TABLE IF NOT EXISTS deletion_queue (
                chat_id TEXT PRIMARY KEY,
                requested_at REAL NOT NULL
            )
        """)

    def safe_directory(chat_id):

        if not re.fullmatch(
            r"[A-Za-z0-9_-]{43}", chat_id
        ):
            raise ValueError("Invalid research identity")

        directory = session_directory(
            data_root, chat_id
        )

        resolved = directory.resolve()

        if (
            resolved.parent != data_root
            or directory.is_symlink()
        ):
            raise ValueError("Unsafe deletion boundary")

        return directory

    def cleanup(chat_id):

        try:

            directory = safe_directory(chat_id)

            if directory.exists():
                shutil.rmtree(directory)

        except (OSError, ValueError):

            # Keep the durable deletion request for retry.
            return False

        with store.connect() as db:

            db.execute(
                "DELETE FROM deletion_queue WHERE chat_id = ?",
                (chat_id,)
            )

        return True

    # Resume previously authorized but incomplete cleanup.

    with store.connect() as db:

        pending = [
            row["chat_id"]
            for row in db.execute(
                "SELECT chat_id FROM deletion_queue"
            )
        ]

    for chat_id in pending:
        cleanup(chat_id)

    @api.delete("/research/chats/{chat_id}")
    def delete_research_chat(chat_id: str):

        if not re.fullmatch(
            r"[A-Za-z0-9_-]{43}", chat_id
        ):
            raise HTTPException(404, "Chat unavailable")

        if not gate.acquire(blocking=False):

            raise HTTPException(
                409, "Research request currently running"
            )

        try:

            with registry._lock:

                item = registry._entries.get(chat_id)

                if item and item["busy"]:

                    raise HTTPException(
                        409, "Research thread is busy"
                    )

                with store.connect() as db:

                    db.execute("BEGIN IMMEDIATE")

                    exists = db.execute(
                        "SELECT 1 FROM chats WHERE chat_id = ?",
                        (chat_id,)
                    ).fetchone()

                    queued = db.execute(
                        """
                        SELECT 1 FROM deletion_queue
                        WHERE chat_id = ?
                        """,
                        (chat_id,)
                    ).fetchone()

                    if not exists and not queued:

                        raise HTTPException(
                            404, "Chat unavailable"
                        )

                    safe_directory(chat_id)

                    db.execute(
                        """
                        INSERT OR IGNORE INTO deletion_queue
                        VALUES (?, ?)
                        """,
                        (chat_id, time())
                    )

                    # Related conversations are deleted through
                    # the foreign-key cascade.

                    db.execute(
                        "DELETE FROM chats WHERE chat_id = ?",
                        (chat_id,)
                    )

                registry._entries.pop(chat_id, None)

            completed = cleanup(chat_id)

            return {
                "status": (
                    "deleted" if completed
                    else "cleanup_pending"
                )
            }

        finally:
            gate.release()

    api.router.routes.insert(0, api.router.routes.pop())

    return api
