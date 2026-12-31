"""The chat screen. It only shows and sends; all research happens in the backend.

In:  what you type or upload
Out: the answer, drawn in the browser
"""
import hashlib
import os
import re
import sys
import threading
import time
import types
from datetime import datetime
from pathlib import PureWindowsPath

import httpx
import streamlit as st

demo = sys.modules.get("demo.site")                  # only in the online demo, None in the normal app
if not demo:
    import away
    away.install()                                   # before the links are used

from app.frontend import render_response
from app.report_dialogue_final import conversation_message
from app.report_presentation_source_v3 import citation_links, literal, source_link
from app.research_quality_presentation_v1 import show_comparison
from app.ui_client_final import BackendClient, UIError

from reading.pdf_reader import TRUE_KIND, other_kind, read_call
from shared.text_tools import period_index
from summaries.page_view import show_in_chat

st.set_page_config(page_title="Financial Research", page_icon="📊", layout="wide")
DARK_MODE = getattr(getattr(st.context, "theme", None), "type", None) == "dark"
BACK = st.get_option("theme.backgroundColor") or ("#171614" if DARK_MODE else "#ffffff")
st.markdown("""<style>
.block-container{max-width:1120px;padding-top:0;padding-bottom:7rem}
div:has(>.st-key-documents){position:sticky;top:0;z-index:60}
.st-key-documents{background:BACKDROP;border-bottom:1px solid rgba(128,128,128,.28);padding:3.4rem 0 .6rem}
.st-key-documents a{text-decoration:none}.st-key-documents p{margin:0 0 .75rem}
.st-key-chats{gap:.15rem}.st-key-chats button,.st-key-chats button>div{justify-content:flex-start;text-align:left}
.st-key-chats button p{line-height:1.3}.st-key-chats [data-testid=stHorizontalBlock]{gap:.2rem;align-items:center}
.st-key-chats [data-testid=stPopover] button{border:0;background:transparent;padding:.2rem;min-height:2rem;opacity:.65}.st-key-chats [data-testid=stPopover] button:hover{opacity:1}
</style>""".replace("BACKDROP", BACK), unsafe_allow_html=True)

backend = BackendClient(int(os.environ.get("RAG_BACKEND_PORT", "8000")))
if not demo:
    away.show_page(backend.url)
state = st.session_state
KIND = {"earnings_transcript": "Earnings call", "investor_presentation": "Presentation", "annual_report": "Annual report",
        "quarterly_results": "Results", "rating_update": "Credit rating"}
WORDS = {"earnings_transcript": r"\b(?:call|transcript|concall)\b", "investor_presentation": r"\b(?:presentation|ppt|deck|slides?)\b", "annual_report": r"\bannual report\b",
         "quarterly_results": r"\bresults? (?:document|pdf|file)\b", "rating_update": r"\b(?:rating|icra|crisil|care)\b"}


SUMMARISE = re.compile(r"^\W*(?:please |now |can you |could you )*(?:summari[sz]e|give me (?:a |the )?summary|summary\W*$|(?:regenerate|refresh|rebuild) (?:the )?(?:summary|report))\b", re.I)


def ready(d):
    return bool(d) and d.get("status", "text_evidence_ready") == "text_evidence_ready" and d.get("research_ready") is True and isinstance(d.get("package_sha256"), str)


def info(d):
    return d.get("identified_metadata") or {}


def summaries(turn):
    return (((turn or {}).get("response") or {}).get("summary_report") or {}).get("results") or []


@st.cache_data(show_spinner=False, max_entries=500)
def quarter_inside(chat_id, package):
    r = httpx.get(getattr(source_link, "inside", source_link)(backend.url, chat_id, package), timeout=30, trust_env=False)
    r.raise_for_status()                             # a failed read is not remembered, so the next refresh tries again
    try:
        return read_call(r.content)["quarter"]
    except ValueError:
        return "kind " + other_kind(r.content)       # saved as a call, but it is a rating report, a presentation ...


def call_quarter(chat_id, package):
    """The quarter written inside an earnings call, so three calls are not all just 'Earnings call'. Free."""
    try:
        return quarter_inside(chat_id, package)
    except Exception:
        return ""


