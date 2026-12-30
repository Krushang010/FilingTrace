"""Writes down what happened to each question: which steps, how long, what they cost, what was found, what went wrong.

In:  the steps of the app, while a question is answered
Out: monitor.db next to your chats (always, only on this computer), and LangSmith if you switched it on

LangSmith is off until .env has both lines:  LANGSMITH_API_KEY=...   SEND_TO_LANGSMITH=yes
With LANGSMITH_TEXT=no only names, pages, times and costs are sent: no question, no answer, no passage.
Of an error only its kind and place are kept, never its words.
Watching must never stop or change an answer: every fault in here is swallowed and logged.
"""
import contextlib
import hashlib
import json
import logging
import queue
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from shared import live

LOG = logging.getLogger(__name__)
IN, OUT, EMBED = 1 / 1e6, 5 / 1e6, .02 / 1e6         # dollars per token
SLOW, DEAR = 30, .05                                 # seconds and dollars from which a question is marked
LINE = 400                                           # letters of a passage that are kept
_now, _lock = None, threading.RLock()                # the app answers one question at a time
_post, _client = queue.Queue(maxsize=200), None


def quiet(work):
    """Runs work. If it fails, the app goes on."""
    try:
        return work()
    except Exception as error:
        LOG.warning("Could not record this question (%s)", type(error).__name__)
        return None


def gate():
    return live.q.research.app._provider_factory()


def price(c):
    """-> dollars for what went in and what came out of one call"""
    return (c.get("input_tokens") or 0) * (IN if c["endpoint"] == "llm" else EMBED), (c.get("output_tokens") or 0) * OUT


def used(start, end=None):
    """Calls, tokens and dollars of the paid calls from number start on."""
    calls = [dict(a) for a in gate().attempts[start:end]]
    into, out = sum(c.get("input_tokens") or 0 for c in calls), sum(c.get("output_tokens") or 0 for c in calls)
    usd = sum(sum(price(c)) for c in calls)
    return dict(ai=calls, calls=len(calls), tokens_in=into, tokens_out=out, usd=round(usd, 6), failed=sum(c.get("status") == "failed" for c in calls))


def pieces(evidence):
    return [dict(document=e["source"].label, page=e["source"].pieces[e["piece"]]["metadata"].get("page"), text=e["source"].pieces[e["piece"]]["text"][:LINE]) for e in evidence or []]


def facts_of(name, out):
    """What is worth knowing about a step of the research agent."""
    if name in ("search", "look_further"):
        return dict(found=pieces(out.get("evidence")), how=(out.get("trace") or [""])[-1])
    if name == "write":
        d = out.get("draft") or {}
        return dict(claims=[c["claim"][:LINE] for c in d.get("claims") or []], missing=d.get("missing") or [])
    if name == "check":
        return dict(thrown_out=[dict(claim=c["claim"][:LINE], why=" ".join(map(str, c["why"]))[:LINE] if isinstance(c.get("why"), (list, tuple)) else str(c.get("why"))[:LINE]) for c in out.get("flagged") or []])
    if name == "understand":
        return dict(question=out.get("question"), phrases=out.get("phrases"), handoff=out.get("handoff"))
    return {}


@contextlib.contextmanager
def step(name, kind="chain"):
    """with step("numbers"): one line in the record of the running question. Without a running question it does nothing."""
    run = _now
    if run is None:
        yield {}
        return
    line = dict(name=name, kind=kind, start=time.time(), facts={})
    first = quiet(lambda: len(gate().attempts)) or 0
    try:
        yield line["facts"]
    except BaseException as error:
        line["error"] = type(error).__name__          # never its text: that can hold a question or a passage
        raise
    finally:
        line["seconds"] = round(time.time() - line["start"], 3)
        quiet(lambda: line.update(used(first)))
        run["steps"].append(line)


def node(name, work):
    """A step of the research graph, watched."""
    kind = {"search": "retriever", "look_further": "retriever", "write": "llm", "check": "llm", "repair": "llm"}.get(name, "chain")

    def watched(state):
        with step(name, kind) as facts:
            out = work(state)
            quiet(lambda: facts.update(facts_of(name, out)))
            return out
    return watched


def signals(run):
    """Marks set by code, without knowing the right answer. They say where to look first, not that the answer is wrong."""
    names, out = [s["name"] for s in run["steps"]], []
    if run["outcome"] == "technical":
        out.append("broken")
    if run.get("fell_back"):
        out.append("fallback")
    if any(s["name"] == "read_pdf" and s["facts"].get("blocked") for s in run["steps"]):
        out.append("reading")
    if run["outcome"] == "not_found" or "look_further" in names:
        out.append("search")
    if any(s["facts"].get("thrown_out") for s in run["steps"]):
        out.append("checker")
    if run["outcome"] == "partial":
        out.append("partial")
    if run["seconds"] > SLOW:
        out.append("slow")
    if run["usd"] > DEAR:
        out.append("expensive")
    return out


def database(path=None):
    db = sqlite3.connect(path or Path(live.q.store.path).parent / "monitor.db", timeout=10)
    db.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, at REAL, chat TEXT, company TEXT, route TEXT, outcome TEXT, seconds REAL, calls INTEGER, usd REAL, body TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS feedback (id TEXT PRIMARY KEY, at REAL, good INTEGER, why TEXT)")
    return db


