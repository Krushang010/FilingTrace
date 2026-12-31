"""Exam for the research chatbot, on the Tata Power calls. The right answers were read from the PDFs by hand, not by a model.

Type exam in the black window of the app.

In:  the running app
Out: PASS, CHECK, FAIL or WRONG for every question, and rag_test_result.json in Downloads

It asks the running chatbot the same way the screen does, but saves nothing in your chats.
"""
import json
import re
import time
from pathlib import Path

from reading.pdf_reader import read_call
from summaries.promises import counts

COMPANY, QUARTER, NEEDS = "tata power", "Q2 FY27", {"Q1 FY27", "Q2 FY27"}
# seconds and dollars of your last runs with the older LangGraph, to compare
BEFORE = {3: (25.1, .0145), 4: (20.4, .0155), 5: (19.8, .0136), 6: (20.1, .0121), 7: (33.4, .0219), 8: (18.5, .0134), 9: (35.2, .0219), 10: (13.4, .0133), 11: (31.9, .0195), 17: (53.7, .0391), 18: (43.2, .0346), 19: (27.2, .0185), 20: (32.3, .0170)}


def Q(question, need, pages, tests, never=(), after=None, pdf=None, kind="answer"):
    """need: must be in the answer (None = it must say it does not know, [] = read it yourself). never: must not be in it. pdf: another PDF, by its fingerprint."""
    return dict(question=question, need=need, pages=pages, tests=tests, never=never, after=after, pdf=pdf, kind=kind)


QUESTIONS = {
    1: Q("What was the profit after tax in Q2 FY27 and how much did it grow?", [r"1,?652", r"33"], [3], "one number and its growth"),
    2: Q("What was the revenue in Q2 FY27 compared with the same quarter last year?", [r"19,?886", r"15,?769"], [3], "number with last year"),
    3: Q("Why did profit change this quarter?", [r"businesses"], [3], "reason"),
    4: Q("Why were the renewable capacity addition targets missed, and what is expected for the year?", [r"evacuation|transmission", r"2\.5"], [6], "reason and plan"),
    5: Q("How much will the Shirwata pumped storage project cost and how will it be funded?", [r"11,?871", r"75", r"25"], [4], "project"),
    6: Q("When will the Bhivpuri and Shirwata projects start operating?", [r"2029", r"2031"], [11], "two facts in one answer"),
    7: Q("What is the status of the Mundra power agreement with the states?", [r"Gujarat", r"CERC|regulator"], [5], "status"),
    8: Q("What did management say about coal joint venture profit for the next two quarters?", [r"400"], [9], "analyst says the number, management confirms it"),
    9: Q("How much of the generation EBITDA increase came from DSM?", None, [7], "asked in the call but not answered: it must not invent a number"),
    10: Q("What was the order book at the end of the quarter?", None, [], "not in this PDF: it must say so"),
    11: Q("How much EBITDA did the renewable business make in H1 FY27?", [r"2,?231"], [6], "TRAP: a business number, not the company total", never=[r"8,?494"]),
    12: Q("What were the revenue, EBITDA and profit after tax in H1 FY27?", [r"38,?784", r"8,?494", r"3,?053"], [3], "three numbers at once"),
    13: Q("What was the EBITDA margin in H1 FY27?", [r"21\.9"], [3], "a calculation: 8,494 / 38,784"),
    14: Q("Compare Q1 and Q2 revenue", [r"19,?886", r"18,?898"], [3], "Q1 is never stated: H1 minus Q2"),
    15: Q("How did profit after tax change from Q1 to Q2?", [r"1,?401", r"1,?652", r"17\.9"], [3], "two PDFs in one answer"),
    16: Q("What about EBITDA?", [r"4,?249", r"4,?245"], [3], "follow-up: must remember both quarters", after=15),
    17: Q("How did renewable curtailment change from Q1 to Q2?", [r"8\.8", r"\b11\b", r"\b5(?:\.0)?\s?(?:%|per)"], [7, 10], "the Q1 call said about 5%, the Q2 call says Q1 was 8.8%"),
    18: Q("Tell me about the Singapore case", [r"Court of Appeal|Supreme Court", r"19(?:th)?\b|January"], [4, 11], "was refused before as another company"),
    19: Q("Summarise what management said about the rooftop business", [r"subsid"], [6], "a summary of one topic, not of the whole PDF"),
    20: Q("What are the top 3 risks management talked about?", [r"Kleros|Singapore|arbitration"], [4, 11, 12], "a list from the whole call. The biggest one by money must be in it"),
    21: Q("Compare Q1 and Q2 margins", [r"22\.5", r"21\.3"], [3], "neither margin is printed anywhere: both must be calculated"),
    22: Q("Compare Q1 FY27 and Q2 FY27 consolidated sales and operational EBITDA in a table.", [r"141\.64", r"345\.13", r"38\.72", r"131\.99"], [6], "old case H06, Zen: the exact row, never plain EBITDA. Free",
          pdf="3ba507186357c86c592d1fa873e11f78d9868f7dbcd5dc0aab957a8247a2d379"),
    23: Q("What was the Q2 FY27 adjusted EBITDA and its margin?", [r"adjusted ebitda", r"\b77\b", r"\b5(?:\.0)?\s?%"], [], "old case H07, Shadowfax: must stay adjusted EBITDA. Free",
          pdf="e136b3ec36f315ed56459077475d6fbc53a2eb0d5cbb3f9d85f08ce551475948"),
    24: Q("What was the renewable curtailment in Q1 FY27?", [r"\b5(?:\.0)?\s?(?:%|per)", r"8\.8"], [7, 10], "one quarter, two PDFs, two numbers: it must show both"),
    25: Q("Why did it rise?", [r"connectivity|transmission|evacuation|grid|power line|network"], [7, 8, 10], "memory: 'it' is the curtailment of question 17", after=17),
    26: Q("Q2 me profit kitna badha?", [r"32\.7|33\s?%"], [3], "Hinglish number question: free, from the number engine", kind="number"),
    27: Q("mundra ka kya status hai?", [r"Gujarat|\u0917\u0941\u091c\u0930\u093e\u0924"], [5, 6, 10], "Hinglish"),
    28: Q("Did management keep its promises?", [], [], "promise, deadline, condition and what really happened. First real run", kind="promises"),
    29: Q("Summarise this credit rating", [], [], "credit rating summary. First real run", pdf="rating", kind="summary"),
}
CANNOT = re.compile(r"\bnot (?:\w+ ){0,3}(?:given|stated|provided|disclosed|available|mentioned|quantif\w+|specif\w+|found|find|supported|answered|share\w*|include\w*|contain\w*|among)|did not|does not|no (?:sufficiently|information|evidence|figure|amount|number)|could not|would share|will share|unable|cannot", re.I)


