"""Makes an unclear question clear, and picks the PDFs that can answer it.

In:  the question and the chat so far
Out: a clear question, search phrases, the right PDFs
"""
import json
import logging
import re
from copy import deepcopy

from figures import number_engine as engine
from figures.number_answers import number_answer
from research import research_graph as rg
from shared import ask_model, live
from shared.chat_pdfs import NAMED

LOG = logging.getLogger(__name__)


def same_source(question, kind=None):
    """"What does the transcript say about X?" The PDF is already chosen, so naming a document type must not send the
    question to a weaker path, or make the search filter out the whole PDF."""
    here = {"earnings_transcript": "call", "investor_presentation": "presentation", "annual_report": "report"}
    for rx, of, other in ((r"\b(?:the |this )?(?:(?:earnings|conference)[- ]call(?: transcript)?|transcript)\b", "earnings_transcript", "the call"),
                          (r"\b(?:the |this )?(?:investor )?presentation\b", "investor_presentation", "the slide deck"), (r"\b(?:the |this )?annual report\b", "annual_report", "the yearly report")):
        question = re.sub(rx, "this " + here[of] if kind in (None, of) else other, question, flags=re.I)
    for rx, word in ((r"\brating update\b", "rating"), (r"\brating withdrawal document\b", "rating withdrawal"), (r"\bfinancial results\b", "results"), (r"\bboard outcome\b", "outcome")):
        question = re.sub(rx, word, question, flags=re.I)
    return question


AS_TABLE = re.compile(r"[\s,]*\b(?:in|as|into|with|using)\s+(?:a\s+)?(?:(?:small|simple|neat|clear|short)\s+)?(?:table|tabular)(?:\s+(?:form|format|view))?\b", re.I)


def planner_globals(*starts):
    """The module that holds the question planner. Later callbacks are wrapped around it, so look inside them too."""
    need, todo, seen = {"plan_q12", "run_candidate", "authorized_company", "normalize"}, list(starts), set()
    while todo:
        f = todo.pop(0)
        if id(f) in seen or not hasattr(f, "__globals__"):
            continue
        seen.add(id(f))
        if need <= set(f.__globals__):
            return f.__globals__
        for cell in f.__closure__ or ():
            try:
                todo.append(cell.cell_contents)
            except ValueError:                           # an empty cell
                pass
    return {}


def forgiving_planner(g):
    """The planner's safety rules stay. What changes: a proposal that breaks a rule is cleaned, or replaced by the
    user's own words, instead of refusing the whole question. The user's own words cannot be an invention."""
    strict = g["plan_q12"]
    idioms = re.compile(r"\b(?:one|two)[- ](?:off|offs|time|times|way|sided)\b", re.I)

    def plan(question, scope, history=None, generate=None):
        asked = g["normalize"](question)

        def tidy(prompt, payload):
            raw = generate(prompt, payload)
            if not isinstance(raw, dict):
                return raw
            raw = deepcopy(raw)
            names = raw.get("subject_companies")
            if isinstance(names, list):              # naming the company of this very PDF is not a new company
                raw["subject_companies"] = [n for n in names if not isinstance(n, str) or n.casefold() in asked.casefold() or not g["authorized_company"](n, scope.company)]
            known = asked + " " + json.dumps(payload.get("recent_verified_questions") or [])

            def clean(text):
                if not isinstance(text, str):
                    return text
                text = text if idioms.search(known) else idioms.sub("unusual", text)
                for word in ("consolidated", "standalone"):
                    if word not in known.casefold():
                        text = re.sub(rf"\b{word}\s*", "", text, flags=re.I)
                return text
            raw["resolved_question"] = clean(raw.get("resolved_question"))
            if isinstance(raw.get("requirements"), list):
                raw["requirements"] = [{k: clean(v) for k, v in r.items()} if isinstance(r, dict) else r for r in raw["requirements"]]
            return raw
        out = strict(question, scope, history, generate=tidy if generate is not None else None)
        if out.get("status") != "planner_failed" or out.get("error_code") in (None, "provider_or_validation_error"):
            return out
        first = out.get("rejected_proposal") or {}
        intent = first.get("intent") if first.get("intent") in ("scope_conflict", "external_unavailable", "out_of_scope", "conversation", "summary") else "research"
        style = "simple" if out["constraints"]["simple"] else "default"
        shape = "table" if out["constraints"]["table"] else "auto"
        count = (out["constraints"]["count"] or {}).get("value")
        LOG.info("Planner proposal set aside (%s); the user's own words are used", out["error_code"])
        text = asked if len(asked) >= 4 else asked + " ?  "
        return dict(out, status="ready", method="user_words_after_" + out["error_code"], semantic=dict(intent=intent, resolved_question=asked,
                    requirements=[dict(goal=text[:600], query=text[:600])] if intent == "research" else [], clarification=None,
                    answer_language="auto", answer_style=style, answer_format=shape, requested_count=count))
    return strict, plan