def save(run):
    with contextlib.closing(database()) as db, db:
        db.execute("INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?,?,?,?,?,?)", (run["id"], run["at"], run["chat"], run["company"], run["route"], run["outcome"], run["seconds"], run["calls"], run["usd"], json.dumps(run, ensure_ascii=False, default=str)))


def rate(run_id, good, why=""):
    """The thumb under an answer."""
    with contextlib.closing(database()) as db, db:
        db.execute("INSERT OR REPLACE INTO feedback VALUES (?,?,?,?)", (run_id, time.time(), int(good), why[:500]))
    if _client:
        quiet(lambda: _post.put_nowait(("feedback", dict(id=run_id, good=good, why=why))))


def kind_of(error):
    """"ConnectionError: <words> at planner.py:12" -> "ConnectionError at planner.py:12". The words can be private, so they are dropped."""
    name, place = re.match(r"[A-Za-z_]\w{0,60}(?=:|$| at )", str(error)), re.search(r" at \w+\.py:\d+$", str(error))
    return (name[0] if name else "Error") + (place[0] if place else "")


def finished(run, r, first):
    a = r.get("answer") if isinstance(r.get("answer"), dict) else {}
    evidence = {e.get("evidence_id"): (e.get("metadata") or {}).get("page") for e in r.get("evidence") or []}
    claims = a.get("claims") or []
    spent = used(first)
    run["ai_outside"] = [c for c in spent.pop("ai") if not any(c["attempt"] == d["attempt"] for s in run["steps"] for d in s.get("ai") or [])]      # calls that belong to no step
    run.update(spent, seconds=round(time.time() - run["at"], 2), route=r.get("answered_by") or ("message" if not claims else "other"), outcome=r.get("outcome") or r.get("final_action") or "",
               answer=[c.get("claim", "")[:LINE] for c in claims], missing=[str(m)[:LINE] for m in (a.get("missing") or []) if isinstance(a.get("missing"), list)],
               message=str(r.get("message") or "")[:LINE], pages=sorted({evidence[i] for c in claims for i in c.get("citations") or [] if evidence.get(i)}))
    d = r.get("integration_diagnostics") or {}
    if d.get("error_type") or d.get("fell_back"):
        run["error"] = kind_of(d.get("error_type") or d["fell_back"])
    run["fell_back"] = bool(d.get("fell_back"))
    run["signals"] = signals(run)


def question(work, chat, company, text):
    """Runs work() for one question and writes down what happened. The answer gets the number of its record, for the thumb."""
    global _now
    run = new(chat, company, text)
    first = quiet(lambda: len(gate().attempts)) or 0
    with _lock:
        outer, _now = _now, run
    try:
        r = work()
    except BaseException as error:                   # it goes on to the caller as before, but not unseen
        name = type(error).__name__
        quiet(lambda: keep(run, dict(answered_by="none", outcome="technical", integration_diagnostics=dict(error_type=name)), first))
        raise
    finally:
        with _lock:
            _now = outer
    if quiet(lambda: keep(run, r, first)):
        r["watch_id"] = run["id"]
    return r


def new(chat, company, text):
    return dict(id=str(uuid.uuid4()), at=time.time(), chat=hashlib.sha256(str(chat).encode()).hexdigest()[:10], company=company or "", question=text, steps=[])


def keep(run, r, first):
    finished(run, r, first)
    save(run)
    if _client:
        _post.put_nowait(("run", run))
    return True


def routing(work, company, text):
    """The router. A fixed message, such as a greeting, or a fault ends the question already here."""
    run, first = new("", company, text), quiet(lambda: len(gate().attempts)) or 0
    try:
        plan = work()
    except BaseException as error:
        name = type(error).__name__
        quiet(lambda: keep(run, dict(answered_by="none", outcome="technical", integration_diagnostics=dict(error_type=name)), first))
        raise
    if plan.get("action") == "message":
        quiet(lambda: keep(run, dict(answered_by="message", outcome="message", message=plan.get("message")), first))
    return plan


# ---------------------------------------------------------------- LangSmith
def switch_on(settings):
    """settings: the lines of .env. -> what was switched on, in words"""
    global _client
    key, wanted = (settings.get("LANGSMITH_API_KEY") or "").strip(), (settings.get("SEND_TO_LANGSMITH") or "").strip().lower() in ("yes", "true", "1", "on")
    if not key or not wanted:
        return "LangSmith: off. The record stays on this computer."
    from langsmith import Client
    with_text = (settings.get("LANGSMITH_TEXT") or "yes").strip().lower() not in ("no", "false", "0", "off")
    project = (settings.get("LANGSMITH_PROJECT") or "FilingTrace").strip()
    place = (settings.get("LANGSMITH_ENDPOINT") or "https://api.smith.langchain.com").strip()
    logging.getLogger("langsmith").setLevel(logging.CRITICAL)      # it repeats every refusal in full. refused() says it once, in plain words
    _client = Client(api_key=key, api_url=place, workspace_id=(settings.get("LANGSMITH_WORKSPACE_ID") or "").strip() or None, tracing_error_callback=refused(place))
    threading.Thread(target=postman, args=(_client, project, with_text), daemon=True).start()
    return f"LangSmith: on, project {project}, " + ("with questions, answers and short passages." if with_text else "without any text.")


