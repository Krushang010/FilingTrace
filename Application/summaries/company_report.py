"""Answers "tell me everything about this company" and "what is new?".

In:  the question and the chat
Out: one report from all PDFs
"""
import json
import logging
import re
import time
from copy import deepcopy

from app import research_quality_v1 as core
from app.observability_v2 import timed_call
from app.research_report_backend_v2 import authorized_pdf

from figures import number_engine as engine
from figures.number_answers import headline, moved_numbers
from reading import pdf_reader, scanned_results
from shared import ask_model, live, text_tools
from shared.budget import Calls, NeedCalls, calls_left, reason
from shared.chat_pdfs import calls_here, saved_summaries, types_here
from summaries import company_brief
from summaries.summary_answers import BUILD, answer, proven_claims

LOG = logging.getLogger(__name__)


def next_page(snap, x):
    """A sentence can start at the foot of one page and end on the next ("from 1st December, | we will be starting supply"). Then the fact stands on both."""
    pages, said = list(x["pages"]), set(re.findall(r"[A-Za-z]{4,}|\d+\w*", f"{x['what']} {x['text']}"))
    for n in x["pages"]:
        here = [c["text"] for c in snap["chunks"] if c["metadata"].get("page") == n]
        foot = re.split(r"[.?!:]\s", " ".join(here[-1].split()) + " ")[-1].strip() if here else ""
        marks = set(re.findall(r"[A-Z][a-z]{3,}|\d+\w*", foot[-120:]))
        if marks and marks <= said and n + 1 not in pages and any(c["metadata"].get("page") == n + 1 for c in snap["chunks"]):
            pages.append(n + 1)
    return sorted(pages)