def find_call(q):
    """The chat with the Q2 call, preferring one that also has the Q1 call and saved summaries. Also the other PDFs that some questions need."""
    from app.research_report_backend_v2 import authorized_pdf
    best, others, wanted = None, {}, {x["pdf"] for x in QUESTIONS.values()} - {None, "rating"}
    for row in q.store.list_chats():
        saved, seen, hit = q.store.load(row["chat_id"]), set(), None
        for d in saved["documents"]:
            if d.get("research_ready") is not True or not d.get("package_sha256"):
                continue
            try:
                snap = q.research.evidence.load(row["chat_id"], d["package_sha256"])
                if snap["document"].get("source_sha256") in wanted:
                    others.setdefault(snap["document"]["source_sha256"], (row["chat_id"], d["package_sha256"], snap))
                if "rating_update" in (snap["document"].get("document_type"), (d.get("identified_metadata") or {}).get("document_type")):
                    others.setdefault("rating", (row["chat_id"], d["package_sha256"], snap))
                if COMPANY not in snap["document"]["company"].casefold():
                    continue
                quarter = read_call(authorized_pdf(q.research, row["chat_id"], snap))["quarter"]
            except Exception:
                continue
            seen.add(quarter)
            if quarter == QUARTER:
                hit = (row["chat_id"], d["package_sha256"], snap)
        if hit:
            score = (len(seen & NEEDS), sum(bool(((t or {}).get("response") or {}).get("summary_report")) for _, t in saved["history"]))
            if best is None or score > best[0]:
                best = (score, hit, seen)
    if not best:
        raise RuntimeError(f"No {QUARTER} call of {COMPANY.title()} was found in your chats. Nothing was spent.")
    if not NEEDS <= best[2]:
        print("Note: the chat has no Q1 FY27 call, so questions 15 to 17 cannot fully pass.")
    return best[1], others


def ask(q, chat, pkg, snap, question, history):
    """The same steps as the live question route, without saving the turn."""
    from app import research_quality_v1 as core
    d = q.dialogue
    plan = d.route_question(question, history, pkg, snap["document"]["company"], bool(re.match(r"summari[sz]e (?:this|it|the call)\b", question, re.I)))
    if plan["action"] == "message":
        return dict(message=plan["message"], final_action="message", answered_by="fixed message")
    view = core.assemble_view(q.research, snap, [], chat) if plan["action"] != "retrieve" else None
    r = d.execute(q.research, q.store, chat, pkg, question, plan, view, snap)
    r.setdefault("answered_by", "older path")
    r["_meant"] = plan.get("question") or question
    return r