QUARTER = r"q[1-4](?:\W{0,2}fy\W{0,2}(?:20)?\d\d)?"
SPANS = [re.compile(x, re.I) for x in (
    rf"(?:\b(?:from|between|in|for|of|during|across)\s+)?\b{QUARTER}(?:\s*(?:,|to|and|&|vs\.?|versus|with|-|–)\s*(?:and\s+)?{QUARTER})+(?:\s+(?:calls?|concalls?|quarters?|transcripts?)\b)?",
    r"\b(?:in|over|across|during|through|throughout|from|for|between|of)\s+(?:the |all |all the |these |both |both the )?(?:last |past |previous |recent )?(?:two |three |four |five |2 |3 |4 |5 |few |both )?(?:quarters|calls|concalls|transcripts)\b",
    r"\b(?:since|from|than|versus|vs\.?|against|over|compared (?:to|with)|and) (?:the |their |its )?(?:last|previous|prior|earlier|preceding) (?:quarter|call|concall)\b")]


def per_call_question(question):
    """The same question for one call: "How did curtailment change from Q1 to Q2?" -> "What did management say about curtailment in this call?" """
    span = next((m for rx in SPANS for m in [rx.search(question)] if m), None)
    if not span:
        return None, question
    q = " ".join((question[:span.start()] + " in this call " + question[span.end():]).split())
    q = re.sub(r"\s+([?.!,])", r"\1", q)
    for rx in (r"^\W*how (?:has|have|did|does|do|is|are|was|were)\s+(.+?)\s+(?:chang\w*|evolv\w*|mov\w*|develop\w*|progress\w*|trend\w*)\b\s*(.*)$", r"^\W*what (?:has |have )?chang\w* (?:in|on|about|with|for)\s+(.+?)(\s+in this call.*)$", r"^\W*compare\s+(.+?)(\s+in this call.*)$"):
        m = re.match(rx, q, re.I)
        if m:
            return span[0], f"What did management say about {m[1]} {m[2].strip()}".rstrip(" ?.!") + "?"
    return span[0], q


ENGINES = """
Add two more fields to the JSON object.
"engine": which tool of the app answers this best.
  numbers   only company-wide reported figures (revenue, EBITDA, profit, margin, EPS, debt), for a period or compared
  new       what is new, or what was announced
  promises  whether management did what it had said before
  summary   an overview of a whole document or quarter
  search    everything else: reasons, projects, one business, risks, guidance, people
"whole": true if a good answer needs the complete document (risks, drivers, plans, main points, tone), false for one topic.
If engine is numbers, resolved_question is in English, names the metric in plain words and keeps the user's words for the time, for example
"What was the profit after tax last quarter?"."""
PAGES = re.compile(r"\b(?:pdf\s+)?(?:pages?|p\.)\s*(\d+)(?:\s*(?:-|–|to|and|through)\s*(\d+))?", re.I)
THIS_ONE = re.compile(r"\b(?:this|the)\s+(?:company|call|concall|transcript|pdf|document|year|quarter|presentation|report|file)\b", re.I)
MOVES = re.compile(r"(?:f[ae]ll|declin|drop|r[io]se|rising|increas|decreas|gr[eo]w|improv|reduc|shr[iau]nk|weak|slip|jump|slow|take|took|happen)")      # plain words: no rewrite needed only because the PDF says "dip"