def company_view(research, store, chat, pkg, question, snapshot, task):
    """One answer about the company, written by the model from everything its PDFs in this chat already proved.
    None if there is only one PDF. PDFs that were never summarised are read first. Two calls, and free when asked again."""
    here = types_here(research, store, chat, pkg, snapshot)
    if len(here) < 2:
        return None
    company, known = snapshot["document"].get("company"), saved_summaries(store.load(chat)["history"])
    full = lambda p: known.get(p) and "takeaways" in known[p]
    missing, spent, fresh, unread, older = [p for p in here if not full(p)], None, [], [], []
    if task == "new" and missing:                    # an older call that nobody has read is no news: do not pay for it, but say so
        rank = {p: engine.order(c[0]) for p, c in calls_here(research, chat, [dict(package_sha256=p) for p in here], {pkg: snapshot}, company, pkg).items()}
        older = [p for p in missing if p in rank and rank[p] < max(rank.values())]
        missing = [p for p in missing if p not in older]
        if len(here) - len(older) < 2:
            return None
    if missing:
        scans = 0
        for p in missing:
            try:
                scans += scanned_results.needs_pictures(authorized_pdf(research, chat, snapshot if p == pkg else research.evidence.load(chat, p)))
            except Exception:
                LOG.info("One PDF could not be opened")
        need, left = 2 * len(missing) + 6 * scans + 2, calls_left(research.app)
        if left < need:
            raise NeedCalls(f"{len(missing)} of the {len(here)} PDFs {'has' if len(missing) == 1 else 'have'} not been read yet. Reading {'it' if len(missing) == 1 else 'them'} and writing one answer takes up to {need} model calls, and {left} are approved. Nothing was spent.")
        spent = answer(research, store, chat, pkg, question, snapshot, "several", missing)
        fresh = [x for x in (spent.get("summary_report") or {}).get("results", []) if x["kind"] != "error" and x.get("package")]
        known.update({x["package"]: x["data"]["latest"] if x["kind"] == "call" else x["data"] for x in fresh})
        unread = [p for p in missing if not full(p)]
    for p, (when, passages, raw) in calls_here(research, chat, [dict(package_sha256=p) for p in here], {pkg: snapshot}, company, pkg).items():
        day = pdf_reader.call_day(passages, engine.label(when), pdf_reader.read_call(raw).get("front") or "") if when and full(p) else None
        if day:                                      # printed on page 1. Never the model's word for it, and never a guess if it is there
            known[p] = dict(known[p], call_date=day.isoformat())
    for p in here:
        if full(p) and known[p].get("new"):
            snap = snapshot if p == pkg else research.evidence.load(chat, p)
            known[p] = dict(known[p], new=[dict(x, pages=next_page(snap, x)) for x in known[p]["new"]])
    docs = [(p, known[p].get("kind") or "call", known[p]) for p in here if full(p)]
    files = {d["package_sha256"]: d.get("name") or "document.pdf" for d in store.load(chat)["documents"] if d.get("package_sha256")}
    ends = [engine.period(b.get("quarter") or b.get("period") or "") for _, _, b in docs]
    quarters_, years = sorted({x for x in ends if x and x[0][0] == "Q"}, key=engine.order), sorted({x for x in ends if x and x[0] == "FY"}, key=engine.order)
    figures, tables = [], []
    for when in quarters_[-1:] + (years[-1:] if task == "report" or not quarters_ else []):
        r = headline(research, store, chat, pkg, question, snapshot, when, known)
        if r is None:
            continue
        rows = r["number_table"]["rows"]
        at = {e["evidence_id"]: (r["evidence_packages"][e["evidence_id"]], e["metadata"].get("page")) for e in r["evidence"]}
        links = lambda ids: list(dict.fromkeys(at[i] for i in ids if i in at))[:2]
        figures += [(c["claim"], links(c["citations"])) for c in r["answer"]["claims"]]
        pct = lambda x: "–" if x["change"] is None else f"{x['change']:+.1f}{' points' if x['unit'] == '%' else '%'}"
        tables.append(dict(period=engine.label(when), notes=[n for n in r.get("number_notes") or [] if re.search("EBITDA", n)][:2],
                           rows=[dict(name=x["name"], now=x["cells"][0]["text"], prior=(x["prior"] or {}).get("text"), change=pct(x), links=[[*l, "document"] for l in links(x["cells"][0]["ids"])]) for x in rows if x["cells"][0]]))
    began = time.perf_counter()
    calls = Calls(research.app, 2)
    model = ask_model.Model(calls, 2, research.evidence._directory(chat) / "summary_cache")
    try:
        b = company_brief.company_brief(model, company, docs, question, task, figures, tables)
    except NeedCalls:
        raise
    except Exception as error:
        LOG.warning("The company answer was not written: %s %s", type(error).__name__, str(error)[:200])
        b = company_brief.company_list(company, docs, question, task, figures, tables, reason(error))      # the same checked facts and figures, only not written out
    if older:
        b["older"] = [f"Not read, because {'it is an older call' if len(older) == 1 else 'they are older calls'} without a summary: " + ", ".join(files.get(p, "one PDF") for p in older) + "."]
    if unread:
        b["notes"] = b.get("notes", []) + [f"Not included, because it could not be read: {files.get(p, 'one PDF')}." for p in unread]
    evidence, claims, ids = [], [], {}
    snaps = {pkg: snapshot}
    for x in b["answer"] + b["changes"]:             # so that a follow-up question knows what was said, with the passages behind it
        text, use = text_tools.plain(x.get("text") or f"{x['what']}: {x['now']}"), []
        words = set(re.findall(r"[a-z]{4,}", text.lower()))
        for p, page, _ in x["links"][:3]:
            snaps[p] = snaps.get(p) or research.evidence.load(chat, p)
            near = [c for c in snaps[p]["chunks"] if c["metadata"].get("page") == page]
            if near:
                c = max(near, key=lambda c: 3 * len(text_tools.numbers(text) & text_tools.numbers(c["text"])) + len(words & set(re.findall(r"[a-z]{4,}", c["text"].lower()))))
                if (p, c["chunk_id"]) not in ids:
                    ids[p, c["chunk_id"]] = f"E{len(ids) + 1}"
                    evidence.append(dict(deepcopy(c), evidence_id=ids[p, c["chunk_id"]]))
                use.append(ids[p, c["chunk_id"]])
        if use:
            claims.append(dict(claim=text, category="other", citations=list(dict.fromkeys(use))))
    r = core.cited_response(snapshot, question, evidence, claims, verification="synthesis_claims_verified")
    usage = calls.account()
    paid = ((spent or {}).get("summary_report") or {}).get("usage") or {}
    total = dict(calls=model.usage["calls"] + paid.get("calls", 0), cost_usd=round(model.usage["cost_usd"] + paid.get("cost_usd", 0), 4), seconds=round(time.perf_counter() - began + paid.get("seconds", 0), 1))
    page = dict(kind="company", title="Company report" if task == "report" else "What is new", files=[files.get(p, "") for p, _, _ in docs], package=None, data=json.loads(json.dumps(b, ensure_ascii=False)))
    r.update(usage, final_action="return_answer", verification_status="synthesis_claims_verified", answered_by="company", summary_agent=BUILD, summary_report=dict(results=[page], notes=[], usage=total, version=BUILD),
             answer_packages=[p for p, _, _ in docs], evidence_packages={i: p for (p, _), i in ids.items()}, known_summary=[{k: x.get(k) for k in ("kind", "package", "data")} for x in fresh])
    return live.q.dialogue.add_usage(r, spent) if spent else r


