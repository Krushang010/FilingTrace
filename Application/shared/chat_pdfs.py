"""What is in this chat: which PDFs, of which company and quarter, and which ones already have a summary.

In:  a chat
Out: its PDFs and saved summaries
"""
import logging
import re

from app.research_report_backend_v2 import authorized_pdf

from figures import number_engine as engine
from reading import annual_report, pdf_reader
from shared import text_tools
from shared.text_tools import same_company

LOG = logging.getLogger(__name__)
KINDS = {"earnings_transcript": "call", "investor_presentation": "presentation", "annual_report": "annual report", "quarterly_results": "results PDF", "rating_update": "credit rating", "order_notice": "order notice"}
NAMED = {"quarterly_results": "results PDF|financial results|results filing", "order_notice": "order notice|order announcement", "earnings_transcript": "transcript|earnings call|conference call|concall", "investor_presentation": "investor presentation|presentation|ppt", "annual_report": "annual report", "rating_update": "(?:credit )?rating (?:report|rationale|document|pdf)"}


def true_kind(research, load):
    """Loads a PDF of a chat as before, but a rating report that was saved as an earnings call, or without a kind, gets its real kind. In every old chat too:
    the saved data is not changed, only what the app works with. All other saved kinds stay."""
    def loaded(chat, package):
        snap = load(chat, package)
        saved = snap["document"].get("document_type")
        if saved not in (None, "earnings_transcript"):
            return snap
        try:
            kind = pdf_reader.TRUE_KIND.get(pdf_reader.other_kind(authorized_pdf(research, chat, snap)))
        except Exception:                            # not readable: then nothing is known better
            return snap
        if not kind or saved is None and kind != "rating_update":
            return snap
        right = lambda x: dict(x, document_type=kind)
        return dict(snap, document=right(snap["document"]), chunks=[dict(c, metadata=right(c["metadata"])) for c in snap["chunks"]])
    loaded.first = load
    return loaded


def new_ones(store, chat):
    """PDFs not summarised yet. 'Summarise' right after adding three calls means all three."""
    saved, used = store.load(chat), set()
    for _, turn in saved["history"]:
        r = (turn or {}).get("response") or {}
        if r.get("final_action") in ("return_answer", "return_partial_answer"):      # a failed try, or a question about a PDF, is not a summary
            used |= set(r.get("summary_packages") or [])
    return [d["package_sha256"] for d in saved["documents"] if d.get("research_ready") is True and d.get("package_sha256") and d["package_sha256"] not in used]


def not_used(research, chat, documents, pkg, company):
    """PDFs of this chat that may be of the same company, but do not prove it: no name, or a name that differs only by "India" or "Private".
    They are left out, and the reader is told."""
    loose, out = lambda x: re.sub(r"india|private|pvt", "", text_tools.company_name(x)), []
    for d in documents:
        name = (d.get("identified_metadata") or {}).get("company") or d.get("company")
        if d.get("package_sha256") in (None, pkg) or d.get("research_ready") is not True or same_company(name, company):
            continue
        try:
            name = research.evidence.load(chat, d["package_sha256"])["document"].get("company")      # what the search itself goes by
        except Exception:
            continue                                 # a PDF that cannot be read is told elsewhere
        if same_company(name, company):
            continue
        file = d.get("name") or "One PDF"
        if not text_tools.company_name(name):
            out.append(f"{file} was not used: its company name is not known.")
        elif company and loose(name) == loose(company):
            out.append(f"{file} was not used: it is from {name}, and I cannot be sure that this is {company}.")
    return out if text_tools.company_name(company) or not documents[1:] else ["The company of the open PDF is not known, so only this PDF was used."]


def calls_here(research, chat, documents, snapshots, company, opened):
    """Every readable earnings call of this company in the chat: package -> (quarter, passages, file). Free. The opened PDF always counts."""
    from app.report_dialogue_final import company_key
    out, mine = {}, company_key(company)
    for d in documents:
        p = d["package_sha256"]
        try:
            snapshots[p] = snapshots.get(p) or research.evidence.load(chat, p)
            other = company_key(snapshots[p]["document"].get("company"))
            if p != opened and not same_company(other, mine) or snapshots[p]["document"].get("document_type") not in (None, "earnings_transcript"):
                continue
            raw = authorized_pdf(research, chat, snapshots[p])
            c = pdf_reader.read_call(raw)
            out[p] = (engine.period(c["quarter"]), c["passages"], raw)
        except Exception:                        # a scan or a presentation is simply not a call
            LOG.info("A PDF in this chat could not be read as a call")
    return out


READ_TWICE = 4                                       # the first version whose scanned numbers, periods, basis and unit were all checked against the page


def old_scan(data):
    """A summary of a photographed results PDF from before that. Its numbers are never used again: one of them was wrong and nobody saw it."""
    return data.get("kind") == "results" and bool(data.get("scans") or data.get("read_texts")) and (data.get("reader") or 0) < READ_TWICE


def saved_summaries(history):
    """What the summary agent already verified, newest first: package -> its data. An old scan counts as not summarised. The chat itself still shows it."""
    known = {}
    for _, turn in reversed(history):
        r = (turn or {}).get("response") or {}
        for x in ((r.get("summary_report") or {}).get("results") or []) + (r.get("known_summary") or []):
            if x.get("package") and x["kind"] != "error" and not (isinstance(x.get("data"), dict) and old_scan(x["data"])):
                known.setdefault(x["package"], x["data"]["latest"] if x["kind"] == "call" else annual_report.one_rule(x["data"]))
    return known


def types_here(research, store, chat, pkg, snapshot):
    """package -> kind of document, for the readable PDFs of this company in the chat, oldest upload first."""
    saved, out = store.load(chat), {}
    known = saved_summaries(saved["history"])
    for d in saved["documents"]:
        p = d.get("package_sha256")
        if d.get("research_ready") is not True or not p:
            continue
        try:
            snap = snapshot if p == pkg else research.evidence.load(chat, p)
        except Exception:
            continue
        if p == pkg or same_company(company_name(snap), company_name(snapshot)):
            kind = "quarterly_results" if (known.get(p) or {}).get("kind") == "results" else snap["document"].get("document_type")
            out[p] = kind or (d.get("identified_metadata") or {}).get("document_type")
    return out


def company_name(snap):
    from app.report_dialogue_final import company_key
    return company_key(snap["document"].get("company"))


def named_pdf(research, store, chat, pkg, question, snapshot):
    """The PDF that the words mean. "The results" is the filing. A quarter picks the call of that quarter."""
    kinds = types_here(research, store, chat, pkg, snapshot)
    words = dict(earnings_transcript=r"call|concall|transcript", investor_presentation=r"presentation|ppt|deck|slides?", annual_report=r"annual report", rating_update=r"rating|icra|crisil", order_notice=r"order", quarterly_results=r"results?")
    kind = next((k for k, rx in words.items() if re.search(rf"\b(?:{rx})\b", question, re.I)), None)
    fits = [p for p, k in kinds.items() if k == kind]
    if not kind or not fits or pkg in fits and len(fits) == 1:
        return pkg
    when = engine.take_periods(engine.tidy(question))[1]["periods"]
    if kind == "earnings_transcript" and when:
        have = calls_here(research, chat, [dict(package_sha256=p) for p in fits], {pkg: snapshot}, snapshot["document"].get("company"), pkg)
        exact = [p for p, c in have.items() if any(c[0][0] == w[0] and w[1] in (None, c[0][1]) for w in when)]
        return exact[-1] if exact else pkg if pkg in fits else fits[-1]
    return pkg if pkg in fits else fits[-1]