MONTH = "Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?"
NUMERIC = r"\b\d{1,2}[/.-]\d{1,2}[/.-]20\d\d\b|\b20\d\d-\d\d-\d\d\b"


def judge(r, x):
    answer = r.get("answer") or {}
    claims, missing = answer.get("claims") or [], answer.get("missing") or []
    text = "\n".join([c["claim"] for c in claims] + [g["text"] for g in r.get("differences") or [] if g["claim"] is None])
    said = " ".join([text or r.get("message") or ""] + (["NOT ANSWERED: " + (missing if isinstance(missing, str) else "; ".join(map(str, missing)))] if missing else [])).strip()
    ids = {i for c in claims for i in c.get("citations") or []}
    cited = sorted({(e.get("metadata") or {}).get("page") for e in r.get("evidence") or [] if e.get("evidence_id") in ids} - {None})
    if r.get("final_action") in ("execution_failed", None):
        return "ERROR", said, cited
    printed = " ".join(e.get("text") or "" for e in r.get("evidence") or [])
    if r.get("answered_by") == "langgraph" and (any(not re.search(rf"\b{a[:3]}[a-z]*\W+(?:\d{{1,2}}(?:st|nd|rd|th)?\W+)?{y}", printed, re.I) for a, y in re.findall(rf"\b({MONTH})\b\.?(?: \d{{1,2}}(?:st|nd|rd|th)?)?,? (20[2-9]\d)\b", text))
                                              or any(x not in printed for x in re.findall(NUMERIC, text))):
        return "WRONG", said + "\n(a year in this answer is not printed on its pages)", cited
    if any(re.search(rx, text, re.I) for rx in x["never"]):
        return "WRONG", said, cited
    if x["need"] is None:
        return ("PASS" if CANNOT.search(said) or not claims else "CHECK"), said, cited
    if any(not re.search(rx, text, re.I) for rx in x["need"]) or not claims:
        return "FAIL", said, cited
    if any(n.startswith("Please check") for n in r.get("number_notes") or []):
        return "CHECK", said, cited                  # the app itself is not sure about a number
    return ("PASS" if x["need"] and cited and (not x["pages"] or set(cited) & set(x["pages"])) else "CHECK"), said, cited


def report(r, kind):
    """The promise check and the rating are whole reports. Print the part that matters, and check that every line has its page."""
    items = [x for x in (r.get("summary_report") or {}).get("results") or [] if x["kind"] != "error"]
    if not items:
        return "FAIL", r.get("message") or "no report came back", []
    d = items[0]["data"]
    if kind == "promises":
        t = d.get("track") or {}
        rows = t.get("rows") or []
        lines = [", ".join(f"{n} {k.lower()}" for k, n in counts(rows).items() if n)] + [f"- {x['status'].replace('_', ' ').upper()} | {x['made']} p. {x['made_pages'][0]} | {x['topic']}: {x['promise']} | by: {x['timeline']}" + (f" | depends on: {x['condition']}" if x.get("condition") else "") + f" | {x['outcome']}" + "".join(f" ({a} p. {b})" for a, b in x["where"][:2]) for x in rows]
        return "CHECK" if len(rows) >= 3 and all(x["made_pages"] for x in rows) else "FAIL", "\n".join(lines), sorted({p for x in rows for p in x["made_pages"]})
    if any(t.get("gap") for t in d.get("tables") or []):
        return "FAIL", "; ".join(t["gap"] for t in d["tables"] if t.get("gap")), d.get("used") or []
    rows = [f"{t['title']}: " + " | ".join([v["label"], *map(str, v["values"])]) for t in d.get("tables") or [] for v in t["rows"]]
    lines = [f"{d.get('company')}, {d.get('date')}"] + [f"- {x['lead']}: {x['text']}" for x in d.get("takeaways") or []] + rows[:8]
    return "CHECK" if d.get("takeaways") and rows else "FAIL", re.sub(r"\{[+\-]|[+\-]\}", "", "\n".join(lines)), d.get("used") or []