COMMAND = re.compile(r"^\W*(?:\S*[\\/])?[\w.-]+\.(?:py|exe|bat|ps1|sh)\b|^\W*(?:\S*[\\/])(?:python|pip|git)\d?\b|^\s*(?:python3?|pip|git|npm|conda)\s+[-.\w\\/]+(?:\s+[-.\w\\/]+)*\s*$", re.I)
HOBBY = re.compile(r"\b(cricket|football|ipl|olympics?|movies?|bollywood|hollywood|recipes?|horoscopes?|astrology|lyrics|jokes?|poems?)\b", re.I)
NOT_HERE = "I answer from your PDFs. Live prices and web news are not connected yet."


def off_topic(question, known):
    """A command typed into the wrong window, or a hobby word that no PDF of this chat contains. Free: no model has to read it.
    Anything less certain goes on to the planner, so a real question about a cricket sponsorship is still answered."""
    hobby = HOBBY.findall(question)
    return bool(COMMAND.search(question)) or bool(hobby) and not any(w.startswith(h.casefold().rstrip("s")) for h in hobby for w in known)


def is_clear(question, company, known, history):
    """Can this question be searched as it is? Then no planner call is needed: 4 seconds and a third of a cent saved.
    Not clear: it leans on an earlier answer, or it has a word that no PDF in this chat contains (a typo, another company)."""
    q = engine.without_company(THIS_ONE.sub(" ", engine.take_periods(engine.tidy(question))[0]), company)
    if not question.isascii() and re.search(r"[^\x00-\x7f₹’‘“”–—]", question) or len(q.split()) > 45 or rg.OUTSIDE.search(q) or history and rg.REFERS.search(q):
        return False
    words = rg.topic(q)
    return (bool(words) or bool(rg.BROAD.search(q))) and all(any(w.startswith(x) for w in known) for x in words if not MOVES.match(x))


def choose(question, books, pkg):
    """Which PDFs answer this? Decided by code: the quarters or the document that the question names, else the open PDF."""
    active = next(x for x in books if x.package == pkg)
    calls = {x.quarter: x for x in books if x.quarter}
    how = dict(count=(live.planner_home.get("count_constraint") or (lambda q: None))(question), pages=[(int(a), int(b or a)) for a, b in PAGES.findall(question)], basis=next((b for b in ("consolidated", "standalone") if b in question.casefold()), None))
    how["count"] = (how["count"] or {}).get("value")
    how["here"] = bool(re.search(r"\b(?:this|that) (?:\w+ )?(?:call|concall|transcript|pdf|document|report|presentation|file|quarter|year)\b", question, re.I))
    span, _ = per_call_question(question)
    when = engine.take_periods(engine.tidy(question))[1]
    last_call = {"H1": "Q2", "H2": "Q4", "9M": "Q3", "FY": "Q4"}      # the half year is reported in the Q2 call, the year in the Q4 call
    named = [(last_call.get(p[0], p[0]), p[1]) for p in engine.resolve(dict(when, growth=True, each=None, prev=False, last_year=False), active.quarter, list(calls))] if when["periods"] else []
    named = [calls[p] for p in dict.fromkeys(named) if p in calls]
    kind = next((k for k, rx in NAMED.items() if re.search(rf"\b(?:in|from|per|to|does|did|of) (?:the |this |that |its |their )?(?:{rx})\b", question, re.I)), None)
    same = [active] if named and active.quarter is None and engine.period(active.label) in {x.quarter for x in named} else []      # the open results or presentation of that same quarter
    picked = [active]
    if how["pages"]:
        pass
    elif span and len(calls) > 1:
        wanted = engine.resolve(dict(engine.take_periods(engine.tidy(span))[1], growth=True), active.quarter, list(calls))
        picked = [calls[p] for p in wanted if p in calls] or picked
    elif named:
        picked = named + same
    elif re.search(r"\b(?:all|every|both|these) (?:the |my |these |uploaded )*(?:documents?|docs|pdfs?|files)\b", question, re.I):
        picked = list(books)
    elif kind and kind != active.kind:
        picked = [x for x in books if x.kind == kind][-1:] or picked
    how["named"] = bool(how["pages"] or how["here"] or when["periods"] or span or kind)      # the reader chose the document or the time
    words = rg.topic(engine.take_periods(engine.tidy(question))[0])
    how["broad"] = bool(how["count"]) or bool(rg.BROAD.search(question)) and not any(x.rare([w for w in words if not rg.BROAD.fullmatch(w) and not rg.BROAD.fullmatch(w + "s")]) for x in picked)
    picked = sorted(picked, key=lambda x: engine.order(x.quarter) if x.quarter else (0, False))
    return picked, [x for x in reversed(books) if x not in picked], how


