"""The free rehearsal: a copy of the code and the chats, a key that cannot pay. Nothing of yours is touched.

In:  the project folder and the chats folder
Out: a list of OK or FAIL
"""
import contextlib
import hashlib
import io
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from start.backend import build, paying_client, serve

SCREEN = Path(__file__).resolve().parent.parent / "screen.py"


def copy_of(root, chats, to):
    """A full rehearsal copy: the code, and the chats with their PDFs. SQLite makes its own safe copy of an open database."""
    leave = shutil.ignore_patterns("__pycache__", "*.bak", "*.lock", ".lock", "*-wal", "*-shm", "*-journal", "backups")
    shutil.copytree(root / "app", to / "app", ignore=leave)
    if (root / ".streamlit").is_dir():
        shutil.copytree(root / ".streamlit", to / ".streamlit", ignore=shutil.ignore_patterns("secrets*"))
    there = to / "d"                       # short names: Windows stops at 260 characters
    there.mkdir()

    def copy_file(source, target):
        with open(source, "rb") as f:
            is_db = f.read(16) == b"SQLite format 3\x00"
        if not is_db:
            return shutil.copy2(source, target)
        with closing(sqlite3.connect(Path(source).resolve().as_uri() + "?mode=ro", uri=True)) as a, closing(sqlite3.connect(target)) as b:
            a.backup(b)
        return target
    if not (chats / "research.db").is_file():        # the very first start
        return there
    copy_file(chats / "research.db", there / "research.db")
    if (chats / "documents").is_dir():
        shutil.copytree(chats / "documents", there / "documents", ignore=leave, copy_function=copy_file)
    return there


def small_pdf(path):
    """For a first start, when there is no PDF to upload again."""
    import pymupdf
    with pymupdf.open() as d:
        page = d.new_page()
        page.insert_textbox((50, 50, 550, 750), "Rehearsal Limited. Earnings conference call for the quarter ended September 30, 2026.\n\n"
                            + "Moderator: Good afternoon and welcome to the call.\n\n" + "Chairman: Revenue for the quarter was Rs. 100 crore against Rs. 90 crore last year. " * 6)
        d.save(path)
    return path


class CannotPay:
    """Stands where the OpenAI client would be. A rehearsal has no key, so it cannot spend."""
    def __init__(self):
        def refuse(**_):
            raise RuntimeError("A rehearsal makes no paid calls")
        self.responses = self.embeddings = SimpleNamespace(create=refuse)