def quarters(history, chat_id=None, docs=()):
    """package -> quarter, from the calls themselves and from the summaries already made in this chat."""
    inside, wrong = {}, set()
    for d in docs:
        saved = d.get("document_type") or info(d).get("document_type")
        if not chat_id or not ready(d) or saved not in (None, "earnings_transcript"):
            continue
        said = call_quarter(chat_id, d["package_sha256"])
        kind = TRUE_KIND.get(said.removeprefix("kind ")) if said.startswith("kind ") else None
        if kind == "rating_update" or kind and saved:      # the same rule as in chat_pdfs.true_kind. The saved chat is not changed
            d["document_type"] = kind
            wrong.add(d["package_sha256"])
        elif saved and said and not said.startswith("kind "):
            inside[d["package_sha256"]] = said
    made = {x["package"]: x["data"]["latest"]["quarter"] for _, t in history for x in summaries(t) if x["kind"] == "call" and x.get("package")}
    return inside | {p: q for p, q in made.items() if p not in wrong}      # an old summary that took a rating report for a call gives it no quarter


def doc_label(d, known):
    return " · ".join([KIND.get(d.get("document_type") or info(d).get("document_type"), "Document")] + [x for x in (known.get(d["package_sha256"]),) if x])


def used_by(turn):
    """Every PDF an answer was read from."""
    r = (turn or {}).get("response") or {}
    many = [p for p in r.get("summary_packages") or r.get("answer_packages") or [] if p]
    one = (r.get("document_research") or {}).get("package_sha256")
    return many or [x["package"] for x in summaries(turn) if x.get("package")] or ([one] if one else [])


@st.cache_data(show_spinner=False, max_entries=300)
def chat_facts(chat_id, revision):
    """For the list on the left: what is inside a chat. Asked again only when the chat has changed."""
    c = backend.request("GET", f"/research/chats/{chat_id}")
    turns = [tuple(t) for t in c["history"]]
    names = quarters(turns, chat_id, c["documents"])
    parts = [names.get(d.get("package_sha256")) or KIND.get(d.get("document_type") or info(d).get("document_type"), "Document") for d in c["documents"]]
    return dict(empty=not turns and not c["documents"], about=", ".join(dict.fromkeys(parts)))


def choose(question, docs, history, known=None):
    """The user never picks a PDF. Use the one the question names, else the one being discussed, else the newest."""
    q, known = question.casefold(), known or quarters(history)
    named = [d for d in docs if (d.get("name") or "").casefold().removesuffix(".pdf") and (d.get("name") or "").casefold().removesuffix(".pdf") in q]
    if named:
        return named[-1]
    for kind, words in WORDS.items():
        if kind == "quarterly_results" and SUMMARISE.match(question):
            words = r"\bresults?\b"                  # "summarise the results" means the filing, not the call
        same = [d for d in docs if (d.get("document_type") or info(d).get("document_type")) == kind]
        if same and re.search(words, q):
            docs = same
            break
    asked = [period_index(m) for m in re.findall(r"q[1-4]\W*fy\W*(?:20)?\d\d", q)]
    match = [d for d in docs if known.get(d["package_sha256"]) and period_index(known[d["package_sha256"]]) in asked]
    if match:
        return match[-1]
    seen = {p for _, turn in history if ((turn or {}).get("response") or {}).get("final_action") in ("return_answer", "return_partial_answer") for p in used_by(turn)}
    done = {p for _, turn in history for p in ((turn or {}).get("response") or {}).get("summary_packages") or []}
    wants = bool(SUMMARISE.match(question))
    unseen = [d for d in docs if d["package_sha256"] not in (done if wants else seen)]
    if unseen and (wants or docs[-1] in unseen):     # something was added: it is about that, and of several calls the latest quarter
        last = [d for d in unseen if (d.get("document_type") or info(d).get("document_type")) == (unseen[-1].get("document_type") or info(unseen[-1]).get("document_type"))]
        return max(reversed(last), key=lambda d: period_index(known.get(d["package_sha256"]) or "") or 0)
    keys = {d["package_sha256"]: d for d in docs}
    for _, turn in reversed(history):
        used = (((turn or {}).get("response") or {}).get("document_research") or {}).get("package_sha256")
        if used in keys:
            return keys[used]
    return docs[-1]


