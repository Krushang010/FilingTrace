"""Decides which engine answers a question. Plain code, no model, no cost.

In:  a question and the chat
Out: the answer of the right engine
"""
import re

from app import research_quality_v1 as core
from app.observability_v2 import timed_call

from figures import number_engine as engine
from figures.number_answers import exact_rows, number_answer
from research.planner import same_source
from research.research_answers import ask_research
from shared import live, watch
from shared.budget import NeedCalls
from shared.chat_pdfs import KINDS, NAMED, named_pdf, new_ones, not_used
from summaries.company_report import company_view, whats_new
from summaries.summary_answers import AGAIN, answer

WORDS = r"(?:promis\w*|commitments?|guidance|word)"
KEPT = r"(?:kept|keep|keeps|keeping|met|meet|fulfil\w*|deliver\w*|broke\w*|fail\w*|honou?r\w*|achiev\w*|track\w*)"
PROMISE = re.compile(rf"\b{KEPT}\b.{{0,60}}\b{WORDS}\b|\b{WORDS}\b.{{0,60}}\b{KEPT}\b|"
                     r"\brate\b.{0,20}\bmanagement\b|\bwalk(?:ing|ed)? the talk\b", re.I)
SEVERAL = re.compile(r"^\W*(?:please )?summari[sz]e (?:all|both|every|each)\b", re.I)
WHATS_NEW = re.compile(r"\bwhat(?:'s|’s|s| is| are)?\s+(?:the\s+)?new(?:\s+(?:things?|announcements?|developments?|updates?))?\W*(?:$|\b(?:in|for|this|with|about|at|from|here|today|now)\b)|\b(?:any ?thing|something|kuch) (?:new|naya)\b|"
                       r"\b(?:any|the|latest|recent|new|all) (?:latest |recent |new )?(?:developments?|announcements?|updates?|news)\b(?! (?:on|about|regarding) (?!the company|this company))", re.I)
WHOLE_COMPANY = re.compile(r"\b(?:whole|entire|full|complete|overall|all)\s+(?:of\s+)?(?:the\s+|this\s+)?(?:chat|thread|conversation)\b|\bgive me the (?:full|whole|complete|big) (?:picture)\b|\bchat thread\b|\beverything (?:in|from|about|you)\b|"
                           r"\b(?:prepare|make|create|write|give|generate|build|draft|need|want)\b[^.?!]{0,40}\b(?:report|brief|research note|overview|write-?up)\b|\b(?:company|research|investment) (?:report|brief|overview|note)\b(?! (?:any|a|an|the|its|no|higher|lower|profits?|loss(?:es)?|growth)\b)|"
                           r"\b(?:summar\w+|report|overview|combine|brief)\b[^.?!]{0,60}\b(?:from|across|using|of|combine|combining) (?:all |the |these |both )*(?:lates?t? |uploaded |attached )?(?:documents?|docs|pdfs|files)\b|\bsummar\w+ (?:the |this |whole |entire )*company\b", re.I)
ONE_REPORT = re.compile(r"\b(?:annual|quarterly|rating|credit) report\b|\b(?:this|that) (?:report|pdf|document|file|call|presentation)\b", re.I)
SUMMARY_WORD = re.compile(r"\b(?:summar(?:y|ies|i[sz]e[ds]?|i[sz]ing)|regenerate|refresh|rebuild)\b", re.I)
DOCUMENT_WORDS = set("""summarise summarize summarised summarized summary summaries summarising summarizing regenerate refresh rebuild order notice announcement filing transcript transcripts presentation ppt deck slides slide credit rating ratings
icra crisil care india fitch update updates result results earnings conference file files detail detailed briefly brief short quick quickly full complete whole one ones new newest other three two four again please attached uploaded
its key main points point important performance numbers""".split())


def only_words(question, company, more=()):
    """True when nothing specific is left in the question: "summarise this credit rating", "compare Q1 and Q2"."""
    q, _ = engine.take_periods(engine.without_company(engine.tidy(re.sub(r"\S+\.pdf\b", " ", question, flags=re.I)), company))
    return not engine.leftover(q, more)


