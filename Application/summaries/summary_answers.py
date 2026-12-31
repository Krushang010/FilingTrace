"""Answers "summarise ..." and "compare the calls" inside a chat.

In:  the question and the chat
Out: the summary as an answer, with evidence
"""
import json
import logging
import os
import re
import shutil
import time
from copy import deepcopy

from app import research_quality_v1 as core
from app.research_report_backend_v2 import authorized_pdf

from figures import number_engine as engine
from figures.number_answers import fair_calls
from reading import pdf_reader, scanned_results
from shared import text_tools
from shared.budget import Calls
from shared.chat_pdfs import saved_summaries
from shared.text_tools import same_company
from summaries import call_summary, make_summary

LOG = logging.getLogger(__name__)
BUILD = "summary_agent_v2"
AGAIN = re.compile(r"^\W*(?:please )?(?:regenerate|refresh|rebuild) ", re.I)


def proven_claims(items, snapshots, extra=(), extra_snapshot=None):
    """Summary points that can be tied to the app's own evidence chunks, so later questions can reuse them."""
    category = {"growth": "financial_performance", "margins": "margins_and_cash_flow", "orders": "orders_and_demand",
                "projects": "growth_and_investment", "capital": "growth_and_investment", "other": "other"}
    evidence, claims, ids, work = [], [], {}, []
    for item in items:
        snap = snapshots.get(item.get("package"))
        if item["kind"] == "error" or not snap:
            continue
        b = item["data"]["latest"] if item["kind"] == "call" else item["data"]
        rows = [(f"{x['lead']}: {x['text']}", x["pages"], "financial_performance") for x in b["takeaways"]]
        rows += [(f"{x['lead']}: {x['text']}", x["pages"], "business_and_segments") for s in b["sections"] for x in s["bullets"]]
        rows += [(f"New: {x['what']}: {x['text']} (stage: {text_tools.STAGE.get(x['stage'], 'not stated').lower()})", x["pages"], "growth_and_investment") for x in b.get("new", [])]
        rows += [(f"{x['promise']} (timeline: {x['timeline']})", x["pages"], "management_outlook") for x in b.get("commitments", []) + b.get("plans", [])]
        rows += [(x["text"], x["pages"], "risks_and_uncertainties") for x in b.get("flags", [])]
        work.append((snap, [(t, t, p, k) for t, p, k in rows]))
    if extra:
        work.append((extra_snapshot, [(proof, shown, p, "growth_and_investment") for proof, shown, p in extra]))
    for snap, rows in work:
        for text, shown, pages, kind in rows:
            text, words = text_tools.plain(text), set(re.findall(r"[a-z]{4,}", text_tools.plain(text).lower()))
            near = [c for c in snap["chunks"] if c["metadata"].get("page") in pages]
            near.sort(key=lambda c: -(3 * len(text_tools.numbers(text) & text_tools.numbers(c["text"])) + len(words & set(re.findall(r"[a-z]{4,}", c["text"].lower())))))
            use, missing = [], text_tools.numbers(text)
            for c in near[:4]:
                if not use or missing & text_tools.numbers(c["text"]):
                    use.append(c)
                    missing -= text_tools.numbers(c["text"])
            if extra:                                # the fact stands on two pages: show both
                for n in pages:
                    if use and not any(c["metadata"].get("page") == n for c in use):
                        use += [c for c in near if c["metadata"].get("page") == n][:1]
                use.sort(key=lambda c: c["metadata"].get("page") or 0)
            if not use or missing:                   # calculated or converted numbers stay on the page only
                continue
            for c in use:
                if c["chunk_id"] not in ids:
                    ids[c["chunk_id"]] = f"E{len(ids) + 1}"
                    evidence.append(dict(deepcopy(c), evidence_id=ids[c["chunk_id"]]))
            claims.append(dict(claim=text if shown == text or not extra else text_tools.plain(shown), category=kind, citations=[ids[c["chunk_id"]] for c in use]))
    return evidence, claims