def refused(place):
    """What to do when LangSmith does not take a trace. Said once for each kind of refusal."""
    said = set()

    def tell(error):
        text = str(error)
        kind = "key" if re.search(r"\b40[13]\b|Forbidden|Unauthorized", text) else "full" if "429" in text else "other"
        if kind not in said:
            said.add(kind)
            print("\nLANGSMITH: " + dict(
                key=f"it does not accept your key at {place}. Look at the address of LangSmith in your browser. If it begins with aws., apac., eu. or azure., put that word into this line of .env and start again: "
                    "LANGSMITH_ENDPOINT=https://aws.api.smith.langchain.com   If it is the right one already, make a new key.",
                full="your limit of traces is used up.", other=f"a trace did not arrive ({type(error).__name__}).")[kind] + " The app works as before, and the record on this computer is complete.")
    return tell


def postman(client, project, with_text):
    while True:
        what, x = _post.get()
        try:
            if what == "run":
                send(client, project, with_text, x)
            else:                                    # the trace must be there first. Its free 14 days are not made longer, that would cost
                client.flush()
                client.create_feedback(run_id=x["id"], key="user_thumb", score=float(x["good"]), comment=x["why"] if with_text else None, session_id=client.read_project(project_name=project).id, extend_trace_retention=False)
        except Exception as error:
            LOG.warning("LangSmith did not take a record (%s). The one on this computer is complete.", type(error).__name__)
        finally:
            _post.task_done()


def only_counts(facts):
    """For a trace without text: how many, never what."""
    return {k: v if isinstance(v, (bool, int, float)) else len(v) for k, v in facts.items() if isinstance(v, (bool, int, float, list, tuple))}


def send(client, project, with_text, run):
    """One question as a tree: the question on top, its steps below it, and below a step each AI call with its model, tokens and cost."""
    moment = lambda t: datetime.fromtimestamp(t, timezone.utc)
    hide = lambda text: text if with_text else None

    def put(name, kind, start, seconds, above=None, i=None, error=None, meta=None, **more):
        i = i or str(uuid.uuid4())
        order = (above[1] + "." if above else "") + moment(start).strftime("%Y%m%dT%H%M%S%fZ") + i
        client.create_run(name=name, run_type=kind, id=i, trace_id=run["id"], dotted_order=order, project_name=project, start_time=moment(start), end_time=moment(start + seconds),
                          error=kind_of(error) if error else None, extra=dict(metadata=meta or {}), **(dict(parent_run_id=above[0]) if above else {}), **more)
        return i, order

    def calls(some, above, start):
        for c in some or []:
            into, out = price(c)
            tokens = dict(input_tokens=c.get("input_tokens") or 0, output_tokens=c.get("output_tokens") or 0)
            put(c["model"], "llm" if c["endpoint"] == "llm" else "embedding", c.get("started_at") or start, (c.get("elapsed_ms") or 0) / 1000, above, error=c.get("error_type") or ("failed" if c.get("status") == "failed" else None), inputs={}, outputs={},
                meta=dict(ls_provider="openai", ls_model_name=c["model"], usage_metadata=dict(tokens, total_tokens=sum(tokens.values()), input_cost=into, output_cost=out, total_cost=into + out)))

    top = put("question", "chain", run["at"], run["seconds"], i=run["id"], error=run.get("error"), inputs=dict(question=hide(run["question"]), company=run["company"]),
              outputs=dict(answer=hide("\n".join(run["answer"]) or run["message"]), missing=hide(run["missing"]), outcome=run["outcome"], pages=run["pages"]),
              meta=dict(route=run["route"], outcome=run["outcome"], usd=run["usd"], calls=run["calls"], chat=run["chat"]), tags=sorted({run["route"], run["outcome"], *run["signals"]} - {""}))
    calls(run.get("ai_outside"), top, run["at"])
    for s in run["steps"]:
        facts = {k: v for k, v in s["facts"].items() if k != "found"}
        out = facts if with_text else only_counts(facts)
        if "found" in s["facts"]:
            out["documents"] = [dict(page_content=p["text"] if with_text else "", type="Document", metadata=dict(document=p["document"], page=p["page"])) for p in s["facts"]["found"]]
        at = put(s["name"], "retriever" if s["kind"] == "retriever" else "tool" if s["kind"] == "tool" else "chain", s["start"], s["seconds"], top, error=s.get("error"), inputs=dict(question=hide(run["question"])), outputs=out,
                 meta=dict(calls=s.get("calls"), usd=s.get("usd")))
        calls(s.get("ai"), at, s["start"])


def wait_for_post(seconds=8):
    """Before the app closes: give the last records a moment to leave."""
    if _client:
        end = time.time() + seconds
        while _post.unfinished_tasks and time.time() < end:
            time.sleep(.2)
        quiet(_client.flush)