def whole_document(question, company):
    """"Summarise the call" is a summary. "Summarise what they said about Mundra" is a question for LangGraph."""
    return bool(SUMMARY_WORD.search(question)) and only_words(question, company, DOCUMENT_WORDS)


def ending(r, where):
    """Honest endings, so "not in this PDF" is never mixed up with "something broke"."""
    a, d = r.get("final_action"), r.get("integration_diagnostics") or {}
    if r.get("outcome"):                             # the research agent already knows
        return r
    if a in ("return_answer", "return_partial_answer"):
        r["outcome"] = "answered" if a == "return_answer" else "partial"
    elif a == "clarification_response":
        r["outcome"] = "question"
    elif a == "execution_failed":
        r["outcome"] = "needs_approval" if r.get("failure_code") == "NeedApprovedCalls" or "approved" in (r.get("message") or "") else "technical"
        if (r.get("message") or "").startswith("Document research could not complete safely"):
            r["message"] = "Something went wrong on my side, such as a dropped connection. It was not your question. Nothing is lost, please ask again."
    else:
        coverage = d.get("coverage")
        r["outcome"] = "not_found" if not coverage or all(x == "missing" for x in coverage) else "not_proven"
        if coverage or not r.get("message"):
            r["message"] = (f"I searched {where} and did not find this. It may be in another document, such as the results or the investor presentation." if r["outcome"] == "not_found" else
                            f"I found passages about this in {where}, but could not prove a complete answer from them, so I am not guessing. Try asking for one part of it.")
    return r


def number_frame(history, company):
    """What was the last question about, if it was about a company figure? It counts also when no answer was found:
    "And last year?" after an unanswered "What was the profit in Q2?" still means the profit in Q2."""
    frame = None
    for question, turn in history[-4:]:
        saved = ((turn or {}).get("response") or {}).get("number_frame")
        asked = None if saved or SUMMARY_WORD.search(question) else engine.understand(question, company, frame)
        frame = saved or (dict(metrics=asked["metrics"], periods=[list(p) for p in asked["periods"]], basis=asked["basis"], headline=asked["headline"]) if asked else None)
    return frame


def route(question, history, package, company, summarize=False):
    """Which engine? A fault or a fixed message ends the question here, so it is written down here."""
    return watch.routing(lambda: choose(question, history, package, company, summarize), company, question)


def choose(question, history, package, company, summarize):
    """Which engine? Decided by code, for free. No word of the question is ever dropped."""
    if about_company(question):
        return dict(action="retrieve", question=question, whole_company=True, history=tuple(history[-4:]), _legacy=dict(action="retrieve", question=question))
    whole = whole_document(question, company)
    old = live.prior_route(same_source(question), history, package, company, whole and not SEVERAL.search(question))
    asked = None if SUMMARY_WORD.search(question) else engine.understand(question, company, number_frame(history, company))
    if asked:
        return dict(action="retrieve", question=question, asked=asked, legacy=old, history=tuple(history[-4:]))
    # Every other question about the PDFs goes to the research agent, in the user's own words. The older routes are only
    # asked for exact printed rows, and for fixed messages such as a greeting or a live share price.
    if old.get("action") == "message" and (old.get("status") != "clarification" or old["message"].startswith("Select the relevant company document")):
        return old
    if old.get("action") == "summary":
        return old
    return dict(action="retrieve", question=question, validated_q1_v2=True, exact=old, history=tuple(history[-4:]), _legacy=dict(action="retrieve", question=question))


def execute(research, store, chat, pkg, question, plan, view, snapshot, allow_provider=True):
    if not allow_provider or research is not live.q.research or store is not live.q.store:
        old = plan.get("legacy") or plan
        if view is None and old.get("action") != "retrieve":
            view = core.assemble_view(research, snapshot, store.load(chat)["history"], chat)
        return live.prior(research, store, chat, pkg, question, old, view, snapshot, allow_provider=allow_provider)
    kind = KINDS.get(snapshot["document"].get("document_type"), "PDF")
    return watch.question(lambda: answered(research, store, chat, pkg, question, plan, view, snapshot, kind), chat, snapshot["document"].get("company"), question)