def which_calls(question, have, pkg, history):
    """"Compare both", with more than two calls in the chat: which ones are meant?"""
    newest = sorted(have, key=lambda p: engine.order(have[p]))
    when = engine.take_periods(engine.tidy(question))[1]
    named = [p for p in newest if when["periods"] and have[p] in engine.resolve(dict(when, growth=True, each=None, prev=False), have.get(pkg), list(have.values()))]
    if len(named) > 1:                           # "compare Q4 and Q2"
        return named
    if re.search(r"\b(?:it|this|previous|last|earlier|prior)\b(?! (?:two|three|four|2|3|4))", question, re.I):
        older = [p for p in newest if pkg in have and engine.order(have[p]) < engine.order(have[pkg])]
        return [older[-1], pkg] if older else newest[-2:]
    if re.search(r"\b(?:both|two|2|them|these)\b", question, re.I):      # the two that were just talked about, else the two newest
        last = next((s for _, t in reversed(history) for s in [((t or {}).get("response") or {}).get("summary_packages") or []] if s), [])
        last = [p for p in last if p in have]
        return last if len(last) == 2 else newest[-2:]
    return newest


def answer(research, store, chat, pkg, question, snapshot, mode, only=None):
    documents = [d for d in store.load(chat)["documents"] if d.get("research_ready") is True and d.get("package_sha256")]
    names = {d["package_sha256"]: d.get("name") or "document.pdf" for d in documents}
    snapshots, files = {pkg: snapshot}, []
    for p in [x for x in names if not only or x in only] if mode in ("compare", "several") else [pkg]:
        snapshots.setdefault(p, None)
        snap = snapshots[p] = snapshots[p] or research.evidence.load(chat, p)
        files.append((p, authorized_pdf(research, chat, snap)))

    def owner(p):
        """The company of a PDF as the app itself knows it. The model can write the name shorter, so its spelling never decides."""
        try:
            snapshots[p] = snapshots.get(p) or research.evidence.load(chat, p)
            return snapshots[p]["document"].get("company")
        except Exception:
            return None                              # nobody's: it is then never mixed with another PDF
    quarter = {}
    if mode == "compare":
        calls = []
        for p, raw in files:
            try:
                d = pdf_reader.read_doc(raw, names[p])
                if d["kind"] == "call":
                    quarter[p] = pdf_reader.read_call(raw)["quarter"]
                    calls.append((p, raw))
            except ValueError:
                LOG.info("A document in this chat could not be read as a call")
        files = [(p, raw) for p, raw in calls if p == pkg or same_company(owner(p), owner(pkg))]
        if len(files) > 2:
            chosen = which_calls(question, {p: engine.period(quarter[p]) for p, _ in files}, pkg, store.load(chat)["history"])
            files = [f for f in files if f[0] in chosen]
        if len({quarter[p] for p, _ in files}) < 2:
            if not re.search(r"\bcompar(?:e|ison)\b", question, re.I):
                return None
            r = core.cited_response(snapshot, question, [], [])
            r.update(final_action="clarification_response", message="I can compare earnings calls from two different quarters. This chat has "
                     f"{len(files) or 'no'} readable call{'s' if len(files) > 1 else ''} of one company. Add another quarter's call, then ask again.")
            return r
    label, back = {}, {}
    for p, _ in files:                       # file names can repeat, packages cannot
        n = names.get(p, "document.pdf")
        label[p] = n if n not in back else f"{p[:6]} {n}"
        back[label[p]] = p
    needed = 2 * len(files) if mode != "compare" else len(files) + 3
    if mode != "compare":                    # a scanned results PDF is read from its pictures first: up to 6 more calls
        needed += 6 * sum(scanned_results.needs_pictures(raw) for _, raw in files)
    calls = Calls(research.app, needed)
    cache = research.evidence._directory(chat) / "summary_cache"
    keep = cache
    if AGAIN.search(question) and cache.is_dir():      # work in a new folder: a refused or failed refresh must not cost the last good summary
        cache = keep / f"new_{time.time_ns()}"
        cache.mkdir()
        if mode == "compare":                          # judge the promises again. The calls themselves were read and checked before
            for f in keep.glob("*.json"):
                if "results" not in json.loads(f.read_text(encoding="utf-8")):      # "results" = the promise verdicts
                    shutil.copy2(f, cache / f.name)
    try:
        result = make_summary.analyse_upload([(label[p], raw) for p, raw in files], "compare the quarters" if mode == "compare" else "",
                                      call=calls, max_calls=max(needed + 2, 8), cache=cache, each=mode == "several", one_company=mode == "compare")
    finally:
        if cache != keep:                              # finished parts replace the old ones, everything else stays
            for f in cache.glob("*.json"):
                os.replace(f, keep / f.name)
            shutil.rmtree(cache, ignore_errors=True)
    for item in result["results"]:
        owners = [back[f] for f in item["files"] if f in back]
        if item["kind"] == "call" and len(owners) > 1:
            owners = [p for p in owners if (quarter.get(p) or pdf_reader.read_call(dict(files)[p])["quarter"]) == item["data"]["latest"]["quarter"]]
        item["package"] = owners[0] if owners else None
        if item["package"] and item["kind"] != "error":
            for b in [item["data"]["latest"]] if item["kind"] == "call" else [item["data"]]:
                if owner(item["package"]) and not same_company(b["company"], owner(item["package"])):
                    b["company"] = owner(item["package"])
    fresh = [x for x in result["results"] if x["kind"] == "call" and x["data"]["latest"].get("new")]
    if fresh:                                # was it already discussed in another call of this chat? Free, done by code
        older = []
        for p in names:
            try:
                snapshots[p] = snapshots.get(p) or research.evidence.load(chat, p)
                if snapshots[p]["document"].get("document_type") in (None, "earnings_transcript"):
                    older.append(dict(pdf_reader.read_call(authorized_pdf(research, chat, snapshots[p])), owner=owner(p)))
            except Exception:                # a presentation or a scan is simply not a call
                LOG.info("Not read as an earlier call")
        for x in fresh:
            call_summary.mark_earlier(x["data"]["latest"], [(o["quarter"], o["passages"]) for o in older if same_company(o["owner"], owner(x["package"]))])
    known = {**saved_summaries(store.load(chat)["history"]), **{x["package"]: x["data"] for x in result["results"] if x["kind"] == "results"}}
    for x in result["results"]:
        if x["kind"] == "call":
            fair_calls([x["data"]["latest"]], {p: dict(b, company=x["data"]["latest"]["company"]) for p, b in known.items() if b.get("kind") == "results" and same_company(owner(p), owner(x["package"]))})
    usage = calls.account()
    good = [x for x in result["results"] if x["kind"] != "error"]
    if not good:
        r = core.cited_response(snapshot, question, [], [])
        lost = [back[f] for x in result["results"] if not re.search(r"connection|timed? ?out|limit reached|cut off|wrong shape", x["error"], re.I) for f in x["files"] if f in back]      # asking again would end the same way
        r.update(usage, final_action="execution_failed", verification_status="not_completed", failure_code="SummaryNotCompleted", unreadable_packages=lost,
                 message="The summary could not be finished. " + " ".join(dict.fromkeys(
                     "The internet connection to the model dropped. Finished parts are saved, so asking again continues from there." if re.search(r"connection|timed? ?out", x["error"], re.I)
                     else x["error"] for x in result["results"])))
        return r
    result = json.loads(json.dumps(result, ensure_ascii=False))
    evidence, claims = proven_claims(result["results"], snapshots)
    r = core.cited_response(snapshot, question, evidence, claims, verification="synthesis_claims_verified")
    r.update(usage, final_action="return_answer", verification_status="synthesis_claims_verified", summary_agent=BUILD, summary_report=dict(result, version=BUILD), summary_packages=[p for p, _ in files],
             summary_coverage=dict(indexed_chunks=len(snapshot["chunks"]), report_cache_hit=not usage["provider_attempts"]))
    if len(good) < len(result["results"]):
        r["final_action"] = "return_partial_answer"
    return r