# everyday words, and the words that Indian filings use for the same thing. General words only, never a name or a project
FILING_WORDS = [(r"pay|salary|salaries|wages", "remuneration"), (r"rise|rose|raise|hike|go up|went up", "increase"), (r"staff|headcount", "employees"), (r"bad loans?", "NPA"), (r"gross NPAs?", "GNPA"),
                (r"farm(?:ing)? loans?", "agri"), (r"farm(?:ing)?", "agriculture"), (r"(?:poor |weak |low )?rains?", "monsoon"), (r"capital spending", "capital expenditure"), (r"loan book", "advances"), (r"court (?:case|fight|battle)s?", "litigation")]


def filing_words(question):
    """The question once more in the words of a filing, as a second search phrase. [] if nothing changes. Free."""
    other = question
    for rx, word in FILING_WORDS:
        other = re.sub(rf"\b(?:{rx})\b", word, other, flags=re.I)
    return [other] if other != question else []


POSTS = {"managing director": r"managing director|\bMD\b", "chief executive officer": r"chief executive(?: officer)?|\bCEO\b", "chief financial officer": r"chief financial officer|\bCFO\b", "company secretary": r"company secretary", "chairman": r"chair(?:man|person)"}


def holder(question, source):
    """"The pay of the managing director": a table often gives only the name. Code looks up who holds the post in this PDF. -> (name, piece) or None"""
    post = next(((k, rx) for k, rx in POSTS.items() if re.search(rx, question, re.I)), None)
    if not post or re.match(r"\W*(?:who|when)\b", question, re.I):      # "who is the CEO?" is a question about the post itself
        return None
    seen = {}
    for i, p in enumerate(source.pieces):
        for m in re.finditer(rf"\b(?:Mr|Mrs|Ms|Dr|Shri|Smt)\.?\s+([A-Z][a-z]+(?:\s[A-Z][a-z.]*){{1,3}})\s*(?:[,(\u2013-]\s*)?(?i:(?:the )?{post[0]})\b", " ".join(p["text"].split())):
            seen.setdefault(m[1], []).append(i)
    ranked = sorted(seen.items(), key=lambda x: -len(x[1]))
    return (ranked[0][0], ranked[0][1][0]) if ranked and (len(ranked) == 1 or len(ranked[0][1]) > len(ranked[1][1])) else None      # two names equally often: do not guess


def why_it(question, frame):
    """"Why did it go up?" right after a figure: "it" is that figure. Code fills in its name and quarter, so no planner call and no guess is needed."""
    m = re.fullmatch(r"\W*(?:and |but |so )?why (did|has|have|is|was) (?:it|that|this) (.{2,40}?)\W*", question, re.I)
    if not m or not frame or len(frame.get("metrics") or []) != 1 or not frame.get("periods") or len({p[0] for p in frame["periods"]}) != 1 or not re.search(engine.GROWTH + r"|\bgo\b|\bgone\b|\bimprove", m[2], re.I):
        return ""
    if not all(p[1] for p in frame["periods"]):
        return ""
    kind, year = max(frame["periods"], key=lambda p: p[1])          # "Q2 FY27 against Q2 FY26": the newer one went up
    return f"Why {m[1].lower()} {frame.get('basis') + ' ' if frame.get('basis') else ''}{engine.small(frame['metrics'][0])} {m[2]} in {engine.label((kind, year))}?"


