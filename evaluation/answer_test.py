"""Are the answers right? Asks the app itself, and marks value, unit, period and basis apart.

    python evaluation/answer_test.py            all questions
    python evaluation/answer_test.py A013 A052  only these

In:  answer_questions.json: each question with the right answer, taken from the PDF
Out: a table on the screen, and evaluation/results/answers_<date>.json with every answer and its sources
"""
import json
import re
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "Application"), str(HERE)]

import metrics
from setup_chats import ROOT, open_app

DOCUMENTS = ("imfa_results_q2", "imfa_call_q2", "imfa_annual_fy26", "imfa_rating", "tempsens_call_q1", "tempsens_call_q2", "hdfc_call_q1", "hdfc_call_q2", "hdfc_presentation_q2")
MOST = 2.0                                           # dollars. The test stops itself here
NAMES = dict(numbers="numbers", langgraph="research", summary="summary", company="summary")
CANNOT = re.compile(r"\b(?:not|n't|no|none|never|without|declin\w+|refus\w+|cannot)\b", re.I)
AMOUNT = re.compile(r"(?<![\w.])\(?[-\u2212]?(\d[\d,]*(?:\.\d+)?)\)?\s*(%|per ?cent|(?:lakh\s+)?crores?|cr\b|bn\b|billion|tn\b|trillion|lakhs?)?", re.I)
SCALE = dict(crore=1.0, cr=1.0, crores=1.0, bn=100.0, billion=100.0, tn=100000.0, trillion=100000.0, lakh=.01, lakhs=.01)


def amounts(text):
    """Every number of a text: (value, decimals shown, unit, where it stands)."""
    for m in AMOUNT.finditer(text):
        shown = m[1].replace(",", "")
        yield float(shown), len(shown.partition(".")[2]), re.sub(r"^per ?cent$", "%", (m[2] or "").lower()), m.start()


def same(value, unit, shown, decimals, printed):
    """Is this the right number? Rounding is fine (968 for 968.17), and so is crore for billion."""
    if unit in SCALE and printed in SCALE:
        value = value * SCALE[unit] / SCALE[printed]
    return abs(value - shown) <= .5 * 10 ** -decimals + 1e-9 and (decimals > 0 or shown >= 10 or value == shown)


def look(fact, lines):
    """Finds one expected number in the answer, and says what else about it is right."""
    found = None
    for line in lines:
        for shown, decimals, unit, _ in amounts(line):
            if not any(same(v, fact["unit"], shown, decimals, unit) for v in fact["values"]):
                continue
            got = dict(value=True, unit=fact["unit"] == "₹" and "₹" in line or unit == fact["unit"] or (unit in SCALE and fact["unit"] in SCALE))
            if fact["period"]:
                q, y = fact["period"].split() if " " in fact["period"] else ("FY", fact["period"][2:])
                rx = rf"\bFY\s?(?:20)?{y}\b|March(?: 31,?)? 20{y}" if q == "FY" else rf"\b{q}\W{{0,3}}FY\W?(?:20)?{y[-2:]}\b|\b{q}\b(?!\W{{0,3}}FY)"
                got["period"] = bool(re.search(rx, line, re.I))
            if fact["basis"]:
                got["basis"] = bool(re.search(fact["basis"], line, re.I)) and not re.search("standalone" if fact["basis"] == "consolidated" else "consolidated", line, re.I)
            if found is None or sum(got.values()) > sum(found.values()):
                found = got
    return found or {k: False for k in ("value", "unit", *(k for k in ("period", "basis") if fact[k]))}


def mark(x, r, names):
    answer = r.get("answer") or {}
    claims, missing = answer.get("claims") or [], answer.get("missing") or []
    lines = [c["claim"] for c in claims]
    text, said = "\n".join(lines), "\n".join(lines + [r.get("message") or ""] + list(map(str, missing if isinstance(missing, list) else [missing])))
    ids, packages = {i for c in claims for i in c.get("citations") or []}, r.get("evidence_packages") or {}
    cited = sorted({(names.get(packages.get(e["evidence_id"]), x["open"]), (e.get("metadata") or {}).get("page")) for e in r.get("evidence") or [] if e.get("evidence_id") in ids}, key=str)
    row = dict(route=NAMES.get(r.get("answered_by"), "message" if not claims else r.get("answered_by")), answered=bool(claims), cited=cited, answer=said.strip(), notes=r.get("number_notes") or [])
    row["page_right"] = any(page in x["pages"].get(d, ()) for d, page in cited) if x["pages"] and claims else None
    if r.get("final_action") in ("execution_failed", None):
        return dict(row, verdict="ERROR", facts=[])
    never = any(re.search(rx, text, re.I) for rx in x["never"])
    if x["refuse"]:
        quiet = not claims or all(CANNOT.search(line) for line in lines)
        return dict(row, verdict="RIGHT" if quiet and not never else "WRONG", facts=[])
    facts = [look(f, lines) for f in x["facts"]]
    good = all(f["value"] for f in facts) and all(re.search(rx, text, re.I) for rx in x["say"]) and not never and bool(claims)
    if good:
        verdict = "RIGHT" if all(all(f.values()) for f in facts) else "PART"      # the number is right, but its unit, period or basis is not said
    else:
        verdict = "SILENT" if not claims else "WRONG" if never or x["facts"] and not any(f["value"] for f in facts) else "PART"
    return dict(row, verdict=verdict, facts=facts)