def show_ending(turn, r):
    """No answer is not one thing. Say which: a question back, not in the PDF, not provable, needs approval, or a fault."""
    text = turn.get("message") or r.get("message") or r.get("clarification") or "No sufficiently supported answer was found in this document."
    if not demo and away.is_away():                  # nobody can type into the black window from there
        text = re.sub(r"Type \d+ in the black window of the app and press Enter", "Press “Allow 30 paid calls” on the left", text)
    outcome = r.get("outcome")
    if demo and outcome in ("needs_approval", "technical"):
        st.warning(demo.why_not(), icon=":material/hourglass_empty:")
    elif outcome == "not_found":
        st.info(literal(text), icon=":material/search_off:")
    elif outcome == "not_proven":
        st.warning(literal(text), icon=":material/rule:")
    elif outcome == "needs_approval":
        st.warning(literal(text), icon=":material/payments:")
    elif outcome == "technical":
        st.error(literal(text), icon=":material/cloud_off:")
    else:
        st.write(text)


def show_numbers(table, links):
    """Exact figures. Every reported number opens its own page, a calculated one says how."""
    def cell(c):
        if not c:
            return "–"
        url = links(c["ids"][0]) if c["ids"] and not c.get("calculated") else None
        return f"[{literal(c['text'])}]({url})" if url else literal(c["text"]) + (" *(calculated)*" if c.get("calculated") else "")

    def moved(row):
        x = row["change"]
        if x is None:
            return "–"
        text = "no change" if abs(x) < .05 else f"{'▲' if x > 0 else '▼'} {abs(x):.1f}{' points' if row['unit'] == '%' else '%'}"
        return text if abs(x) < .5 or row["metric"] in ("debt", "capex") else f":{'green' if x > 0 else 'red'}[{text}]"
    lines = ["| | " + " | ".join(literal(c) for c in table["columns"]) + " |", "|---|" + "---:|" * len(table["columns"])]
    for row in table["rows"]:
        cells = [cell(c) for c in row["cells"]] + ([cell(row["prior"])] if table["one"] else [])
        lines.append(f"| **{literal(row['name'])}** | " + " | ".join(cells + [moved(row)]) + " |")
    st.markdown("\n".join(lines))
    for row in table["rows"]:
        for how in row["how"]:
            st.caption("Calculated: " + literal(how))