def interpret(question, history, chat, books, company, pkg, snapshot, desk, frame, found):
    """A clear question costs nothing here. An unclear one goes to the app's planner, which may also name another engine."""
    bare = lambda x: " ".join(engine.tidy(THIS_ONE.sub(" ", per_call_question(x)[1].replace("in this call", " "))).split()) or x
    known = set().union(*(w for x in books for w in x.words))
    if off_topic(question, known):
        found["outside"] = True
        return dict(question=question, phrases=[], message=NOT_HERE)
    question = why_it(question, frame) or question
    if "plan_q12" not in live.planner_home or is_clear(question, company, known, history):
        source = next(x for x in books if x.package == pkg)
        who = holder(question, source)
        if who:
            post = next(rx for rx in POSTS.values() if re.search(rx, question, re.I))
            about = rg.topic(re.sub(post, " ", " ".join(filing_words(question) or [question]), flags=re.I))      # "remuneration", "increase"
            both = [i for i, p in enumerate(source.pieces) if who[0] in " ".join(p["text"].split()) and about and all(source.has(i, w) for w in about)]
            found["also"] = [(source, who[1])] + [(source, i) for i in both[:3] if i != who[1]]
        named = re.sub(rf"(?:the )?(?:{post})", who[0], question, flags=re.I) if who else question
        return dict(question=question, phrases=[bare(question)] + (filing_words(named) or ([named] if who else [])))
    extra = {}

    def generate(prompt, payload):
        raw = desk.ask(prompt + ENGINES, payload, "conversation_semantic", effort=ask_model.EFFORT)
        extra.update(engine=raw.pop("engine", None), whole=raw.pop("whole", None) is True, said=raw.get("resolved_question"))
        return raw
    trusted = live.planner_home["Scope"](chat, pkg, company, snapshot["document"].get("document_type") or "unknown", snapshot["document"]["source"])
    plan = live.planner_home["plan_q12"](same_source(question, snapshot["document"].get("document_type") or "unknown"), trusted, live.planner_home["ScopedHistory"](chat, tuple(history)), generate=generate)
    found["planner_error"], p = plan.get("error_code"), plan.get("semantic") or {}
    intent, meant = p.get("intent"), p.get("resolved_question") or question
    say = dict(question=question, phrases=[], planned=True)
    if intent == "scope_conflict":
        return dict(say, message=f"This chat is about {company}. For another company, open a new chat and add its PDF.")
    if intent in ("external_unavailable", "out_of_scope"):
        found["outside"] = True
        return dict(say, message=NOT_HERE)
    if intent == "clarify":
        return dict(say, message=p.get("clarification") or "Which part do you mean?")
    if extra.get("engine") == "numbers":         # "how much did they earn?" is a number question in other words
        words = next((x for x in (extra.get("said"), meant) if x and engine.understand(x, company, frame)), None)
        out, usage = number_answer(live.q.research, live.q.store, chat, pkg, words, snapshot, engine.understand(words, company, frame)) if words else (None, None)
        if out and out.get("number_table"):
            out.setdefault("number_notes", []).insert(0, f"I read your question as: {words}")
            found["ready"] = out
            return dict(say, handoff="numbers", question=words)
        if usage:
            found["spent"] = usage
    if extra.get("engine") in ("new", "promises", "summary") or intent == "summary":
        return dict(say, handoff=extra["engine"] if extra.get("engine") in ("new", "promises", "summary") else "summary")
    if intent != "research":
        return dict(say, message="Ask me anything about the PDFs in this chat, for example why profit changed or what is new.")
    leans = bool(plan.get("context")) and bool(rg.REFERS.search(question)) or not is_clear(question, company, known, ())
    found["broad"] = extra.get("whole")
    return dict(question=meant if leans else question, phrases=list(dict.fromkeys([bare(meant if leans else question)] + [r["query"] for r in p.get("requirements") or []]))[:4] + filing_words(meant), planned=True)