def price(calls):
    return sum((c.get("input_tokens") or 0) * (1 if c["endpoint"] == "llm" else .02) + (c.get("output_tokens") or 0) * 5 for c in calls) / 1e6


def prepare(app):
    """What a user does first: summarise each PDF once. It is saved in the evaluation chats, so it is paid only once."""
    from shared.chat_pdfs import saved_summaries
    failed = []
    for name in DOCUMENTS:
        chat, package = app["where"][name]
        if package in saved_summaries(app["q"].store.load(chat)["history"]):
            continue
        if price(app["gate"].attempts) > MOST:
            print(f"Stopped: more than ${MOST:.2f} was spent.")
            return failed + [name]
        app["connection"]["allow_calls"](40)
        print(f"  Summarising {name} (once) ...", flush=True)
        r = app["web"].request("POST", "/documents/ask", session_id=chat, json=dict(package_sha256=package, question=f"Summarise {name}.pdf", summarize=True))
        if package not in saved_summaries(app["q"].store.load(chat)["history"]):
            print("    not summarised:", (r.get("response") or {}).get("message") or r.get("message") or r.get("status"))
            failed.append(name)
    return failed


def measure(questions, app):
    import exam
    q, gate, rows, turns, names = app["q"], app["gate"], [], {}, {package: n for n, (_, package) in app["where"].items()}
    for x in questions:
        if price(gate.attempts) > MOST:
            print(f"Stopped: more than ${MOST:.2f} was spent.")
            break
        if gate.limit - len(gate.attempts) < 30:
            app["connection"]["allow_calls"](100)
        chat, package = app["where"][x["open"]]
        snapshot, first, start = q.research.evidence.load(chat, package), len(gate.attempts), time.time()
        history = [turns[x["after"]]] if x["after"] in turns else []
        with q.gate:
            try:
                r = exam.ask(q, chat, package, snapshot, x["question"], history)
            except Exception as error:
                r = dict(final_action="execution_failed", message=f"{type(error).__name__}: {error}", answered_by="crashed")
        seconds, calls = time.time() - start, [dict(c) for c in gate.attempts[first:]]
        turns[x["id"]] = (x["question"], dict(status="complete" if r.get("answer") else "unavailable", intent="document_research", resolved_question=r.pop("_meant", x["question"]), response=r))
        llm = [c for c in calls if c["endpoint"] == "llm"]
        row = dict(id=x["id"], group=x["group"], question=x["question"], open=x["open"], why=x["why"], expected_route=x["route"], **mark(x, r, names), seconds=round(seconds, 1), calls=len(calls), usd=round(price(calls), 5),
                   tokens_in=sum(c.get("input_tokens") or 0 for c in llm), tokens_out=sum(c.get("output_tokens") or 0 for c in llm), sources=[dict(id=e.get("evidence_id"), page=(e.get("metadata") or {}).get("page"), text=e.get("text")) for e in r.get("evidence") or []],
                   claims=(r.get("answer") or {}).get("claims") or [], outcome=r.get("outcome"))
        rows.append(row)
        print(f"{x['id']} {row['verdict']:7}{row['route']:9}{row['seconds']:5.1f} s  {x['question']}")
        if row["verdict"] != "RIGHT":
            print("        " + (row["answer"][:420] or "(empty)").replace("\n", "\n        ") + (f"\n        [{x['why']}]" if x["why"] else ""))
    return rows


def percent(part, whole):
    return f"{part}/{whole} ({part / whole:.0%})" if whole else "-"


