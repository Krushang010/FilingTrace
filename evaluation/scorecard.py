"""Seven scores of one run, each on its own, so that a bad answer can be traced to the part that failed. Free.

    python evaluation/scorecard.py             the locked run
    python evaluation/scorecard.py [file]      any saved run

In:  evaluation/results/locked_run.json, and judge_locked.json if the judge has run
Out: the scores on the screen, and scorecard.md next to the run
"""
import json
import re
import statistics
import sys
from pathlib import Path

import metrics

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
SEEN = ("L001", "L002", "L003", "L004")
FIELDS = ("value", "metric", "unit", "period", "basis")


def share(part, whole):
    return "{}/{} = {:.0%} (95% range {:.0%} to {:.0%})".format(part, whole, part / whole, *metrics.wilson(part, whole)) if whole else "not measured"


def needs(x):
    """The facts that the search must bring, one test for each. Empty for a calculation: its result is printed on no page, so only the page can be checked."""
    if x["group"] == "calculation":
        return []
    return [lambda t, rx=rx: bool(re.search(rx, t, re.I)) for rx in x["say"]] + [lambda t, f=f: any(re.search(rf"(?<![\d.]){re.escape(f'{v:.2f}'.rstrip('0').rstrip('.'))}0?(?![\d])", t.replace(",", "")) for v in f["values"]) for f in x["facts"]]


def found(x, pieces):
    """-> (is a right page among them, are all facts there or None if that cannot be checked, share of pieces that come from a right page)"""
    right = [p for p in pieces if p["page"] in x["pages"].get(p["document"], ())]
    text, facts = " ".join(" ".join(p["text"].split()) for p in right), needs(x)
    return bool(right), all(need(text) for need in facts) if facts else None, len(right) / len(pieces) if pieces else 0.0


def late(times, q):
    times = sorted(times)
    return times[min(len(times) - 1, int(len(times) * q))]


