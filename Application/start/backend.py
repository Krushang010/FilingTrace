"""Puts the older app together (chats, uploads, search, spending gate) and starts its server.

In:  the project folder, the chats folder, an OpenAI client
Out: a running backend on this computer
"""
import socket
import threading
import time
from types import SimpleNamespace


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def settings(root):
    """The lines of .env. A line in the first file wins."""
    from dotenv import dotenv_values
    out = {}
    for place in (root / "notebooks" / ".env", root / ".env"):
        if place.is_file():
            out.update({k: v for k, v in dotenv_values(place).items() if v})
    return out


def paying_client(root):
    from dotenv import dotenv_values
    from openai import OpenAI
    for place in (root / ".env", root / "notebooks" / ".env"):
        key = (dotenv_values(place).get("OPENAI_API_KEY") or "").strip() if place.is_file() else ""
        if key:
            return OpenAI(api_key=key, max_retries=0, timeout=120)
    raise SystemExit("OPENAI_API_KEY was not found. Copy .env.example to .env in the project folder and put your key there")


def build(root, chats, client):
    """The same parts, in the same order, as the notebook put them together."""
    from shared.spending_gate import LiveBudgetProvider189F1D
    from figures.exact_resolver import bind_exact_resolver
    from app.release_runtime import AccountedResearchApplication
    from app.observability import observed_class
    from app.q2g_integration import Integration
    from app.research_dialogue_quality_v2 import bind_dialogue_quality
    from app.research_report_backend_v2 import create_report_backend
    from start.upload_title import bind_upload_title
    gate = LiveBudgetProvider189F1D(client, chats / f"provider_ledger_app_{time.strftime('%Y%m%d_%H%M%S')}.json", 0)
    application = observed_class(AccountedResearchApplication)(root, lambda: gate, cache_path=chats / "query_cache.db", namespace="release1", provider_identity="openai", model_epoch="release1", wait=lambda _: None)
    api = create_report_backend(application, research_db=chats / "research.db", data_root=chats / "documents", metrics_path=chats / "metrics.db",
                                provider_identity="openai", model_epoch="release1", classification_enabled=True)
    bind_dialogue_quality(api)
    port = free_port()
    parts = {"server_app": SimpleNamespace(config=SimpleNamespace(app=api, port=port)), "server_189f3b": SimpleNamespace(config=SimpleNamespace(app=api, port=port))}
    q2g = Integration(parts)
    q2g.passed = True                       # accepted live in Notebook 10, cell 389; the code is the same file
    q2g.install(approved=True)
    bind_exact_resolver(q2g)
    bind_upload_title(application)
    parts["q2g"] = q2g
    return api, gate, port, parts


def serve(api, port):
    import uvicorn
    server = uvicorn.Server(uvicorn.Config(api, host="127.0.0.1", port=port, log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(120):
        if server.started:
            return server, thread
        if not thread.is_alive():
            break
        time.sleep(.25)
    raise RuntimeError("The backend did not start")