def whats_new(research, store, chat, pkg, question, snapshot):
    """The figures of the quarter from the numbers table, then everything new that the summary agent found in the text."""
    r = timed_call("document_research_total", answer, research, store, chat, pkg, question, snapshot, "one")
    items = [x for x in (r.get("summary_report") or {}).get("results", []) if x["kind"] != "error"]
    if not items:
        return r
    b = items[0]["data"]["latest"] if items[0]["kind"] == "call" else items[0]["data"]
    told = lambda x: f"{x['what']}: {x['text']} Stage: {company_brief.stage_name(x).lower()}." + (f" (An update: already discussed in the {x['earlier'][0]} call.)" if x.get("earlier") else "")
    evidence, claims = proven_claims([], {}, [(x["what"] + ": " + x["text"], told(x), next_page(snapshot, x)) for x in b.get("new", [])], snapshot)
    out = core.cited_response(snapshot, question, evidence, claims, verification="synthesis_claims_verified" if claims else "not_completed",
                              missing=[f"{x['what']}: see What's new in the full summary." for x in b.get("new", []) if not any(c["claim"].startswith(text_tools.plain(x["what"])) for c in claims)])
    out.update({k: r[k] for k in ("llm_tokens", "embedding_tokens", "provider_attempts", "unknown_usage_attempts", "cache") if k in r}, answered_by="summary")
    out.update(final_action="return_answer") if claims else out.update(final_action="stop_review_required", message="Nothing new was announced in this document.")
    out["known_summary"] = [{k: x.get(k) for k in ("kind", "package", "data")} for x in items]      # so that later number questions do not pay for this PDF again
    known = {**saved_summaries(store.load(chat)["history"]), pkg: b}
    when = engine.period(b.get("quarter") or b.get("period") or "")
    fair = headline(research, store, chat, pkg, question, snapshot, when, known) if claims and when and any(x.get("kind") == "results" for x in known.values()) else None
    figures = moved_numbers(b, items[0]["kind"], pkg, snapshot) if claims and not fair else None
    if fair:
        figures = dict(claims=fair["answer"]["claims"], evidence=fair["evidence"], table=fair["number_table"])
        out["number_notes"] = [n for n in fair.get("number_notes") or [] if "EBITDA" in n][:2]
        own, first = {e["evidence_id"]: pkg for e in out["evidence"]}, len(out["evidence"])
        out["evidence_packages"] = {**own, **{f"E{first + n}": fair["evidence_packages"][e["evidence_id"]] for n, e in enumerate(fair["evidence"], 1)}}
        out["answer_packages"] = list(dict.fromkeys([pkg, *fair["evidence_packages"].values()]))
    if figures:                                  # its own evidence numbers follow the ones above
        shift = {e["evidence_id"]: f"E{len(out['evidence']) + n}" for n, e in enumerate(figures["evidence"], 1)}
        out["evidence"] = out["evidence"] + [dict(e, evidence_id=shift[e["evidence_id"]]) for e in figures["evidence"]]
        out["answer"]["claims"] = [dict(c, citations=[shift[i] for i in c["citations"]]) for c in figures["claims"]] + out["answer"]["claims"]
        for row in figures["table"]["rows"]:
            for cell in [*row["cells"], row["prior"]]:
                if cell:
                    cell["ids"] = [shift[i] for i in cell["ids"]]
        out["number_table"] = figures["table"]
    return out
