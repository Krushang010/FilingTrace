"""Starts the Financial Research app.

    python main.py --check     free rehearsal on a copy, nothing of yours is touched
    python main.py             the real app on your chats

In:  your chats folder and the API key in notebooks/.env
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

from start.backend import build, paying_client, serve
from start.rehearsal import rehearse, stop

HERE = Path(__file__).resolve().parent
USUAL = Path(r"D:\Gen AI\Agentic_RAG")
CHATS = Path("data") / "release1_validation" / "189f3b_e3jkpbrp"      # the live chats, PDFs and vectors


def project(given):
    for place in ([Path(given)] if given else [HERE, HERE.parent, USUAL]):
        if (place / "app" / "bootstrap.py").is_file():
            return place.resolve()
    raise SystemExit("I cannot find the project folder. Run: python main.py --project \"D:\\Gen AI\\Agentic_RAG\"")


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
        raise SystemExit("The app is already running (Notebook 10, or another window) on these chats. Close that one first. Nothing was changed.")
    if not (chats / "app_running.json").exists() and input("Is Notebook 10 closed? Two apps must not use the same chats. Type yes: ").strip().lower() != "yes":
        raise SystemExit("Nothing was started.")
    print("Starting. This takes about a minute.")
    client = paying_client(root)
    sys.path.insert(0, str(root))
    connection = server = thread = None
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            api, gate, port, parts = build(root, chats, client)
        from start.connect import connect        # here, because it needs the app folder of the project
        connection = connect(parts, root)
        server, thread = serve(api, port)
        if calls:
            connection["allow_calls"](calls)
        connection["open_screen"]()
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
        stop(connection, server, thread)
        client.close()
        try:
            (chats / "app_running.json").unlink(missing_ok=True)
        except OSError:
            pass
        print("The app is closed. Your chats are saved.")
    return 0


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true", help="rehearse on a copy, no paid calls")
    p.add_argument("--keep", action="store_true", help="with --check: leave the rehearsal app open until Enter")
    p.add_argument("--calls", type=int, default=0, help="allow this many paid calls right away")
    p.add_argument("--project")
    p.add_argument("--data", help="another data folder")
    a = p.parse_args()
    if not 0 <= a.calls <= 150:
        raise SystemExit("--calls must be between 0 and 150")
    os.environ["LANGSMITH_TRACING"] = os.environ["LANGCHAIN_TRACING_V2"] = "false"
    root = project(a.project)
    chats = Path(a.data).resolve() if a.data else root / CHATS
    if not (chats / "research.db").is_file():
        raise SystemExit(f"The chats were not found here: {chats}")
    return rehearse(root, chats, a.keep) if a.check else real(root, chats, a.calls)


if __name__ == "__main__":
    sys.exit(main())