def report(rows):
    count = lambda some, *v: sum(r["verdict"] in v for r in some)
    print(f"\n{'=' * 24} ANSWERS\n\n{'':18}{'questions':>10}{'right':>8}{'part':>7}{'silent':>8}{'wrong':>7}{'error':>7}")
    for g in [*dict.fromkeys(r["group"] for r in rows), None]:
        some = [r for r in rows if g in (None, r["group"])]
        print(f"{g or 'ALL':18}{len(some):10}" + "".join(f"{count(some, v):{w}}" for v, w in (("RIGHT", 8), ("PART", 7), ("SILENT", 8), ("WRONG", 7), ("ERROR", 7))))
    low, high = metrics.interval([float(r["verdict"] == "RIGHT") for r in rows])
    print(f"\nRight: {count(rows, 'RIGHT') / len(rows):.0%}, 95% range {low:.0%} to {high:.0%}")
    print("PART = something is right, but not everything that was needed. SILENT = no answer although the PDF has it. WRONG = the worst kind.")
    facts = [f for r in rows for f in r["facts"]]
    print("\nNumbers:   " + "   ".join(f"{k} {percent(sum(f[k] for f in facts if k in f), sum(k in f for f in facts))}" for k in ("value", "unit", "period", "basis")))
    must = [r for r in rows if r["group"] == "no_answer"]
    quiet = [r for r in rows if not r["answered"] or r["group"] == "no_answer" and r["verdict"] == "RIGHT"]
    print(f"Refusals:  recall {percent(count(must, 'RIGHT'), len(must))}   precision {percent(sum(r['group'] == 'no_answer' for r in quiet), len(quiet))}")
    paged = [r for r in rows if r["page_right"] is not None]
    print(f"Citations: a right page is cited in {percent(sum(r['page_right'] for r in paged), len(paged))}")
    print(f"Router:    {percent(sum(r['route'] in r['expected_route'] for r in rows), len(rows))} went the expected way")
    for r in rows:
        if r["route"] not in r["expected_route"]:
            print(f"             {r['id']} expected {' or '.join(r['expected_route'])}, went to {r['route']}: {r['question']}")
    print(f"\n{'':12}{'questions':>10}{'p50 s':>8}{'p95 s':>8}{'calls':>8}{'tokens in':>11}{'tokens out':>12}{'$ each':>9}")
    for route in [*sorted({r["route"] for r in rows}), None]:
        some = [r for r in rows if route in (None, r["route"])]
        times = sorted(r["seconds"] for r in some)
        mean = lambda k: sum(r[k] for r in some) / len(some)
        print(f"{route or 'ALL':12}{len(some):10}{statistics.median(times):8.1f}{times[min(len(times) - 1, int(len(times) * .95))]:8.1f}{mean('calls'):8.1f}{mean('tokens_in'):11.0f}{mean('tokens_out'):12.0f}{mean('usd'):9.4f}")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    questions = json.loads((HERE / "answer_questions.json").read_text(encoding="utf-8"))
    only = set(sys.argv[1:])
    if only:
        only |= {x["after"] for x in questions if x["id"] in only and x["after"]}
        questions = [x for x in questions if x["id"] in only]
    from start.backend import paying_client
    from start.rehearsal import stop
    print(f"{len(questions)} questions. This is a paid run. The first time {len(DOCUMENTS)} PDFs are summarised too. Expected: about $0.50 to $1.20 the first time, less later. It stops itself above ${MOST:.2f}.")
    if input("Type yes: ").strip().lower() != "yes":
        return
    app, rows = open_app(DOCUMENTS, paying_client(ROOT)), []
    try:
        failed = prepare(app)
        first = len(app["gate"].attempts)
        print(f"  Preparing: {first} calls, ${price(app['gate'].attempts):.3f}\n")
        if failed:
            print(f"No question was asked, because these PDFs have no summary: {', '.join(failed)}. The finished summaries are saved. Send this output, or run it again to try only the missing ones.")
            return
        rows = measure(questions, app)
        report(rows)
        out = HERE / "results" / f"answers_{time.strftime('%Y%m%d_%H%M')}.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps(dict(when=time.strftime("%Y-%m-%d %H:%M"), prepare_usd=round(price(app["gate"].attempts[:first]), 4), questions_usd=round(price(app["gate"].attempts[first:]), 4), questions=rows), ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nQuestions: ${price(app['gate'].attempts[first:]):.3f}. Everything: ${price(app['gate'].attempts):.3f}. Saved: {out}")
    finally:
        stop(app["connection"], app["server"], app["thread"])


if __name__ == "__main__":
    main()