def answered(research, store, chat, pkg, question, plan, view, snapshot, kind):
    try:
        r = decide(research, store, chat, pkg, question, plan, view, snapshot)
    except NeedCalls as error:
        r = core.cited_response(snapshot, question, [], [])
        r.update(final_action="execution_failed", verification_status="not_completed", failure_code="NeedApprovedCalls", message=f"{error} Type 60 in the black window of the app and press Enter, then ask again.")
    if r.get("final_action") != "execution_failed":
        left = not_used(research, chat, store.load(chat)["documents"], pkg, snapshot["document"].get("company"))
        if left:                                     # never leave a PDF out silently
            r["number_notes"] = [*(r.get("number_notes") or []), *left]
    return ending(r, f"this {kind}")


def decide(research, store, chat, pkg, question, plan, view, snapshot):
    company = snapshot["document"].get("company")
    # 0. The whole company: a report from everything in this chat
    if plan.get("whole_company"):
        r = timed_call("document_research_total", company_view, research, store, chat, pkg, question, snapshot, "report")
        if r is not None:
            return r
        plan = dict(plan, action="summary")          # one PDF only: its own summary is the report
    # 1. Exact figures
    if plan.get("asked"):
        asked, old = plan["asked"], plan["legacy"]
        exact = exact_rows(research, store, chat, pkg, question, snapshot, old) if engine.OWN_LABEL.search(question) else None
        if exact and exact["final_action"] == "return_answer":      # "sales" is a row of its own in this PDF
            return exact
        with watch.step("numbers", "tool"):
            r, usage = timed_call("document_research_total", number_answer, research, store, chat, pkg, question, snapshot, asked)
        if r and (r["final_action"] == "return_answer" or not r.get("number_table")):
            return r
        exact = exact or exact_rows(research, store, chat, pkg, question, snapshot, old)
        if exact and (exact["final_action"] == "return_answer" or not r):
            return live.q.dialogue.add_usage(exact, usage) if usage else exact
        if r and not r["number_table"]["one"]:
            return r
        if not r and old.get("action") == "financial" and len(asked["metrics"]) == 1 and asked["growth"] == (old["frame"]["operation"] == "growth"):
            view = core.assemble_view(research, snapshot, store.load(chat)["history"], chat)      # the existing exact resolver, for printed tables
            printed = core.financial_answer(snapshot, question, view, old["frame"])
            if printed:
                return printed
        found = researched(research, store, chat, pkg, question, plan, snapshot)
        if usage:
            live.q.dialogue.add_usage(found, usage)
        if r and found.get("final_action") != "return_answer":
            r.update({k: found.get(k) for k in ("llm_tokens", "embedding_tokens", "provider_attempts", "unknown_usage_attempts")})
            return r
        return found
    exact = exact_rows(research, store, chat, pkg, question, snapshot, plan.get("exact"))
    if exact and exact["final_action"] == "return_answer":      # "adjusted EBITDA", "operational EBITDA and its margin"
        return exact
    # 2. What is new: the summary agent has read the whole PDF, a search only sees five parts of it
    if WHATS_NEW.search(question) and not SUMMARY_WORD.search(question):
        here = re.search(r"\b(?:this|the) (?:\w+ )?(?:call|concall|transcript|pdf|document|report|presentation|file|rating)\b", question, re.I) or engine.take_periods(engine.tidy(question))[1]["periods"]
        return news(research, store, chat, pkg, question, snapshot, bool(here))
    # 3. Whole documents
    compare = re.search(r"\bcompar(?:e|ison)\b", question, re.I)
    mode = ("several" if SEVERAL.search(question) else
            "compare" if compare and only_words(question, company, DOCUMENT_WORDS) or PROMISE.search(question) and not re.match(r"\W*(?:why|how much|what|when|which|who|where)\b", question, re.I) else
            "one" if plan["action"] == "summary" else None)
    if mode:
        only = None
        if mode == "one" and not AGAIN.search(question):
            added = new_ones(store, chat)
            if len(added) > 1 and not re.search(r"\b(?:q[1-4]|call|transcript|presentation|ppt|deck|annual|rating|results?|this (?:one|document|pdf|file|report))\b|\.pdf", question, re.I):
                mode, only = "several", added
            elif len(added) < 2 or re.search(r"\b(?:result|call|concall|transcript|presentation|ppt|deck|annual report|rating|order)s?\b", question, re.I):
                meant = named_pdf(research, store, chat, pkg, question, snapshot)
                if meant != pkg:                     # "summarise the results" means the results PDF, also when the call is open
                    mode, only = "several", [meant]
        with watch.step("summary", "llm"):
            r = timed_call("document_research_total", answer, research, store, chat, pkg, question, snapshot, mode, only)
        if r is not None:
            r["answered_by"] = "summary"
            return r
        r = core.cited_response(snapshot, question, [], [])      # "did they keep their promises?" with one call
        r.update(final_action="clarification_response", message="To check whether management kept its word I need earnings calls from at least two quarters. Add another quarter's call, then ask again.")
        return r
    if exact:                                        # some of the asked rows are proven: better than a guess for the rest
        return exact
    # 4. A document that is not here: say so, do not answer from another one
    types = {(d.get("identified_metadata") or {}).get("document_type") or d.get("document_type") for d in store.load(chat)["documents"]} | {snapshot["document"].get("document_type")}
    absent = next((k for k, rx in NAMED.items() if k not in types and None not in types and re.search(rf"\b(?:in|from|per|to|does|did) (?:the |this |that |its |their )?(?:{rx})\b", question, re.I)), None)
    if absent:
        r = core.cited_response(snapshot, question, [], [])
        r.update(final_action="clarification_response", message=f"There is no {KINDS[absent]} in this chat yet. Add it with the + below, or ask about the {KINDS.get(snapshot['document'].get('document_type'), 'PDF')}.")
        return r
    # 5. Everything else: the research agent
    return researched(research, store, chat, pkg, question, plan, snapshot)


