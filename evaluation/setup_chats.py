"""Builds a separate set of chats for the evaluation, one for each company. Your own chats are never opened.

In:  the PDFs in data/evaluation/pdfs (any file name), and documents.json
Out: the running app parts, and for each PDF its chat
"""
import contextlib
import hashlib
import io
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = ROOT / "data" / "evaluation"
DOCUMENTS = json.loads((HERE / "documents.json").read_text(encoding="utf-8"))


def pdfs(names):
    """Finds the PDFs by their fingerprint, so the file name does not matter."""
    folder = DATA / "pdfs"
    folder.mkdir(parents=True, exist_ok=True)
    here = {hashlib.sha256(p.read_bytes()).hexdigest(): p for p in folder.glob("*.pdf")}
    missing = [n for n in names if DOCUMENTS[n]["sha256"] not in here]
    if missing:
        raise SystemExit(f"These PDFs are not in {folder}:\n  " + "\n  ".join(missing))
    return {n: here[DOCUMENTS[n]["sha256"]] for n in names}


def open_app(names, client, wanted="tuning", refused=None):
    """Starts the app on the evaluation chats and uploads what is new. The company and the kind are given, so no upload costs a call."""
    if any(DOCUMENTS[n]["set"] != wanted for n in names):
        raise SystemExit("A locked PDF was asked for. The locked set is used once, at the end.")
    files = pdfs(names)
    from start.backend import build, serve
    from start.connect import connect
    chats = DATA / "chats"
    chats.mkdir(parents=True, exist_ok=True)
    with contextlib.redirect_stdout(io.StringIO()):
        api, gate, port, parts = build(ROOT, chats, client)
        connection = connect(parts, ROOT)
        server, thread = serve(api, port)
    from app import document_backend_v2 as backend
    from app.ui_client_final import BackendClient
    web, q, book = BackendClient(port), parts["q2g"], DATA / "chats.json"
    known = json.loads(book.read_text(encoding="utf-8")) if book.is_file() else {}
    saved = {c["chat_id"] for c in web.request("GET", "/research/chats")["chats"]}
    known = {company: chat for company, chat in known.items() if chat in saved}
    usual, where = backend.classify_session_document, {}
    try:
        for name in names:
            d = DOCUMENTS[name]
            chat = known.get(d["company"]) or web.request("POST", "/sessions")["session_id"]
            have = {x.get("source_sha256"): x.get("package_sha256") for x in q.store.load(chat)["documents"]} if chat in saved or chat in known.values() else {}
            if d["sha256"] not in have:
                facts = dict(company=d["company"], document_type=d["kind"], document_period_end=d["period_end"], publication_date=d["published"])
                facts = {k: v for k, v in facts.items() if v}
                backend.classify_session_document = lambda *_, facts=facts: dict(status="clarification_required", metadata=facts, missing_fields=[], metadata_verified=False, llm_tokens=0)
                r = web.request("POST", "/documents/auto-upload", session_id=chat, params={"filename": name + ".pdf"}, content=files[name].read_bytes(), headers={"Content-Type": "application/pdf"})
                if r.get("research_ready") is not True and refused is not None:
                    refused[name] = f"{r.get('status')}: {r.get('message')}"[:300]
                    known[d["company"]] = chat
                    continue
                if r.get("research_ready") is not True:
                    raise RuntimeError(f"{name}: upload ended with {r.get('status')}: {r.get('message')}")
                have = {x.get("source_sha256"): x.get("package_sha256") for x in q.store.load(chat)["documents"]}
            known[d["company"]] = chat
            where[name] = (chat, have[d["sha256"]])
            book.write_text(json.dumps(known, indent=1), encoding="utf-8")
    finally:
        backend.classify_session_document = usual
    return dict(q=q, gate=gate, web=web, connection=connection, server=server, thread=thread, where=where)