def show_answer(turn, chat, documents):
    """Verified claims with page links. Same release rules as the earlier screen."""
    r = turn.get("response") or {}
    if not isinstance(r, dict) or r.get("final_action") not in ("return_answer", "return_partial_answer") or not isinstance(r.get("answer"), dict):
        show_ending(turn, r if isinstance(r, dict) else {})
        return
    shown, answer = r.get("verified_presentation") or {}, r["answer"]
    package = (r.get("document_research") or {}).get("package_sha256")
    evidence = {e["evidence_id"]: e for e in r.get("evidence", []) if "evidence_id" in e}
    owner = r.get("evidence_packages") or {}         # with several PDFs, every source opens its own PDF
    docs = {d["package_sha256"]: d for d in documents}

    def page_link(i):
        return source_link(backend.url, chat, owner.get(i, package), (evidence[i].get("metadata") or {}).get("page")) if i in evidence else None

    def sources(ids):
        return " · ".join(citation_links([i], evidence, backend.url, chat, owner.get(i, package)) for i in ids)
    gone = []
    if r["final_action"] == "return_partial_answer" or shown.get("partial") or answer.get("status") == "partial":
        gone = answer.get("missing") or []
        gone = [literal(str(m)).rstrip(". ") for m in ([gone] if isinstance(gone, str) else gone) if not str(m).startswith("One point is left out")]
        st.warning("**I could not find or prove this part** in the passages I read: " + "; ".join(gone) + ". It may still be in the PDF.\n\nThis is what I could prove:" if gone else "Partial answer. What is missing is listed below.")
    calc = r.get("document_calculation") or {}
    cited = calc.get("citations") or []
    if (calc.get("status") == "calculated" and calc.get("method") == "deterministic_calculation" and cited and all(c in evidence for c in cited)
            and {"current_period", "previous_period", "current_value", "previous_value", "growth_percent", "unit"} <= set(calc)):
        name = str(calc.get("metric", "revenue")).replace("_", " ").upper()
        st.markdown(f"**{literal(name)} growth: {literal(calc['growth_percent'])}%**")
        st.table([{"Period": calc[f"{k}_period"], name: calc[f"{k}_value"], "Unit": calc["unit"]} for k in ("current", "previous")])
        st.markdown("Source: " + sources(cited))
    claims = shown.get("claims") if shown.get("verification_status") == "synthesis_claims_verified" else answer.get("claims")
    claims = [c for c in claims or [] if c.get("citations") and all(i in evidence for i in c["citations"]) and isinstance(c.get("claim"), str) and c["claim"].strip()]
    used = set(cited) | {i for c in claims for i in c["citations"]}
    table, gaps = r.get("number_table"), r.get("differences") or []
    if table and (len(table["rows"]) > 1 or not table["one"]):
        show_numbers(table, page_link)
        claims = [c for c in claims if c.get("category") != "financial_performance"]      # they are in the table
    if claims:
        boxed, group = {g["claim"] for g in gaps}, None
        for n, c in enumerate(claims):
            if n in boxed:                           # told in the box below, next to both quotes
                continue
            if c.get("group") and c["group"] != group:      # answers from before the research agent
                group = c["group"]
                st.markdown(f"**{literal(group)}**")
            st.markdown(("- " if group else f"{n + 1}. " if r.get("ranked") else "") + literal(c["claim"]) + "  " + sources(c["citations"]))
    said = set()
    for g in gaps:
        text = claims[g["claim"]]["claim"] if g["claim"] is not None and g["claim"] < len(claims) else g["text"]
        quotes = [f"{literal(x['document'])}: “{literal(x['quote'])}” {sources([x['id']])}" for x in g["sides"] if x["id"] in evidence]
        if text not in said:
            said.add(text)
            st.warning("**Two numbers for the same period**\n\n" + "\n\n".join([literal(text)] + quotes), icon=":material/compare_arrows:")
    for note in r.get("number_notes") or []:
        st.caption("ⓘ " + literal(note))
    missing = answer.get("missing") or []
    missing = [m for m in ([missing] if isinstance(missing, str) else missing) if literal(str(m)).rstrip(". ") not in gone]      # said at the top already
    if missing:
        with st.expander("What could not be answered", expanded=r["final_action"] == "return_partial_answer"):
            for m in missing:
                st.markdown("- " + literal(m))
    if used:
        with st.expander("Source passages"):
            for i in evidence:
                if i in used:
                    st.markdown((f"{literal(doc_label(docs[owner[i]], known))} · " if len(set(owner.values())) > 1 and owner.get(i) in docs else "") + sources([i]))
                    st.text(evidence[i].get("text", ""))
    read = [docs[p] for p in r.get("answer_packages") or [package] if p in docs]
    if read:
        n = r.get("provider_attempts")
        st.caption("Read from: " + literal(", ".join(doc_label(d, known) for d in read)) + (" · from verified numbers, free" if r.get("answered_by") == "numbers" and not n else f" · {n} AI calls" + (" (" + ", ".join(f"{k} {v}" for k, v in r["call_steps"].items()) + ")" if isinstance(r.get("call_steps"), dict) and r["call_steps"] else "") if n else ""))


def ask_thumb(turn):
    """Was this right? Goes to the dashboard."""
    run = ((turn or {}).get("response") or {}).get("watch_id")
    if not run:
        return
    said = st.feedback("thumbs", key="thumb_" + run)
    if said is not None and state.get("said_" + run) != said:
        state["said_" + run] = said
        try:
            backend.request("POST", "/watch/thumb", params=dict(id=run, good=bool(said)))
        except UIError:
            pass


