"""Starts FilingTrace.

    python main.py --check     free rehearsal on a copy, nothing of yours is touched
    python main.py             the real app on your chats
    python main.py --watch     the dashboard: use, cost, speed, faults, quality. Free, also while the app is open

In:  your chats (made at the first start) and the API key in .env
Out: the chat screen in your browser
"""
import argparse
import contextlib
import io
import json
import os
import sys
import urllib.request
from pathlib import Path

from start.backend import build, paying_client, serve, settings
from start.rehearsal import rehearse, stop

HERE = Path(__file__).resolve().parent
CHATS = Path("data") / "chats"                                       # chats, PDFs and vectors
EARLIER = Path("data") / "release1_validation" / "189f3b_e3jkpbrp"     # where the owner's first chats are


def project(given):
    for place in ([Path(given)] if given else [HERE, HERE.parent]):
        if (place / "app" / "bootstrap.py").is_file():
            return place.resolve()
    raise SystemExit("I cannot find the project folder. Run: python main.py --project <the folder that holds app and Application>")


def notebook_running(chats):
    """start/connect.py leaves a small note with its address. If that address still answers, the chats are in use."""
    try:
        port = int(json.loads((chats / "app_running.json").read_text(encoding="utf-8"))["port"])
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as r:
            return r.status == 200
    except (OSError, ValueError, KeyError, TypeError):
        return False


def real(root, chats, calls):
    if notebook_running(chats):
        raise SystemExit("The app is already running in another window on these chats. Close that one first. Nothing was changed.")
    print("Starting. This takes about a minute.")
    client = paying_client(root)
    chats.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(root))
    connection = server = thread = watch = None
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            api, gate, port, parts = build(root, chats, client)
        from start.connect import connect        # here, because it needs the app folder of the project
        connection = connect(parts, root)
        from research import vector_search
        from shared import watch
        if (settings(root).get("VECTOR_SEARCH") or "").strip().lower() == "numpy":      # the way back
            vector_search.ENGINE = "numpy"
        print("Search by meaning:", "Qdrant" if vector_search.ENGINE == "qdrant" else "NumPy (VECTOR_SEARCH=numpy in .env)")
        tracing = watch.switch_on(settings(root))
        server, thread = serve(api, port)
        if calls:
            connection["allow_calls"](calls)
        connection["open_screen"]()
        print(tracing)
        print("The app is running. Paid calls are", f"open for {calls}." if calls else "closed.")
        while True:
            said = input("\nType a number (1-150) to allow that many paid calls, numbers, exam, or q to stop: ").strip().lower()
            if said in ("q", "quit", "stop", "exit"):
                break
            if said.isdigit() and 1 <= int(said) <= 150:
                connection["allow_calls"](int(said))
            elif said == "numbers":
                connection["numbers"]()
            elif said == "exam":
                import exam
                try:
                    exam.run(parts)
                except Exception as error:
                    print("The exam stopped:", error)
            elif said:
                print("Please type a number from 1 to 150, numbers, exam, or q.")
    except (KeyboardInterrupt, EOFError):
        print()
    finally:
        if watch:
            watch.wait_for_post()
        stop(connection, server, thread)
        client.close()
        try:
            (chats / "app_running.json").unlink(missing_ok=True)
        except OSError:
            pass
        print("The app is closed. Your chats are saved.")
    return 0


def dashboard(root, chats):
    import subprocess
    import threading
    import webbrowser
    print("The dashboard opens in your browser: http://127.0.0.1:8520   Press Ctrl+C here to close it.")
    threading.Timer(5, webbrowser.open, ["http://127.0.0.1:8520"]).start()
    try:
        return subprocess.call([sys.executable, "-m", "streamlit", "run", str(HERE / "dashboard.py"), "--server.address=127.0.0.1", "--server.port=8520", "--server.headless=true",
                                "--browser.gatherUsageStats=false", "--", str(root), str(chats)], cwd=str(root), stdout=subprocess.DEVNULL)
    except KeyboardInterrupt:
        return 0


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true", help="rehearse on a copy, no paid calls")
    p.add_argument("--watch", action="store_true", help="open the dashboard")
    p.add_argument("--keep", action="store_true", help="with --check: leave the rehearsal app open until Enter")
    p.add_argument("--calls", type=int, default=0, help="allow this many paid calls right away")
    p.add_argument("--project")
    p.add_argument("--data", help="another data folder")
    a = p.parse_args()
    if not 0 <= a.calls <= 150:
        raise SystemExit("--calls must be between 0 and 150")
    os.environ["LANGSMITH_TRACING"] = os.environ["LANGCHAIN_TRACING_V2"] = "false"
    root = project(a.project)
    chats = Path(a.data).resolve() if a.data else root / (EARLIER if (root / EARLIER / "research.db").is_file() else CHATS)
    if a.watch:
        return dashboard(root, chats)
    return rehearse(root, chats, a.keep) if a.check else real(root, chats, a.calls)


if __name__ == "__main__":
    sys.exit(main())
