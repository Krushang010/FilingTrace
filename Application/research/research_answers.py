"""Answers why, how and what questions: prepares the PDFs, runs the LangGraph agent, adds notes.

In:  a question and the PDFs of a company
Out: a checked answer with page links
"""
import logging
import re
import threading
import traceback
from pathlib import Path
from types import SimpleNamespace

from app import research_quality_v1 as core
from app.research_report_backend_v2 import authorized_pdf

from figures import number_engine as engine
from figures.number_answers import Cites
from reading import pdf_reader
from research import research_graph as rg
from research import vector_search
from research.planner import AS_TABLE, choose, interpret, same_source
from shared import checks, live, text_tools, watch
from shared.budget import NeedCalls, PER_QUESTION, calls_left, patient
from shared.chat_pdfs import KINDS, same_company, saved_summaries
from summaries import company_brief

LOG = logging.getLogger(__name__)
OUR_FILES = {p.name for p in Path(__file__).resolve().parent.parent.rglob("*.py")}
QUARTER_END = {"Q1": "{y0}-06-30", "Q2": "{y0}-09-30", "Q3": "{y0}-12-31", "Q4": "{y1}-03-31"}
EMBED = 256                                          # pieces of about 500 tokens. One request may hold 300,000 tokens


class Desk:
    """The model calls of one question. All go through the app's own spending gate, its one retry, and its usage records."""

    def __init__(self, research, chat):
        from app.generation.cached_embeddings import CachedEmbeddingService
        from app.resilience import RequestRetryProvider
        self.app, self.lines, self.stages, self.lock = research.app, [], [], threading.Lock()
        self.provider, self.settings = self.app._provider_factory(), self.app.resources.settings
        self.transport = RequestRetryProvider(self.provider, wait=self.app._retry_wait)
        self.cached = CachedEmbeddingService(self.transport, self.settings, research._cache(chat))
        self.root, self.chat = research.root, chat
        self.cached.batch_size = EMBED                # the API takes far more than 64 pieces at once: 10 calls become 3

    def embed(self, texts, stage):
        texts = list(texts)
        new = sum(self.cached.cache.get(t) is None for t in texts) if len(texts) > 64 else 0
        batches, left = -(-new // EMBED), calls_left(self.app)
        if new > EMBED and left < batches + 6:          # a long PDF is prepared for search once. Say so before anything is spent
            raise NeedCalls(f"This PDF is long. Preparing it for search takes {batches} small calls once (about 1 cent), and {left} calls are approved.")
        return self.cached.embed(texts, stage=stage)

    def index(self, package, pieces, embed):
        """The Qdrant index of one PDF of this chat."""
        return vector_search.QdrantIndex(self.root, self.chat, package, self.cached.cache.configuration(), pieces, embed)

    def embedded(self, pieces):
        """Is this PDF ready to be searched, or small enough to be prepared with one cheap call?"""
        return sum(self.cached.cache.get(p["text"]) is None for p in pieces) <= 64

    def ask(self, prompt, payload, stage, valid=None, effort=None):
        """One JSON answer. A reply in the wrong shape is asked for once more."""
        from app.generation.gateway import ModelGateway
        from app.resilience import RequestRetryProvider
        for last in (False, True):
            transport = RequestRetryProvider(self.provider, wait=self.app._retry_wait)      # one line per call, so two checks can run side by side
            create = patient(transport.responses.create)
            gateway = ModelGateway(SimpleNamespace(responses=SimpleNamespace(create=(lambda **kw: create(**kw, reasoning={"effort": effort})) if effort else create)), self.settings)
            with self.lock:
                self.lines.append((gateway, transport))
                self.stages.append(stage)
            try:
                answer = gateway.call_json(prompt, payload, stage=stage)[0]
                if valid and not valid(answer):
                    raise ValueError("The model's reply had the wrong shape.")
                return answer
            except ValueError:
                if last:
                    raise

    def steps(self):
        """What the calls were for, in plain words. Shown under the answer."""
        names, out = dict(conversation_semantic="rewrite", answer_generation="write", claim_verification="check", claim_correction="repair"), {}
        n = self.app._execution_telemetry(SimpleNamespace(gateway=self.cached.gateway), self.transport)["total_attempts"] if self.cached.gateway.telemetry() else 0
        if n:
            out["search"] = n
        for stage in self.stages:
            out[names.get(stage, stage)] = out.get(names.get(stage, stage), 0) + 1
        return out

    def account(self):
        out = dict(llm_tokens=0, embedding_tokens=0, provider_attempts=0, unknown_usage_attempts=0)
        for gateway, transport in [(self.cached.gateway, self.transport)] + self.lines:
            if not gateway.telemetry():
                continue
            t = self.app._execution_telemetry(SimpleNamespace(gateway=gateway), transport)
            out["provider_attempts"] += t["total_attempts"]
            out["unknown_usage_attempts"] += t["unknown_usage_attempts"]
            out["llm_tokens"] += t["known_llm_tokens"]
            out["embedding_tokens"] += t["known_embedding_tokens"]
            if not t["unknown_usage_attempts"]:
                self.app._validate_accounting(dict(llm_tokens=t["known_llm_tokens"], embedding_tokens=t["known_embedding_tokens"]), t)
        if out["unknown_usage_attempts"]:
            out.update(llm_tokens=None, embedding_tokens=None)
        return out


class NeedSummary(Exception):
    """A scanned results PDF must be read from its pictures once, before questions about it can be trusted."""


def langgraph(research, store, chat, pkg, question, snapshot, plan=None, view=None):
    """One question, one PDF, in the user's own words, through the verified LangGraph path."""
    left = calls_left(research.app)
    if left < PER_QUESTION:
        r = core.cited_response(snapshot, question, [], [])
        r.update(final_action="execution_failed", verification_status="not_completed", failure_code="NeedApprovedCalls",
                 message=f"This question can use up to {PER_QUESTION} model calls and {left} are approved. Nothing was spent. Type 60 in the black window of the app and press Enter, then ask again.")
        return r
    asked, question = question, AS_TABLE.sub("", question)      # its planner refuses "in a table", so ask for the content
    if asked != question or not (plan or {}).get("validated_q1_v2"):
        plan = dict(action="retrieve", question=question, validated_q1_v2=True, _legacy=dict(action="retrieve", question=question))
    r = live.prior(research, store, chat, pkg, same_source(question, snapshot["document"].get("document_type") or "unknown"), plan, view, snapshot)
    r.update(answered_by="langgraph", question=asked) if "question" in r else r.update(answered_by="langgraph")
    if r.get("final_action") == "execution_failed" and calls_left(research.app) < 1:
        r.update(failure_code="NeedApprovedCalls", message="The approved model calls ran out before this answer was finished. Type 60 in the black window of the app and press Enter, then ask again.")
    return r


def shelf(research, chat, company, pkg, snapshot):
    """Every readable PDF of this company in the chat, as the research agent sees it."""
    from app.report_dialogue_final import company_key
    saved, mine, out = store_of(chat), company_key(company), []
    read = {p: b["period"] if re.fullmatch(r"(?:(?:Q[1-4]|H[12]|9M) ?)?FY ?\d\d", str(b.get("period") or "")) else "" for p, b in saved_summaries(saved["history"]).items()}
    for d in saved["documents"]:
        p = d.get("package_sha256")
        if d.get("research_ready") is not True or not p:
            continue
        try:
            snap = snapshot if p == pkg else research.evidence.load(chat, p)
            other, kind = company_key(snap["document"].get("company")), snap["document"].get("document_type")
            if p != pkg and not same_company(other, mine) or not snap["chunks"]:
                continue
            call, b = None, saved_summaries(saved["history"]).get(p) or {}
            if b.get("read_texts"):              # a scan that was read from its pictures: search that, never the machine text
                kind, snap = "quarterly_results", from_pictures(snap, b["read_texts"])
            elif kind not in ("earnings_transcript", "annual_report", "investor_presentation", "rating_update") and scanned_results(research, chat, snap):
                if p == pkg:
                    turns = [(t or {}).get("response") or {} for _, t in saved["history"]]
                    raise NeedSummary("failed" if any(p in (r.get("unreadable_packages") or []) for r in turns) else "old" if any(p in (r.get("summary_packages") or []) for r in turns) else "")
                continue
            if kind in (None, "earnings_transcript"):
                try:
                    call = pdf_reader.read_call(authorized_pdf(research, chat, snap))
                except Exception:                # not a call after all, or a layout nobody knows
                    LOG.info("A PDF in this chat could not be read as a call")
            if call:
                n, y = engine.period(call["quarter"])
                out.append(rg.Source(p, f"{call['quarter']} earnings call", snap, call["passages"].values(), (n, y), QUARTER_END[n].format(y0=1999 + y, y1=2000 + y), "earnings_transcript", pdf_reader.call_day(call["passages"], call["quarter"], call.get("front") or "") or company_brief.doc_day("call", dict(quarter=call["quarter"]))[0]))
            else:
                out.append(rg.Source(p, f"{read.get(p, '')} {KINDS.get(kind, 'company notice')}".strip(), snap, ends=ended(snap, read.get(p, "")), kind=kind or "document", day=company_brief.doc_day(b.get("kind") or "document", b)[0] if b else None))
        except Exception as error:
            if p == pkg:
                raise
            LOG.info("A PDF in this chat was skipped: %s", type(error).__name__)
    return out


def from_pictures(snap, texts):
    chunks, done = [], set()
    for c in snap["chunks"]:
        n = str(c["metadata"].get("page"))
        if n not in texts:
            chunks.append(c)
        elif n not in done and texts[n].strip():
            done.add(n)
            parts = pieces_of(texts[n])
            chunks += [dict(c, chunk_id=f"{c['chunk_id']}#picture{i}", text=x) for i, x in enumerate(parts)]
    return dict(snap, chunks=chunks)


def pieces_of(text, size=3000):
    """A long table is cut between two lines. Every later piece begins with the title and the column names again: a number without them proves nothing."""
    lines, out = text.split("\n"), [[]]
    top = next((n for n, l in enumerate(lines[:12]) if l.startswith("Particulars | ")), None)
    head = lines[:top + 1] if top is not None else []
    for l in lines:
        if out[-1] and sum(map(len, out[-1])) + len(l) > size:
            out.append([*head])
        out[-1].append(l)
    return ["\n".join(x) for x in out]


def scanned_results(research, chat, snap):
    try:
        return pdf_reader.is_photo_results(authorized_pdf(research, chat, snap))
    except Exception:
        return False


def store_of(chat):
    return live.q.store.load(chat)


def ask_research(research, chat, pkg, question, plan, snapshot, frame, found):
    """The research agent: one answer from one or several PDFs, every claim checked."""
    left = calls_left(research.app)
    if left < PER_QUESTION:
        r = core.cited_response(snapshot, question, [], [])
        r.update(final_action="execution_failed", verification_status="not_completed", failure_code="NeedApprovedCalls",
                 message=f"This question can use up to {PER_QUESTION} model calls and {left} are approved. Nothing was spent. Type 60 in the black window of the app and press Enter, then ask again.")
        return r
    company, desk = snapshot["document"].get("company"), Desk(research, chat)
    try:
        with watch.step("read_pdf") as facts:
            facts["blocked"] = True                  # stays, if a scan could not be read
            books = shelf(research, chat, company, pkg, snapshot)
            facts["blocked"] = False
    except NeedSummary as need:
        r = core.cited_response(snapshot, question, [], [])
        if need.args[0] == "old":
            r.update(final_action="clarification_response", message="The saved summary of this scanned PDF is from before every number was checked twice, so I do not use its numbers any more. Say \"summarise again\" to read it once more. Nothing was spent.")
            return r
        if need.args[0]:                             # it was tried: never send the user round in a circle
            r.update(final_action="clarification_response", message="This results PDF is a photo, and I could not read its table safely, so I give no numbers from it. Another summary would end the same way. The company's own PDF (not a photo), its presentation or its call usually has the same figures. You can add one with the + below. Nothing was spent.")
            return r
        r.update(final_action="clarification_response", message="This results PDF is a scan, and its hidden text has wrong numbers. Ask me to summarise it first. Then its pages are read as pictures, the numbers are checked, and your questions can be answered. Nothing was spent.")
        return r

    def pick(asked):
        sources, others, how = choose(asked, books, pkg)
        return sources, others, dict(how, broad=how["broad"] or bool(found.get("broad")), also=found.get("also"))
    worker = rg.ResearchAgent(desk, research.app.resources.prompts, lambda asked: interpret(asked, plan.get("history") or (), chat, books, company, pkg, snapshot, desk, frame, found), pick)
    try:
        try:
            state = worker.run(AS_TABLE.sub("", question))
        finally:
            for x in books:                          # also after an error: the older agent and "Delete chat" need the folder
                x.close()
    except NeedCalls:
        raise
    except Exception as error:
        at = [f" at {Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(error.__traceback__) if Path(f.filename).name in (OUR_FILES)][-1:]
        broke = f"{type(error).__name__}: {error}"[:200] + "".join(at)
        LOG.warning("The research agent stopped: %s", broke)
        r = core.cited_response(snapshot, question, [], [])
        spent = desk.account()
        if isinstance(error, (ValueError, KeyError, TypeError, IndexError, AttributeError, AssertionError, ImportError)) and calls_left(research.app) >= PER_QUESTION and len(snapshot["chunks"]) <= research.max_chunks:
            r = langgraph(research, live.q.store, chat, pkg, question, snapshot)      # my fault, not the connection: the older LangGraph answers
            r["integration_diagnostics"] = dict(r.get("integration_diagnostics") or {}, fell_back=broke)
            return live.q.dialogue.add_usage(r, spent)
        r.update(spent, final_action="execution_failed", verification_status="not_completed", answered_by="langgraph", integration_diagnostics=dict(engine="research_graph_v1", error_type=broke))
        if calls_left(research.app) < 1:
            r.update(failure_code="NeedApprovedCalls", message="The approved model calls ran out before this answer was finished. Type 60 in the black window of the app and press Enter, then ask again.")
        else:
            r["message"] = "Something went wrong on my side, such as a dropped connection. It was not your question. Nothing is lost, please ask again."
        return r
    found["handoff"], plan["question"] = state.get("handoff"), state.get("question") or question
    about = dict(engine="research_graph_v1", trace=state["trace"], resolved_question=state.get("question"), planner_error=found.get("planner_error"), pieces=len(state.get("evidence") or []),
                 read_whole=[x.label for x in worker.whole], searched=list(dict.fromkeys(x.label for x in worker.searched)), left_out=len(state["flagged"]), rejected=worker.rejected[:8],
                 vector_search=[dict(x.used or {}, document=x.label, engine="numpy" if x.broke or not x.used else "qdrant", error=x.broke) for x in books if x.used or x.broke])
    if state.get("message") or state.get("handoff"):
        r = core.cited_response(snapshot, question, [], [])
        r.update(desk.account(), final_action="clarification_response", answered_by="langgraph", message=state.get("message") or "", integration_diagnostics=about, **(dict(outcome="outside") if found.get("outside") else {}))
        return r
    at, cites, claims = {e["id"]: e for e in state["evidence"]}, Cites(), []
    mark = lambda i: cites.add(at[i]["source"].pieces[at[i]["piece"]], at[i]["source"].package)
    dates = []
    for c in state["proven"]:
        checked, before = c["claim"], len(dates)
        c = dict(c, claim=only_printed_years(c["claim"], [at[i]["source"].pieces[at[i]["piece"]] for i in c["citations"]], at[c["citations"][0]]["source"], dates))
        c["claim"] = with_month(c["claim"], [at[i]["source"] for i in c["citations"]])
        if not unchanged(checked, c["claim"]):       # code may only touch dates here. All the rest was checked
            LOG.warning("A code edit would have changed more than a date. The checked sentence is shown.")
            c["claim"] = checked
            del dates[before:]
        unclear_percent(c["claim"], [at[i]["source"].pieces[at[i]["piece"]] for i in c["citations"]], dates)
        claims.append(dict(claim=c["claim"], citations=[mark(i) for i in c["citations"]], category="other"))
    with_period(claims, state["proven"], at)
    dates += other_way([c["claim"] for c in claims])
    gaps = rg.difference_notes(state) if claims else []
    for g in gaps:
        for side in g["sides"]:
            side["id"] = mark(side["id"])
    broke = [x.label for x in books if x.broke]
    if broke:
        dates.append(f"The search database (Qdrant) could not be used for {' and '.join(broke)}. The older search (NumPy) was used instead.")
    missing = state["draft"]["missing"] + (["One point is left out because I could not prove it."] if state["flagged"] and claims else [])
    r = core.cited_response(snapshot, question, cites.evidence, claims, missing, verification="synthesis_claims_verified")
    extra = [e for e in cites.evidence if e["evidence_id"] not in {x["evidence_id"] for x in r["evidence"]}] if claims else []
    r["evidence"] += extra                       # the pages behind a difference are shown too
    r.update(desk.account(), cache={}, answered_by="langgraph", call_steps=desk.steps(), differences=gaps, integration_diagnostics=about,
             evidence_packages={e["evidence_id"]: cites.package[e["evidence_id"]] for e in r["evidence"]}, number_notes=said_by(claims, r["evidence"], cites.package, books) + list(dict.fromkeys(dates if claims else [])))
    r["answer_packages"] = list(dict.fromkeys(r["evidence_packages"].values())) or [x.package for x in worker.sources]
    for e in worker.newer_unused(state.get("question") or question, state["evidence"], state["proven"])[:1] if claims else []:
        r["number_notes"].append(f"A newer document also speaks about this: {e['source'].label}, page {e['source'].pieces[e['piece']]['metadata'].get('page')}. Please check it, things may have changed.")
    if claims and worker.section:
        part = worker.section
        pages = sorted({part["source"].pieces[i]["metadata"].get("page") for i in part["pieces"]})
        where = f'"{part["title"]}", {part["source"].label}, p. {pages[0]}' + (f" to {pages[-1]}" if len(pages) > 1 else "")
        if worker.fits_section(state["proven"], state["evidence"]):
            told = state["draft"].get("left_out") or []
            detail = re.compile(r"^\W*details?\W*:\s*", re.I)
            left, main = [detail.sub("", x) for x in told if detail.match(x)], [re.sub(r"^\W*main\W*:\s*", "", x, flags=re.I) for x in told if not detail.match(x)]
            if main:                                 # the writer says so itself, or did not say that it is only a detail: then the answer is not complete
                r["answer"]["missing"], r["answer"]["status"], r["final_action"] = [*(r["answer"].get("missing") or []), *main], "partial", "return_partial_answer"
            r["number_notes"].append(f"This is a short version of {where}." + (f" Not covered here: {'; '.join(x.rstrip('. ') for x in left)}." if left else " Open it for every detail."))
        else:                                        # every sentence is proven, but the main place was not used: that is not a full answer
            more = f"The section {where}. It is about this, but the answer does not use it"
            r["answer"]["missing"], r["final_action"] = [*(r["answer"].get("missing") or []), more], "return_partial_answer"
            r["answer"]["status"] = "partial"
    if worker.how.get("count") and claims:
        r["number_notes"].append("The order is my judgement. Management did not rank these.")
        r["ranked"] = True
    if not claims:
        r.update(message=nothing(state, worker, books), outcome="not_proven" if state["flagged"] or state["draft"]["claims"] else "not_found")
    if found.get("spent"):
        live.q.dialogue.add_usage(r, found["spent"])
    return r


def ended(snap, label):
    """The last day of the time a PDF is about: given at upload, else from its name ("FY26" ended on 31 March 2026)."""
    given, year = snap["document"].get("document_period_end"), re.fullmatch(r"FY(\d\d)", str(label).strip())
    return str(given)[:10] if given else f"20{year[1]}-03-31" if year else None


def with_period(claims, proven, at):
    """"Gross NPAs of 1.15%." When? If no sentence of the answer says it, the first one names the call it is from. By code."""
    if not claims or any(re.search(r"\b(?:Q[1-4]|H[12]|9M|FY ?\d\d|20\d\d)\b", c["claim"]) for c in claims):
        return
    labels = {at[i]["source"].label for c in proven for i in c["citations"]}
    if len(labels) == 1 and all(at[i]["source"].quarter for i in proven[0]["citations"]) and re.search(r"(?:₹|\bRs\.?|\bINR) ?\d|\d ?(?:%|per cent|crore|billion|basis points)", claims[0]["claim"]):
        claims[0]["claim"] = claims[0]["claim"].rstrip(". ") + f" ({labels.pop()})."


PROFIT = re.compile(r"\b(?:EBITDA|EBIT|PBT|PAT|profits?)\b", re.I)


MONTH = "|".join(text_tools.MONTHS) + "|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec"
# After a year comes the end, a mark or a small word. "In March, 2025 crore" and "In May, 2026 units" are amounts, not years. When in doubt it is an amount.
YEAR_ENDS = (r"(?![\d,.]*\d)(?=\s*(?:$|[.,;:)\]\u2013\u2014-]|(?:and|or|but|to|in|on|at|by|for|from|with|without|as|if|when|which|while|where|until|till|after|before|during|through|because|due|subject|"
             r"the|a|an|this|that|it|its|they|their|we|our|is|was|are|were|be|has|have|had|will|would|should|may|might|can|could|onwards?|quarter|call|results?)\b))")


def without_dates(text):
    """The sentence without its dates and without the day that code adds in brackets. Everything else stays, word for word."""
    text = re.sub(r" \(said on \d{1,2} \w+ 20\d\d\)", "", text)
    day = r"\d{1,2}(?:st|nd|rd|th)?"
    text = re.sub(rf"\b20\d\d-\d\d-\d\d\b|\b\d{{1,2}}[/.-]\d{{1,2}}[/.-]20\d\d\b|\b(?:{day}(?: of)? )?(?:{MONTH})\b(?:\.(?= \d))?(?: {day}\b(?! ?%))?(?:,? 20\d\d\b{YEAR_ENDS})?", " ", text, flags=re.I)
    return re.sub(r"[\s,]+(?=[.;:)]|$)|(?<!\d),(?!\d)|\s+", " ", text).split()


def unchanged(checked, shown):
    """Code may take out a year that is not printed, spell a date or add the day of the call. Nothing else: no figure, sign, currency, unit or name."""
    return without_dates(checked) == without_dates(shown)


def unclear_percent(claim, pieces, notes):
    """The call says "EBITDA rose in absolute terms, in percentage terms there is a dip of 2.38%". That can be a percent, or percentage points of the
    margin, and the PDF does not say which. The checked sentence stays as it is. The reader gets a note. Code never turns one into the other."""
    text = " ".join(" ".join(p["text"].split()) for p in pieces)
    for x in dict.fromkeys(re.findall(r"(\d+(?:\.\d+)?) ?(?:%|per ?cent(?!age))", claim)):
        there = re.search(rf"\babsolute (?:terms?|numbers?)\b.{{0,60}}?\b(?:improve|increase|growth|grew|rise|rose|higher|up)\w*.{{0,90}}?\bpercentage terms?\b.{{0,60}}?\b(?:dip|declin|decreas|drop|fall|fell|lower|down|reduc)\w*[^.%]{{0,40}}?\b{re.escape(x)} ?(?:%|per ?cent)", text, re.I)
        if there and re.search(PROFIT.pattern + r"|\bmargin", claim, re.I) and PROFIT.search(text[max(0, there.start() - 300):there.end()]):
            notes.append(f"About the {x}%: the PDF says that the amount went up and that it fell \"in percentage terms\". It does not say if this is a percent or percentage points of the margin. Please compare the two margins.")


def other_way(claims):
    """"The margin rose because ..." and in the same answer "8% in Q2 FY27, 9% in Q1 FY27". The rise is against an older time, and against the quarter
    before it fell. Code compares the two printed figures and says so. Only for one kind of margin and two quarters in a row."""
    for claim in claims:
        kinds = {k.casefold() for k in re.findall(r"\b(EBITDA|EBIT|PBT|PAT|gross|net|operating)\b(?=[^.;]{0,20}\bmargin)", claim, re.I)}
        found = {(int(q), int(y)): float(x) for x, q, y in re.findall(r"(?<![\d.\u2013-])(\d{1,2}(?:\.\d+)?) ?% (?:in|for|during) Q([1-4]) FY ?(?:20)?(\d\d)\b", claim)}
        if len(kinds) != 1 or len(found) != 2:
            continue
        old, new = sorted(found, key=lambda x: (x[1], x[0]))
        if (new[1] - old[1]) * 4 + new[0] - old[0] != 1 or found[old] == found[new]:
            continue
        up, text = found[new] > found[old], " ".join(claims)
        told_up = re.search(r"\b(?:increas|improv|r[io]se|expan|higher|grew)\w*[^.;]{0,40}\bmargin|\bmargins?[^.;]{0,40}\b(?:increas|improv|r[io]se|expan|grew)", text, re.I)
        told_down = re.search(r"\b(?:declin|decreas|f[ae]ll|drop|dip|contract|lower|compress)\w*[^.;]{0,40}\bmargin|\bmargins?[^.;]{0,40}\b(?:declin|decreas|f[ae]ll|drop|dip|contract|compress)", text, re.I)
        if (told_down and not told_up and up) or (told_up and not told_down and not up):
            kind, size = kinds.pop(), abs(found[new] - found[old])
            name = kind.upper() if kind in ("ebitda", "ebit", "pbt", "pat") else kind
            return [f"Against the quarter before, the {name} margin went the other way: {found[old]:g}% in Q{old[0]} FY{old[1]:02d}, {found[new]:g}% in Q{new[0]} FY{new[1]:02d}, "
                    f"{'up' if up else 'down'} {size:.4g} percentage point{'' if size == 1 else 's'}. The reasons above are for the {'fall' if up else 'rise'} against an earlier time."]
    return []


def with_month(claim, sources):
    """"By the end of the month": of which month? The reader sees the day of the call, taken from the document, right behind the words."""
    days = {x.day for x in sources}
    if len(days) != 1 or None in days or any(x.quarter is None for x in sources):
        return claim
    day = days.pop()
    if re.search(rf"\b{text_tools.MONTHS[day.month - 1]}\b", claim, re.I):
        return claim
    return re.sub(r"\b(?:(?:the )?(?:end|middle|beginning|start) of (?:the|this) month|(?:this|next|last) (?:month|week)|today|tomorrow|yesterday)\b", lambda m: f"{m[0]} (said on {day.day} {text_tools.MONTHS[day.month - 1].capitalize()} {day.year})", claim, count=1, flags=re.I)


def only_printed_years(claim, pieces, source, notes):
    """Management said "19th of January", the model wrote "January 19, 2027". The answer keeps what is printed; the year moves to a note."""
    pages = {p["metadata"].get("page") for p in pieces}
    printed = " ".join([p["text"] for p in pieces] + [t["text"] for t in source.turns if t["page"] in pages])
    first = " ".join(" ".join(p["text"] for p in source.pieces if (p["metadata"].get("page") or 9) <= 2).split())
    held = re.search(r"\bheld on (?:\w+day,? )?(.{8,40})", first)      # the date of the call, not of the letter in front of it
    said = text_tools.spoken_date(held[1]) if held else text_tools.spoken_date(first)

    def spelled(m):                                    # 19/01/2027 -> 19 January 2027, unless it is printed like that
        d, mo, y = (m[1], m[2], m[3]) if m[1] else (m[6], m[5], m[4])
        return m[0] if m[0] in printed or not 1 <= int(mo) <= 12 else f"{int(d)} {text_tools.MONTHS[int(mo) - 1].capitalize()} {y}"

    def fix(m):
        short = m["month"][:3]
        if re.search(rf"\b{short}[a-z]*\b\W+(?:\d{{1,2}}(?:st|nd|rd|th)?\W+)?{m['year']}\b", printed, re.I):      # a year in the page header proves nothing
            return m[0]
        if re.search(rf"(?<!\d)(?<!\d[.,]){m['year'][0]}[,\s'\u2019]{{0,2}}{m['year'][1:]}(?:\.\d+)?(?!\d|,\d)", printed):      # it can be an amount, so it is never taken out
            notes.append(f"\"{' '.join(m[0].split()).rstrip(', ')}\": the PDF prints {m['year']}, but not as the year of this date. Please check the page.")
            return m[0]
        month, year = next(n for n, x in enumerate(text_tools.MONTHS, 1) if x.startswith(short.lower())), int(m["year"])
        sure = said and year == said.year + (month < said.month)
        notes.append(f"Management did not say the year for {m['date']}. " + (f"The call was in {text_tools.MONTHS[said.month - 1].capitalize()} {said.year}, so {year} is meant." if sure else "I left it out."))
        return m["date"]
    claim = re.sub(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](20\d\d)\b|\b(20\d\d)-(\d\d)-(\d\d)\b", spelled, claim)
    return re.sub(rf"(?P<date>(?:\b\d{{1,2}}(?:st|nd|rd|th)? (?:of )?)?\b(?P<month>{MONTH})\b\.?(?: \d{{1,2}}(?:st|nd|rd|th)?\b)?),? (?P<year>20\d\d)\b{YEAR_ENDS},?", fix, claim, flags=re.I)


def nothing(state, worker, books):
    """An honest "not there": exactly what was read."""
    unproven = next((m for m in state["draft"]["missing"] if "no proof that it is the" in m), "")
    if unproven:
        return unproven + " So I do not give it."
    if (state["flagged"] or state["draft"]["claims"]) and rg.AMOUNT.search(state["question"]):      # one exact figure was asked: it cannot be split into parts
        return "I could not verify this figure in the PDFs, so I am not guessing."
    if state["flagged"] or state["draft"]["claims"]:
        return "I found something about this, but could not prove an answer from the PDFs, so I am not guessing. Try asking for one part of it."
    if worker.how.get("pages"):
        return "That page does not say this."
    whole, rest = [x.label for x in worker.whole], [x.label for x in worker.searched if x not in worker.whole]
    listed = lambda names: ", ".join(names[:-1]) + " and " * (len(names) > 1) + names[-1]
    did = "I read the whole " + listed(whole) if whole else ""
    did += (" and searched the " if whole else "I searched the ") + listed(list(dict.fromkeys(rest))) if rest else ""
    return did + ". This is not in there." + ("" if len(books) > 1 else " It may be in another document, such as the results or the investor presentation. You can add it with the + below.")


def said_by(claims, evidence, owner, books):
    """After the answer: who said each number, and is it printed at all? Code only, free. It adds a note, never a new fact."""
    at, turns, notes, days = {e["evidence_id"]: e for e in evidence}, {x.package: x.turns for x in books}, [], {x.package: x.day for x in books if x.quarter}
    for c in claims:
        found = [at[i] for i in c["citations"] if i in at]
        text = re.sub(r" \((?:said on [^)]*|Q\d FY\d\d [a-z ]*call)\)", "", c["claim"])
        for day in {days.get(owner[e["evidence_id"]]) for e in found} - {None}:      # "the April 18 call": the day of the call is on its first page, not on this one
            text = re.sub(rf"\b(?:{day:%B} {day.day}|{day.day} {day:%B})\b(?:,? {day.year})?", "", text)
        here = [t for e in found for t in turns.get(owner[e["evidence_id"]], []) if t["page"] == e["metadata"].get("page")]
        asked, loose = checks.who_said(text, dict(enumerate(here)), {t["page"] for t in here}, " ".join(e["text"] for e in found), " ".join(x["claim"] for x in claims))
        for ns, who in asked:
            if "analyst" not in c["claim"].casefold():
                notes.append(f"{' and '.join(f'{n:,g}' for n in ns)} {'comes' if len(ns) == 1 else 'come'} from the question of analyst {who}. Management answered without repeating {'it' if len(ns) == 1 else 'them'}.")
        for n, how in loose:
            if n == int(n) and 1990 <= n <= 2100:      # a year is not an amount: "19 January" said in November 2026 is in 2027
                notes.append(f"Please check the year {n:.0f}: it is not printed there.")
                continue
            notes.append(f"{n:,g} is calculated ({how})." if how else f"Please check {n:,g} on the page: it is not printed there.")
    return list(dict.fromkeys(notes))