def show_turn(turn, chat, documents, last, history=()):
    report = ((turn or {}).get("response") or {}).get("summary_report")
    if report:
        show_in_chat(report, lambda p: source_link(backend.url, chat, p) if p else None, history, {d["package_sha256"] for d in documents}, short=not last)
    elif (turn.get("response") or {}).get("research_report") and earlier_report(turn, chat):
        pass
    elif show_comparison(turn, backend.url, chat):
        pass
    elif turn.get("intent") in ("document_summary", "document_research") or (turn.get("response") or {}).get("document_research"):
        show_answer(turn, chat, documents)
    elif turn.get("response") is None and turn.get("message"):
        st.write(turn["message"])
    else:
        render_response(turn)


def earlier_report(turn, chat):
    from app.report_presentation_source_v3 import show_report
    return show_report(turn, backend.url, chat)


def send(chat, question, documents, history, known=None):
    summarise = bool(SUMMARISE.match(question)) and not re.search(r"\b(?:all|both|every|each|whole|entire|thread|company|everything|documents|pdfs|files|overall)\b", question, re.I)
    if not documents or conversation_message(question) is not None:
        return backend.request("POST", "/ask", session_id=chat, json={"question": question, "company": None})
    d = choose(question, documents, history, known)
    return backend.request("POST", "/documents/ask", session_id=chat, json={"package_sha256": d["package_sha256"], "question": question, "summarize": summarise})


def upload(chat, file):
    data = file.getvalue()
    if not data or b"%PDF-" not in data[:1024]:
        return f"{file.name} is not a readable PDF."
    name = file.name
    if len(name) > 150 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]*[.]pdf", name, re.I | re.ASCII) or PureWindowsPath(name).is_reserved():
        name = "Document_" + hashlib.sha256(data).hexdigest()[:24] + ".pdf"
    try:
        r = backend.request("POST", "/documents/auto-upload", session_id=chat, params={"filename": name}, headers={"Content-Type": "application/pdf"}, content=data)
        if r.get("status") == "clarification_required" and r.get("pending_id"):      # the text can be read even without a date
            r = backend.request("POST", "/documents/clarify", session_id=chat, json={"pending_id": r["pending_id"], "metadata": {}})
        return None if ready(r) else f"{file.name}: {r.get('message') or 'the text could not be read. It may be a scan.'}"
    except UIError as error:
        if getattr(error, "status", None) == 409:
            raise
        return f"{file.name}: {error}"


# One job per chat, done in the background. Refreshing, clicking or opening another tab cannot lose it or send it twice.
@st.cache_resource
def job_board():
    return {}


def patiently(job, action):
    """The backend does one thing at a time. If it is busy, nothing was submitted, so waiting and asking again is safe."""
    for _ in range(300):
        try:
            return action()
        except UIError as error:
            if getattr(error, "status", None) != 409:
                raise
            job["note"] = "Waiting for an earlier request to finish"
            time.sleep(3)
    raise UIError("An earlier request is still running after 15 minutes. Check the black window of the app.")


def work(job, chat, files, question, known):
    try:
        for n, f in enumerate(files, 1):
            job["note"] = f"Reading PDF {n} of {len(files)}: {f.name}"
            problem = patiently(job, lambda: upload(chat, f))
            if problem:
                job["problems"].append(problem)
        if question:
            saved = backend.request("GET", f"/research/chats/{chat}")
            docs = [d for d in saved["documents"] if ready(d)]
            job["note"] = "Working on your question"
            if files and not docs:
                return
            patiently(job, lambda: send(chat, question, docs, [tuple(t) for t in saved["history"]], known))
    except UIError as error:
        job["problems"].append(str(error))
    except Exception as error:
        job["problems"].append(f"Something went wrong on this screen ({type(error).__name__}). Your PDFs and chats are safe.")
    finally:
        job["done"] = True