def run(ns, only=None):
    q = ns["q2g"]
    if not ns.get("summary_connection"):
        raise RuntimeError("Start the app first. Nothing was spent.")
    home, others = find_call(q)
    snap = home[2]
    gate, rows, begin, turns = q.research.app._provider_factory(), [], time.time(), {}
    todo = sorted(QUESTIONS) if only in (None, "new", "all") else list(only)
    slow = sum(n not in (1, 2, 12, 13, 14, 15, 16, 21, 22, 23) for n in todo)
    print(f"Asking {len(todo)} questions about {snap['document']['company']}. About {max(1, round(slow * .2))} to {max(2, round(slow * .4))} minutes.\n")
    for n in todo:
        x = QUESTIONS[n]
        if x["pdf"] and x["pdf"] not in others:
            print(f"{n:>2}. SKIP  {x['question']}\n    That PDF is not in your chats any more.\n")
            continue
        chat, pkg, snap = others[x["pdf"]] if x["pdf"] else home
        with gate.lock:
            first = len(gate.attempts)
        started = time.time()
        with q.gate:                                 # the app does one thing at a time
            try:
                r = ask(q, chat, pkg, snap, x["question"], [turns[x["after"]]] if x["after"] in turns else [])
            except Exception as error:
                r = dict(final_action="execution_failed", message=f"{type(error).__name__}: {error}", answered_by="crashed")
        turns[n] = (x["question"], dict(status="complete" if r.get("answer") else "unavailable", intent="document_research", resolved_question=r.pop("_meant", x["question"]), response=r))
        with gate.lock:
            used = [dict(e) for e in gate.attempts[first:]]
        verdict, said, cited = judge(r, x) if x["kind"] in ("answer", "number") else report(r, x["kind"])
        if x["kind"] == "number" and verdict == "PASS" and r["answered_by"] != "numbers":
            verdict = "CHECK"                        # right answer, but on the slow and paid way
        cost = sum((e.get("input_tokens") or 0) * (1 if e["endpoint"] == "llm" else .02) + (e.get("output_tokens") or 0) * 5 for e in used) / 1e6
        diag = r.get("integration_diagnostics") or {}
        rows.append(dict(n=n, question=x["question"], tests=x["tests"], verdict=verdict, engine=r["answered_by"], outcome=r.get("outcome"), answer=said, notes=r.get("number_notes") or [], cited_pages=cited, right_pages=x["pages"],
                         seconds=round(time.time() - started, 1), calls=len(used), cost_usd=round(cost, 4), final_action=r.get("final_action"), failure=r.get("failure_code"), planner=diag.get("planner_error"), error=diag.get("error_type"),
                         meant=diag.get("resolved_question"), steps=diag.get("trace"), pieces=diag.get("pieces"), read_whole=diag.get("read_whole"), searched=diag.get("searched"), fell_back=diag.get("fell_back"), left_out=diag.get("left_out"),
                         differences=[dict(text=g["text"], told_in_claim=g["claim"], quotes=[f"{s['document']}: {s['quote']}" for s in g["sides"]]) for g in r.get("differences") or []], call_status=[e["status"] for e in used], call_ms=[e.get("elapsed_ms") for e in used], output_tokens=[e.get("output_tokens") for e in used]))
        x = rows[-1]
        print(f"{n:>2}. {verdict:<5} {x['question']}\n    " + (said[:3000 if n in (28, 29) else 900] or "(empty)").replace("\n", "\n    "))
        for g in x["differences"]:
            print("    TWO NUMBERS:", " <-> ".join(g["quotes"]))
        if x["fell_back"]:
            print("    The new agent failed, the older LangGraph answered:", x["fell_back"])
        for note in x["notes"]:
            print("    note:", note)
        print(f"    pages {cited or '-'} | {x['engine']} | {x['seconds']} s | {x['calls']} calls | " + (f"${x['cost_usd']:.4f}" if used else "free") + (f" (before: {BEFORE[n][0]} s, ${BEFORE[n][1]:.4f})" if n in BEFORE else "") + "\n")
        if r.get("failure_code") == "NeedApprovedCalls" or "ran out" in (r.get("message") or ""):
            print("Stopped: approve more calls and run this again.")
            break
    count = {v: sum(x["verdict"] == v for x in rows) for v in ("PASS", "CHECK", "FAIL", "WRONG", "ERROR")}
    print("RESULT: " + ", ".join(f"{n} {v}" for v, n in count.items() if n) + f" | {sum(x['calls'] for x in rows)} calls | ${sum(x['cost_usd'] for x in rows):.3f} | {time.time() - begin:.0f} s")
    print("CHECK = read this one yourself. WRONG = a confident wrong number, the worst kind.")
    same = [x for x in rows if x["n"] in BEFORE]
    if same:
        print(f"The {len(same)} searched questions: before {sum(BEFORE[x['n']][0] for x in same):.0f} s and ${sum(BEFORE[x['n']][1] for x in same):.3f}, now {sum(x['seconds'] for x in same):.0f} s and ${sum(x['cost_usd'] for x in same):.3f}.")
    out = Path.home() / "Downloads" / "rag_test_result.json"
    try:
        out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        print("Saved:", out)
    except OSError as error:
        print("Could not save the result file:", error)
    if only is None and ns["summary_connection"].get("numbers"):
        print("\nThe table of verified numbers, from all your chats:")
        ns["summary_connection"]["numbers"]()
    return rows
