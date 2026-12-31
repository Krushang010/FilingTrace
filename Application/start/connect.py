"""Connects our own engines to the running backend: from now on router.py decides who answers.

In:  the parts from start/backend.py
Out: the running connection: allow paid calls, export the numbers, open the screen
"""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from fastapi import HTTPException, Request

import router
from figures.number_answers import all_numbers
from research.planner import forgiving_planner, planner_globals
from shared import live, watch
from shared.budget import calls_left
from shared.chat_pdfs import true_kind

SCREEN = Path(__file__).resolve().parent.parent / "screen.py"


def open_screen(project, backend_port):
    """Starts the Release 1 chat screen in its own process. The backend, the chats and any other open screen are not touched."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("RAG_START") and k != "STREAMLIT_SERVER_PORT"}
    env.update(RAG_BACKEND_PORT=str(backend_port), PYTHONPATH=str(project) + os.pathsep + env.get("PYTHONPATH", ""))
    for port in (8510, 8511, 8512, 0):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                port = s.getsockname()[1]
                break
            except OSError:
                continue
    log = open(Path(tempfile.gettempdir()) / "release1_screen.log", "w", encoding="utf-8")
    process = subprocess.Popen([sys.executable, "-m", "streamlit", "run", str(SCREEN), "--server.address=127.0.0.1", f"--server.port={port}",
                                "--server.headless=true", "--browser.gatherUsageStats=false"], cwd=str(project), env=env, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(80):
        time.sleep(.5)
        try:
            if urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health", timeout=2).status == 200:
                print(f"\nOPEN THIS ADDRESS:  http://127.0.0.1:{port}\n")
                return process
        except OSError:
            if process.poll() is not None:
                break
    process.terminate()
    raise RuntimeError(f"The new screen did not start. Details: {log.name}")


def save_copy_of_chats(q):
    """SQLite's own backup: safe while the app is open."""
    safe = Path(q.store.path).parent / "backups" / f"before_summary_agent_{time.strftime('%Y%m%d_%H%M%S')}.db"
    safe.parent.mkdir(exist_ok=True)
    with q.store.connect() as opened:
        copy = sqlite3.connect(safe)
        opened.backup(copy)
        chats = copy.execute("SELECT COUNT(*) FROM chats").fetchone()[0]
        copy.close()
    return safe, chats


def allow_calls(number):
    if type(number) is not int or not 1 <= number <= 150:
        raise ValueError("Give a number from 1 to 150.")
    p = live.q.research.app._provider_factory()
    with p.lock:
        p.limit = len(p.attempts) + number
        p.enabled = True
        p.persist()
    print(f"You approved {number} model calls. The gate closes by itself after that.")


def connect(parts, project):
    q = parts["q2g"]
    if not q.gate.acquire(blocking=False):
        raise RuntimeError("The chatbot is answering something. Wait a moment and try again. Nothing was changed.")
    try:
        q._check_live(installed=True)
        attempts = len(q.research.app._provider_factory().attempts)
        safe, chats = save_copy_of_chats(q)
        live.q, live.prior, live.prior_route = q, q.dialogue.execute, q.dialogue.route_question
        live.planner_home = planner_globals(live.prior, live.prior_route)
        patient = "plan_q12" in live.planner_home
        if patient:
            _, live.planner_home["plan_q12"] = forgiving_planner(live.planner_home)
        q.dialogue.execute = q.new_execute = router.execute
        if not hasattr(q.research.evidence.load, "first"):
            q.research.evidence.load = true_kind(q.research, q.research.evidence.load)      # one place, so every part of the app sees the same kind
        q.dialogue.route_question = q.new_route = router.route
        q._check_live(installed=True)
        assert len(q.research.app._provider_factory().attempts) == attempts
        port = parts["server_app"].config.port

        api = parts["server_app"].config.app

        @api.post("/watch/thumb")
        def thumb(id: str, good: bool, why: str = ""):
            watch.rate(id, good, why)
            return dict(saved=True)
        @api.get("/owner/calls")
        @api.post("/owner/calls")
        def calls(request: Request, number: int = 0):
            """How many paid calls are left. With a number: allow that many."""
            if request.headers.get("x-filingtrace") != "owner":      # another website open in the browser cannot send this
                raise HTTPException(403, "Only the app itself may do this.")
            if request.method == "POST":
                allow_calls(min(max(number, 1), 60))
            return dict(left=calls_left(q.research.app))
        own = api.router.routes[-3:]
        api.router.routes[:] = own + api.router.routes[:-3]      # before the older app, which takes every other address

        def open_again():
            if connection["screen"] is not None and connection["screen"].poll() is None:      # only a screen this tool started
                connection["screen"].terminate()
                connection["screen"].wait(timeout=20)
            connection["screen"] = open_screen(project, port)
        connection = dict(execute=router.execute, allow_calls=allow_calls, numbers=all_numbers, open_screen=open_again, screen=None)
        parts["summary_connection"] = connection
        try:                                        # so that a second start on the same chats can be refused
            (Path(q.store.path).parent / "app_running.json").write_text(json.dumps(dict(port=port, pid=os.getpid())), encoding="utf-8")
        except OSError:
            pass
        print("Connected: summary agent, number engine, LangGraph. Paid calls made: 0. Search and its checks are unchanged.")
        print("Question planner:", "patient (a clumsy plan is cleaned, not refused)" if patient else "NOT FOUND, still the strict one. Tell Claude.")
        print(f"Chat backup saved ({chats} chats): {safe}")
        return connection
    finally:
        q.gate.release()