def card(run, questions, judged=None):
    """The scorecard as lines of Markdown."""
    key, rows = {x["id"]: x for x in questions}, run["questions"]
    is_ = lambda some, *v: sum(r["verdict"] in v for r in some)
    answerable, none = [r for r in rows if r["group"] != "no_answer"], [r for r in rows if r["group"] == "no_answer"]
    out = [f"# Scorecard: {len(rows)} questions, app {run['app'].split(',')[0]}", ""]

    out += ["## 1. Retrieval: did the search bring the right page?", ""]
    if not any("searches" in r for r in rows):
        out += ["- Not measured: this run is older than the retrieval score.", ""]
    else:
        seen = [(r, key[r["id"]]) for r in answerable if r.get("searches") and not r.get("not_heard") and r["id"] in key]
        first, last = [found(x, [p for p in r["retrieved"] if p["round"] == 1]) for r, x in seen], [found(x, r["retrieved"]) for r, x in seen]
        facts = [b for _, b, _ in last if b is not None]
        never = [r for r in answerable if r.get("searches") == 0]
        should = [r for r in never if r["route"] != "numbers"]
        out += [f"- A right page is found, first search: {share(sum(a for a, _, _ in first), len(first))}", f"- A right page is found, with the second look: {share(sum(a for a, _, _ in last), len(last))}",
                f"- All needed facts are found: {share(sum(facts), len(facts))}. Calculations are not in this line ({len(last) - len(facts)}): for them only the page is checked, not its figures"]
        if last:
            out.append(f"- Pieces from a right page: {statistics.mean(c for _, _, c in last):.0%} of {statistics.mean(len(r['retrieved']) for r, _ in seen):.0f} pieces per question")
        out += [f"- Searches that found nothing: {sum(not r['retrieved'] for r, _ in seen)}. They count as not found", f"- Not in this score: {len(never) - len(should)} answers from checked number tables, which need no search",
                f"- Neither the tables nor the search answered: {len(should)}" + (f" ({', '.join(r['id'] for r in should)})" if should else "")]
        deaf = [r["id"] for r in answerable if r.get("not_heard")]
        out += [f"- The test could not record the search: {', '.join(deaf)}"] * bool(deaf) + [""]

    out += ["## 2. Answer correctness", "", f"- **All questions right: {share(is_(rows, 'RIGHT'), len(rows))}**", f"- Questions that have an answer: {share(is_(answerable, 'RIGHT'), len(answerable))}",
            f"- Not right: PART {is_(rows, 'PART')}, SILENT {is_(rows, 'SILENT')}, WRONG {is_(rows, 'WRONG')}, ERROR {is_(rows, 'ERROR')}", "", "| Group | Questions | Right |", "|---|---|---|"]
    for g in dict.fromkeys(r["group"] for r in rows):
        some = [r for r in rows if r["group"] == g]
        out.append(f"| {g} | {len(some)} | {is_(some, 'RIGHT')} |")

    clean = [r for r in rows if r["id"] not in SEEN]
    if len(clean) < len(rows):
        out += ["", f"- Without {', '.join(SEEN)}, whose replies were seen while the test was tried: {share(is_(clean, 'RIGHT'), len(clean))}"]
    if run.get("cut_off"):
        out.append(f"- Cut off from OpenAI, not counted and asked again: {', '.join(c['id'] for c in run['cut_off'])}")
    money = [r for r in answerable if r["id"] in key and key[r["id"]]["facts"]]
    facts = [(r["facts"] or [{}])[0] for r in money]
    named = sum(bool(key[r["id"]]["facts"][0]["basis"]) for r in money)
    out += ["", "## 3. Financial accuracy", "", f"- Covers {len(money)} of {len(rows)} questions: those whose answer is one figure, checked field by field. Figures inside text answers are checked in part 2 (is it there?) and part 4 (is it proven?)", f"- Standalone or consolidated is checked in {named} of them. In the others the PDF or the question does not say it",
            f"- Every field of the figure right: {share(sum(bool(f) and f.get('value') is True and all(f.get(k) is not False for k in FIELDS) and r['verdict'] == 'RIGHT' for f, r in zip(facts, money)), len(money))}",
            f"- A wrong figure given: {is_(money, 'WRONG')}. No figure given: {is_(money, 'SILENT', 'ERROR')}"]
    out += [f"- {k.capitalize()}: {share(sum(f.get(k) is True for f in facts), sum(f.get(k) is not None or not f for f in facts))}" for k in FIELDS]

    out += ["", "## 4. Faithfulness: is each sentence proven by the pages it cites?", ""]
    judgeable = [r for r in rows if r["route"] == "research" and r["claims"]]
    out.append(f"- Covers {len(judgeable)} written answers with {sum(len(r['claims']) for r in judgeable)} sentences. The {sum(r['route'] == 'numbers' and r['answered'] for r in rows)} number answers are not in it: code copies them from tables, part 3 checks them")
    if judged:
        lost = judged.get("no_verdict") or []
        mine, bad = [r for r in judged["rows"] if not r["planted"]], [r for r in judged["rows"] if r["planted"]]
        out += [f"- Sentences proven: {share(sum(r['verdict'] == 'proven' for r in mine), len(mine))}", f"- Partly {sum(r['verdict'] == 'partly' for r in mine)}, not proven {sum(r['verdict'] == 'not_proven' for r in mine)}", f"- Can the judge be trusted? Planted mistakes caught: {share(sum(r['verdict'] != 'proven' for r in bad), len(bad))}"]
    else:
        out.append("- Not measured yet: python evaluation/judge.py locked")
    if judged:
        gone = [x for x in lost if not x["planted"]]
        out.append(f"- No verdict from the judge: {sum(x['sentences'] for x in gone)} sentences of {len(gone)} answers" + (f" ({', '.join(x['id'] for x in gone)}). If all of them were unproven: {share(sum(r['verdict'] == 'proven' for r in mine), len(mine) + sum(x['sentences'] for x in gone))}" if gone else "") + f". Planted tests without a verdict: {sum(x['planted'] for x in lost)}")
    paged = [r for r in rows if r["page_right"] is not None]
    out.append(f"- Citations: a right page is cited in {share(sum(r['page_right'] for r in paged), len(paged))}")

    quiet = [r for r in answerable if r["verdict"] == "SILENT"]
    out += ["", "## 5. Refusals", "", f"- No answer in the PDF, and the app says so: {share(is_(none, 'RIGHT'), len(none))}", f"- No answer in the PDF, but the app answers anyway: {is_(none, 'WRONG')}", f"- The PDF has the answer, but the app gives none: {len(quiet)} of {len(answerable)}" + (f" ({', '.join(r['id'] for r in quiet)})" if quiet else "")]

    routes = [*sorted({r["route"] for r in rows}), None]
    of = lambda route: [r for r in rows if route in (None, r["route"])]
    out += ["", "## 6. Latency", "", "| Way | Questions | p50 | p95 |", "|---|---|---|---|"] + [f"| {w or 'all'} | {len(of(w))} | {statistics.median(r['seconds'] for r in of(w)):.1f} s | {late([r['seconds'] for r in of(w)], .95):.1f} s |" for w in routes]
    out += ["", "## 7. Cost", "", "| Way | Questions | Each | Calls |", "|---|---|---|---|"] + [f"| {w or 'all'} | {len(of(w))} | ${statistics.mean(r['usd'] for r in of(w)):.4f} | {statistics.mean(r['calls'] for r in of(w)):.1f} |" for w in routes]
    asked = sum(r["usd"] for r in rows)
    out += ["", f"- Questions together: ${asked:.3f}" + (f". Reading the PDFs, once: ${max(0, run['usd'] - asked):.3f}" if "usd" in run else "")]

    out += ["", "## Where did it fail?", ""]
    for r in rows:
        if r["verdict"] == "RIGHT" or r["id"] not in key:
            continue
        x, got = key[r["id"]], r.get("retrieved")
        a, b, _ = found(x, got or []) if (got or r.get("searches")) and x["pages"] else (None, None, 0)
        why = "PDF not uploaded" if r["action"] == "not_uploaded" else "the app stopped" if r["verdict"] == "ERROR" else "did not say clearly that the PDF does not have it" if r["group"] == "no_answer" and r["answered"] else "refusal not clear" if r["group"] == "no_answer" else "retrieval: right page not found" if a is False else "retrieval: page found, a fact is missing" if b is False else "writing or checking: all facts were found" if b else "page found, its figures were not checked" if a else "retrieval: the search found nothing" if r.get("searches") else "no search was made"
        out.append(f"- {r['id']} {r['verdict']}: {why}. {r['question']}")
    return out


def show(path=None):
    path = Path(path or RESULTS / "locked_run.json")
    if not path.is_file():
        raise SystemExit(f"There is no {path} yet.")
    questions = [x for name in ("answer", "fresh", "trap", "locked") for x in json.loads((HERE / f"{name}_questions.json").read_text(encoding="utf-8"))]
    judged = path.with_name("judge_locked.json")
    lines = card(json.loads(path.read_text(encoding="utf-8")), questions, json.loads(judged.read_text(encoding="utf-8")) if path.name == "locked_run.json" and judged.is_file() else None)
    out = path.with_name("scorecard.md" if path.name == "locked_run.json" else f"scorecard_{path.stem}.md")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines) + f"\n\nSaved: {out}")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    show(*sys.argv[1:2])