def researched(research, store, chat, pkg, question, plan, snapshot):
    history = plan.get("history") or ()              # what was said just before
    last = ((history[-1][1] or {}).get("response") or {}) if history else {}
    found = {}                                       # what the planner decided on the way
    r = timed_call("document_research_total", ask_research, research, chat, pkg, question, plan, snapshot, last.get("number_frame"), found)
    to = found.get("handoff")
    if not to:
        return r
    spent = {k: r[k] for k in ("llm_tokens", "embedding_tokens", "provider_attempts", "unknown_usage_attempts")}
    if to == "numbers":
        out = found["ready"]
    elif to == "new":
        out = news(research, store, chat, pkg, question, snapshot, False)
    else:
        out = answer(research, store, chat, pkg, question, snapshot, "compare" if to == "promises" else "one")
        if out is None:
            out = core.cited_response(snapshot, question, [], [])
            out.update(final_action="clarification_response", message="To check whether management kept its word I need earnings calls from at least two quarters. Add another quarter's call, then ask again.")
        out["answered_by"] = "summary"
    live.q.dialogue.add_usage(out, spent)
    return out


def news(research, store, chat, pkg, question, snapshot, here):
    """What is new: from all PDFs of the company, unless the reader named one."""
    r = None if here else timed_call("document_research_total", company_view, research, store, chat, pkg, question, snapshot, "new")
    return r if r is not None else whats_new(research, store, chat, pkg, question, snapshot)


def about_company(question):
    """A report on the company, or "the whole chat": one answer from every PDF, not the summary of one."""
    return bool(WHOLE_COMPANY.search(question)) and not ONE_REPORT.search(question)
