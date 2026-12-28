
"""Release 1 local research API."""

from contextlib import contextmanager
from secrets import token_urlsafe
from threading import Lock
from time import monotonic

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.orchestration.session import ResearchSession


class AskRequest(BaseModel):

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True
    )

    question: str = Field(
        strict=True,
        min_length=1,
        max_length=4000
    )

    company: str | None = Field(
        default=None,
        strict=True,
        min_length=1,
        max_length=200
    )


class BodyLimit:

    def __init__(self, app, limit=16384):
        self.app = app
        self.limit = limit

    async def __call__(self, scope, receive, send):

        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
        ):
            return await self.app(scope, receive, send)

        data = bytearray()

        while True:
            message = await receive()

            if message["type"] == "http.disconnect":
                return

            part = message.get("body", b"")

            if len(data) + len(part) > self.limit:
                return await JSONResponse(
                    {"detail": "Request body too large"},
                    status_code=413
                )(scope, receive, send)

            data.extend(part)

            if not message.get("more_body", False):
                break

        first = True

        async def replay():
            nonlocal first

            if first:
                first = False

                return {
                    "type": "http.request",
                    "body": bytes(data),
                    "more_body": False
                }

            return await receive()

        await self.app(scope, replay, send)


class SessionRegistry:

    def __init__(
        self, factory, *,
        max_sessions=32,
        max_requests=40,
        max_parallel=1,
        ttl=3600,
        clock=monotonic
    ):

        for value, cap in (
            (max_sessions, 256),
            (max_requests, 1000),
            (max_parallel, 16),
            (ttl, 86400)
        ):
            if type(value) is not int or not 1 <= value <= cap:
                raise ValueError("Invalid session limit")

        if max_parallel > max_sessions:
            raise ValueError("Invalid concurrency limit")

        self.factory = factory
        self.clock = clock
        self.max_sessions = max_sessions
        self.max_requests = max_requests
        self.max_parallel = max_parallel
        self.ttl = ttl

        self._entries = {}
        self._active = 0
        self._lock = Lock()

    def _expire(self):
        now = self.clock()

        for key, item in list(self._entries.items()):

            if (
                not item["busy"]
                and now - item["last"] >= self.ttl
            ):
                del self._entries[key]

    def create(self):

        with self._lock:
            self._expire()

            if len(self._entries) >= self.max_sessions:
                raise HTTPException(429, "Session capacity reached")

            key = token_urlsafe(32)

            while key in self._entries:
                key = token_urlsafe(32)

            self._entries[key] = {
                "session": self.factory(),
                "last": self.clock(),
                "used": 0,
                "busy": False
            }

            return key

    def _get(self, key):
        self._expire()

        if key not in self._entries:
            raise HTTPException(404, "Session unavailable")

        return self._entries[key]

    @contextmanager
    def lease(self, key):

        with self._lock:
            item = self._get(key)

            if item["busy"]:
                raise HTTPException(409, "Session is busy")

            if item["used"] >= self.max_requests:
                raise HTTPException(
                    429, "Session request budget exhausted"
                )

            if self._active >= self.max_parallel:
                raise HTTPException(
                    429, "Application request capacity reached"
                )

            item["used"] += 1
            item["busy"] = True
            self._active += 1

        try:
            yield item["session"]

        finally:
            with self._lock:
                item["busy"] = False
                item["last"] = self.clock()
                self._active -= 1

    def delete(self, key):

        with self._lock:

            if self._get(key)["busy"]:
                raise HTTPException(409, "Session is busy")

            del self._entries[key]


def create_api(
    application, *,
    max_sessions=32,
    max_requests=40,
    max_parallel=1,
    ttl=3600
):

    registry = SessionRegistry(
        lambda: ResearchSession(application),
        max_sessions=max_sessions,
        max_requests=max_requests,
        max_parallel=max_parallel,
        ttl=ttl
    )

    api = FastAPI(
        title="Financial Agentic RAG",
        version="1.0",
        debug=False
    )

    api.state.sessions = registry

    api.add_middleware(BodyLimit)

    api.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["localhost", "127.0.0.1", "testserver"]
    )

    @api.exception_handler(RequestValidationError)
    async def invalid_request(
        request: Request,
        error: RequestValidationError
    ):
        return JSONResponse(
            {"detail": "Invalid request"},
            status_code=422
        )

    @api.get("/health")
    def health():
        return {
            "status": "ok",
            "production_authorized": False
        }

    @api.post("/sessions", status_code=201)
    def new_session():
        return {
            "session_id": registry.create(),
            "request_budget": max_requests,
            "idle_ttl_seconds": ttl
        }

    @api.post("/ask")
    def ask(body: AskRequest, x_session_id: str = Header()):

        with registry.lease(x_session_id) as session:

            try:
                result = session.ask(
                    body.question,
                    company=body.company
                )

                response = result.get("response") or {}

                if {
                    "candidate_answer",
                    "runtime_state",
                    "execution_telemetry"
                } & set(response):
                    raise RuntimeError("Internal response exposed")

                return result

            except ValueError:
                raise HTTPException(
                    400, "Invalid research request"
                ) from None

            except Exception:
                raise HTTPException(
                    500, "Research request failed safely"
                ) from None

    @api.delete("/sessions/current")
    def close_session(x_session_id: str = Header()):
        registry.delete(x_session_id)
        return {"status": "closed"}

    return api