def rehearse(root, chats, keep):
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (root / "app").glob("*.py")}
    to = Path(tempfile.mkdtemp(prefix="fa_"))
    results, server, thread, connection = [], None, None, None

    def step(name, do):
        start = time.time()
        try:
            said = do()
            good = True
        except Exception as error:
            logging.getLogger("rehearsal").debug("step failed", exc_info=True)
            good, said = False, f"{type(error).__name__}: {str(error)[:300]}"
        results.append(good)
        print(f"  {'OK   ' if good else 'FAIL '} {name}: {said} ({time.time() - start:.1f} s)", flush=True)
        return good

    box = {}
    try:
        print("\nREHEARSAL. Your real chats, code and notebook are not touched.\n")

        def copying():
            box["chats"] = copy_of(root, chats, to)
            sys.path.insert(0, str(to))
            return "code, chats and PDFs copied to a temporary folder"

        def building():
            with contextlib.redirect_stdout(io.StringIO()):
                box["api"], box["gate"], box["port"], box["parts"] = build(root, box["chats"], CannotPay())
            return f"all parts built, older code taken from the copy: {Path(sys.modules['app.q2g_integration'].__file__).is_relative_to(to)}"

        def connecting():
            from start.connect import connect        # here, because it needs the copied app folder
            with contextlib.redirect_stdout(io.StringIO()) as told:
                box["connection"] = connect(box["parts"], to)
            return "summary agent, number engine, search agent" + (", patient planner" if "patient (" in told.getvalue() else ". The planner is the strict one, tell Claude")

        def serving():
            box["server"], box["thread"] = serve(box["api"], box["port"])
            return f"backend answers on its own address, port {box['port']}"
        good = step("Copy", copying) and step("Build", building) and step("Connect", connecting) and step("Start", serving)
        connection, server, thread = box.get("connection"), box.get("server"), box.get("thread")
        if good:
            from app.ui_client_final import BackendClient
            web = BackendClient(box["port"])
            store = box["api"].state.research_store

            def opening():
                listed = web.request("GET", "/research/chats")["chats"]
                with store.connect() as db:
                    saved = db.execute("SELECT COUNT(*) FROM chats").fetchone()[0]
                turns = sum(len(web.request("GET", f"/research/chats/{c['chat_id']}")["history"]) for c in listed)
                box["listed"] = listed
                if not listed:
                    if (chats / "research.db").is_file() and saved:
                        raise RuntimeError(f"{saved} chats are saved, but none is listed")
                    return "none yet, this is a first start"
                return f"{len(listed)} chats listed, {saved} saved, {turns} earlier answers open"

            def asking():
                tried = 0
                if not box["listed"]:
                    return "nothing to ask yet"
                for c in box["listed"]:
                    for d in store.load(c["chat_id"])["documents"]:
                        if d.get("research_ready") is not True or tried >= 40:
                            continue
                        for question in ("What was the revenue?", "What was the profit after tax?"):
                            tried += 1
                            r = web.request("POST", "/documents/ask", session_id=c["chat_id"], json=dict(package_sha256=d["package_sha256"], question=question, summarize=False))
                            said = (r.get("response") or {})
                            if said.get("answered_by") == "numbers" and r["status"] == "complete":
                                return f"{question} -> " + said["answer"]["claims"][0]["claim"][:150]
                raise RuntimeError(f"no saved number answered ({tried} tries). Summarise one PDF first, or tell Claude")

            def uploading():
                from app import document_backend_v2 as backend
                known = [(c["chat_id"], d) for c in box["listed"] for d in store.load(c["chat_id"])["documents"] if d.get("research_ready") is True]
                sources = sorted((p for p in (box["chats"] / "documents").rglob("*.pdf")), key=lambda p: p.stat().st_size)
                if not sources:
                    sources = [small_pdf(to / "small.pdf")]
                usual = backend.classify_session_document       # recognising a new company can need one paid call, so here the answer is given
                backend.classify_session_document = lambda *_: dict(status="clarification_required", metadata=dict(company="Rehearsal Limited", document_type="earnings_transcript"),
                                                                    missing_fields=["document_period_end"], metadata_verified=False, llm_tokens=0)
                try:
                    chat = web.request("POST", "/sessions")["session_id"]
                    r = web.request("POST", "/documents/auto-upload", session_id=chat, params={"filename": "Rehearsal.pdf"}, content=sources[0].read_bytes(), headers={"Content-Type": "application/pdf"})
                    if r.get("research_ready") is not True or not web.request("GET", f"/research/chats/{chat}")["documents"]:
                        raise RuntimeError(f"upload ended with status {r.get('status')}: {r.get('message')}")
                    web.request("DELETE", f"/research/chats/{chat}")
                finally:
                    backend.classify_session_document = usual
                return f"a PDF was uploaded, read, saved in a new chat, and that chat was deleted ({len(known)} PDFs in your chats)"

            def showing():
                with contextlib.redirect_stdout(io.StringIO()):
                    connection["open_screen"]()
                from streamlit.testing.v1 import AppTest
                os.environ["RAG_BACKEND_PORT"] = str(box["port"])
                logging.disable(logging.WARNING)
                try:
                    page = AppTest.from_file(str(SCREEN), default_timeout=90).run()
                finally:
                    logging.disable(logging.NOTSET)
                if page.exception:
                    raise RuntimeError("the screen shows an error: " + page.exception[0].value[:200])
                return f"the screen draws without an error, {len(page.button)} buttons"
            for name, do in (("Old chats", opening), ("Free number", asking), ("Upload", uploading), ("Screen", showing)):
                step(name, do)

            def spending():
                if box["gate"].attempts:
                    raise RuntimeError(f"{len(box['gate'].attempts)} calls were tried")
                return "0"
            step("Paid calls", spending)

        def untouched():
            now = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (root / "app").glob("*.py")}
            if now != before:
                raise RuntimeError("files changed: " + ", ".join(sorted(k for k in set(now) | set(before) if now.get(k) != before.get(k))))
            return "all your app files are exactly as before"
        step("Your files", untouched)
        missing = False
        try:
            paying_client(root)
            print("  OK    API key found for the real start (not used, not shown)")
        except (SystemExit, Exception) as error:
            missing = True
            print("  NOTE  API key:", str(error)[:150])
        passed = all(results)
        print("\n" + ("REHEARSAL PASSED. Put your API key into .env, then the app can start." if passed and missing else "REHEARSAL PASSED. The app can start." if passed else "REHEARSAL FAILED. Nothing of yours changed. Send this whole output to Claude."))
        print("Python:", sys.executable)
        if keep and good:
            input("\nThe rehearsal app is open in the browser address above. Press Enter to close it. ")
        return 0 if passed else 1
    finally:
        stop(connection, server, thread)
        os.chdir(root)
        shutil.rmtree(to, ignore_errors=True)
        if to.exists():
            print("Windows still holds some rehearsal files. You can delete this folder later:", to)


def stop(connection, server, thread):
    screen = (connection or {}).get("screen")
    if screen is not None and screen.poll() is None:
        screen.terminate()
        screen.wait(timeout=20)
    if server is not None:
        server.should_exit = True
        thread.join(timeout=20)