def start(chat, files, question, known):
    refused = demo.admit() if demo else None
    if refused:
        state.problems = [refused]
        return
    job = dict(files=[f.name for f in files], question=question, note="Starting", problems=[], done=False, since=time.time())
    job_board()[chat] = job
    threading.Thread(target=work, args=(job, chat, files, question, known), daemon=True).start()


def all_chats():
    """The only place that lists chats. In the online demo a visitor gets only his own."""
    found = backend.request("GET", "/research/chats")["chats"]
    return demo.mine(found) if demo else found


# ---------------------------------------------------------------- sidebar: chats
try:
    chats = all_chats()
    if state.get("chat") not in {c["chat_id"] for c in chats}:
        state.chat = chats[0]["chat_id"] if chats else backend.request("POST", "/sessions")["session_id"]
        chats = all_chats()
    saved = backend.request("GET", f"/research/chats/{state.chat}")
except UIError as error:
    st.error(f"The research backend is not answering. Keep the black window of the app open, then reconnect. ({error})")
    st.button("Reconnect")
    st.stop()

chat, history = state.chat, [tuple(t) for t in saved["history"]]
job = job_board().get(chat)
if job and job["done"]:
    state.problems = state.get("problems", []) + job["problems"]
    job_board().pop(chat, None)
    job = None
everything = [d for d in saved["documents"] if d.get("package_sha256") or d.get("pending_id")]
documents = [d for d in everything if ready(d)]

def new_chat():
    empty = next((c["chat_id"] for c in chats if facts[c["chat_id"]]["empty"]), None)     # reuse an unused chat
    state.chat = empty or backend.request("POST", "/sessions")["session_id"]


facts = {c["chat_id"]: chat_facts(c["chat_id"], c["revision"]) for c in chats}
with st.sidebar:
    st.subheader("📊 FilingTrace" if demo else "📊 Financial Research")
    if demo:
        demo.about()
    elif st.button("New chat", icon=":material/add:", width="stretch"):
        new_chat()
        st.rerun()
    if not demo:
        away.money(backend.url)
        if state.get("cloud"):
            st.caption(state.cloud.replace("$", "\\$"))
    st.caption("Sample companies" if demo else "Your chats")
    with st.container(key="chats"):
        for c in chats:
            key, fact = c["chat_id"], facts[c["chat_id"]]
            if fact["empty"] and key != chat:
                continue
            row = st.columns([6, 1])
            when = datetime.fromtimestamp(c["updated_at"]).strftime("%d %b")
            if row[0].button(f"{literal(c['title'])}  \n:small[:gray[{literal(' · '.join(x for x in (fact['about'], when) if x))}]]", key="chat_" + key, type="secondary" if key == chat else "tertiary", width="stretch"):
                state.chat = key
                st.rerun()
            if demo:
                continue
            with row[1].popover("", icon=":material/more_vert:", type="tertiary", help="Delete this chat"):
                st.write(f"Delete **{literal(c['title'])}** and its PDFs? This cannot be undone.")
                if st.button("Delete", key="delete_" + key, type="primary", icon=":material/delete:"):
                    try:
                        backend.request("DELETE", f"/research/chats/{key}")
                        if key == chat:
                            state.pop("chat", None)
                    except UIError as error:
                        state.problems = [str(error)]
                    st.rerun()

# ---------------------------------------------------------------- top line: what this chat is about
known = quarters(history, chat, documents)
if documents:
    with st.container(key="documents"):
        company = next((info(d).get("company") for d in reversed(documents) if info(d).get("company")), None)
        st.markdown(f"**{literal(company or saved['title'])}**  ·  " + "  ·  ".join(f"[📄 {literal(doc_label(d, known))}]({source_link(backend.url, chat, d['package_sha256'])})" for d in documents))

else:
    st.html("<div style='height:3.4rem'></div>")

# ---------------------------------------------------------------- the conversation
def attachment(d):
    name = d.get("name") or d.get("source") or "PDF"
    code_name = re.fullmatch(r"(?:Document_)?[0-9a-f-]{20,}\.pdf", name, re.I)       # a name like af35c243-2088-....pdf says nothing
    return doc_label(d, known) if code_name else f"{doc_label(d, known)} ({name})"


