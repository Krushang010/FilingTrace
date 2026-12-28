"""Every paid call goes through here: it is allowed, counted and written down, or it does not happen.

In:  a prompt
Out: the reply, or "please approve calls"
"""
import logging
import threading
import time
from types import SimpleNamespace

from shared import ask_model
from summaries import prompts

LOG = logging.getLogger(__name__)
PER_QUESTION = 12                                    # the most calls one researched question can use: plan, search, check, write, verify, one repair


def calls_left(app):
    p = app._provider_factory()
    with p.lock:
        return p.limit - len(p.attempts) if p.enabled else 0


class NeedCalls(RuntimeError):
    pass


_room = threading.local()


class RoomyClient:
    """The gate cuts every reply at 4,000 tokens. Only while a summary is being written, this gives that
    reply its own fixed ceiling. The gate still counts, limits and records every call, as before."""

    def __init__(self, client):
        self._client = client
        self.responses = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        ceiling = getattr(_room, "ceiling", None)
        if ceiling:
            kw.update(max_output_tokens=ceiling, timeout=240)
        return self._client.responses.create(**kw)

    def __getattr__(self, name):
        return getattr(self._client, name)


def patient(create, waits=(4, 12)):
    """"Too many requests", a server error or a lost connection: wait a little and ask again, at most twice. The gate counts every try.
    The app itself never retries "too many requests", and it retries the rest without waiting."""
    def go(**kw):
        for pause in (*waits, None):
            try:
                return create(**kw)
            except Exception as error:
                again = getattr(error, "status_code", None) in (429, 500, 502, 503, 504) or type(error).__name__ == "APIConnectionError"
                if pause is None or not again or "insufficient_quota" in str(error):
                    raise
                LOG.warning("The model did not answer (%s). Asking again in %s seconds", type(error).__name__, pause)
                time.sleep(pause)
    return go


def reason(error):
    """What went wrong, in words, and only what is known."""
    code, name = getattr(error, "status_code", None), type(error).__name__
    if "insufficient_quota" in str(error):
        return "OpenAI says that the account has no credit left."
    if code == 429:
        return "OpenAI said \"too many requests\"."
    if code:
        return f"OpenAI answered with error {code}."
    if name == "APIConnectionError":
        return "The connection to OpenAI dropped."
    if "Timeout" in name:
        return "The model took too long to answer."
    return str(error) if isinstance(error, (ValueError, RuntimeError)) and len(str(error)) < 200 else f"Something went wrong ({name})."


class Calls:
    """Sends the agent's calls through the app's own gateway, spending gate and usage records. One at a time.
    If the connection drops, the app's own rule applies: one retry, counted by the gate."""

    def __init__(self, app, needed):
        from app.generation.gateway import ModelGateway
        from app.resilience import RequestRetryProvider

        self.app, self.needed, self.lock = app, needed, threading.Lock()
        self.provider = app._provider_factory()
        self.transport = RequestRetryProvider(self.provider, wait=app._retry_wait)
        if hasattr(self.provider, "client") and not isinstance(self.provider.client, RoomyClient):
            self.provider.client = RoomyClient(self.provider.client)
        self.gateway = ModelGateway(SimpleNamespace(responses=SimpleNamespace(create=self._create)), app.resources.settings)

    def _create(self, **kw):
        kw.update(input=ask_model.with_pictures(self.text, self.images), reasoning={"effort": ask_model.EFFORT}, max_output_tokens=self.ceiling)
        _room.ceiling = self.ceiling
        try:
            self.reply = patient(self.transport.responses.create)(**kw)
        finally:
            _room.ceiling = None
        if getattr(self.reply, "status", "completed") != "completed":
            raise RuntimeError("The model's reply was cut off.")
        return self.reply

    def __call__(self, prompt, text, max_tokens, images=None):
        with self.lock:
            p = self.provider
            if not self.gateway.telemetry():         # check once, before the first call, so a run is not half paid
                with p.lock:
                    left = p.limit - len(p.attempts) if p.enabled else 0
                if left < self.needed:
                    raise NeedCalls(f"This needs up to {self.needed} approved model calls and {left} are left. Nothing was spent.")
            self.text, self.images, self.ceiling = text, images, min(max_tokens, 20000)
            stage = "financial_report_verification" if prompt == prompts.VERIFY else "financial_report_map"
            self.gateway.call_json(prompt, "see input", model=self.app.resources.settings.generation_model, stage=stage)
            u = self.reply.usage
            return self.reply.output_text, u.input_tokens, u.output_tokens

    def account(self):
        """One usage record for this request, reconciled by the app itself."""
        t = self.app._execution_telemetry(SimpleNamespace(gateway=self.gateway) if self.gateway.telemetry() else None, self.transport)
        out = dict(llm_tokens=t["known_llm_tokens"], embedding_tokens=0, provider_attempts=t["total_attempts"], unknown_usage_attempts=t["unknown_usage_attempts"], cache={})
        if t["unknown_usage_attempts"]:
            out["llm_tokens"] = None
        else:
            self.app._validate_accounting(out, t)
        return out