names = {d["package_sha256"]: attachment(d) for d in documents}
if not history and not documents and not job:
    st.markdown("## What would you like to research?")
    st.write("Add a PDF with the **+** below, then talk to it: *summarise it*, *why did margins fall?*, *compare it with last quarter*. "
             "Earnings calls, presentations, annual reports, credit ratings and results all work.")
met = set()
for n, (question, turn) in enumerate(history):
    attached = [p for p in dict.fromkeys(used_by(turn)) if p in names and p not in met]      # a PDF appears where it joined the conversation
    met |= set(attached)
    with st.chat_message("user"):
        for p in attached:
            st.caption("📎 " + literal(names[p]))
        st.write(question)
    with st.chat_message("assistant"):
        show_turn(turn, chat, documents, last=n == len(history) - 1, history=history[:n + 1])
        ask_thumb(turn)
fresh = [d for d in documents if d["package_sha256"] not in met]
if fresh and not job:
    with st.chat_message("user"):
        for d in fresh:
            st.caption("📎 " + literal(names[d["package_sha256"]]))
    with st.chat_message("assistant"):
        many = len(fresh) > 1
        if history:
            st.write("Added, but not summarised yet: **" + literal(", ".join(doc_label(d, known) for d in fresh)) + "**. Type *summarise* and I will do " + ("these." if many else "it."))
        else:
            st.write((f"I have read all {len(fresh)}" if many else "I have read it") + ". Ask me to summarise, or ask any question about " + ("them." if many else "it."))
for d in everything:
    if not ready(d):
        st.warning(f"{d.get('name') or 'A PDF'} could not be read. It may be a scan.")
where = f"{chat}:{len(history)}"
if history and state.get("place") != where:          # open at the start of the newest answer, not at its end
    state.place = where
    try:
        st.html("""<script>(()=>{let moved=false;addEventListener('wheel',()=>moved=true,{once:true});[300,800,1500,2500].forEach(t=>setTimeout(()=>{
const all=[...document.querySelectorAll('[data-testid=stChatMessage]')],q=all[all.length-2-(BACKSTEP)],head=document.querySelector('.st-key-documents');if(!q||moved)return;
let box=q.parentElement;while(box&&!(box.scrollHeight>box.clientHeight+5&&/auto|scroll/.test(getComputedStyle(box).overflowY)))box=box.parentElement;
if(box)box.scrollTop+=q.getBoundingClientRect().top-(head?head.getBoundingClientRect().bottom:0)-12},t))})()</script>""".replace("BACKSTEP", "2" if fresh else "0"), unsafe_allow_javascript=True)
    except TypeError:
        pass
for problem in state.pop("problems", []):
    st.error(problem)

if job:
    with st.chat_message("user"):
        for name in job["files"]:
            st.caption("📎 " + literal(name))
        if job["question"]:
            st.write(job["question"])

    @st.fragment(run_every=2)
    def watch():
        if job["done"]:
            st.rerun()
        st.status(f"{job['note']}... {time.time() - job['since']:.0f} s", state="running")
        st.caption("A summary takes 1 to 2 minutes, several PDFs take longer. You can leave this page, the answer is saved in this chat.")
    with st.chat_message("assistant"):
        watch()

if demo and not job:
    ideas = demo.ideas(company if documents else None, history)
    if ideas:
        st.caption("Questions to try")
        for n, idea in enumerate(ideas):
            if st.button(idea, key=f"idea_{chat}_{n}"):
                start(chat, [], idea, known)
                st.rerun()
entry = st.chat_input("Working on your last message..." if job else "Ask anything about these filings..." if demo else "Ask anything about your PDFs, or add one...", accept_file=False if demo else "multiple", file_type=None if demo else ["pdf"], max_chars=500 if demo else 4000, key="composer_" + chat, disabled=bool(job))
if isinstance(entry, str):                           # without uploads the box gives plain text
    entry = types.SimpleNamespace(text=entry, files=[])
if entry is not None and not job and (entry.text.strip() or entry.files):
    start(chat, list(entry.files), entry.text.strip() or None, known)
    st.rerun()
