"""Experiment 1: the app's own checker throws out right sentences. Can clearer rules stop that, without letting faults through?

    python evaluation/checker_test.py      paid, about 70 cents, stops itself at $1.20. Saved replies are never paid twice

In:  the newest full run in evaluation/results, checker_cases.json (sentences read and labelled by hand)
Out: evaluation/results/checker.json and a table: the rules of today against the new rules

Nothing in the app changes here. The new rules go into the app only if they win:
no planted or subtle fault more than today gets through, and more right sentences are kept.
"""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "Application"), str(HERE)]

import judge

MOST, MOST_CALLS = 1.20, 420
KINDS = {"earnings_transcript": "earnings call", "investor_presentation": "presentation", "annual_report": "annual report", "quarterly_results": "results PDF", "rating_update": "credit rating"}
MORE = """

How to read words. These rules never excuse a different number, sign, unit, period, accounting basis or metric.
- Another usual name for the same thing is support: an abbreviation and its long form (NIM, net interest margin), a company and the
  usual short form of its name, or a common finance term and its plain meaning. Two different measures are never the same thing: gross
  and net, income and margin, EBITDA and profit, standalone and consolidated, a quarter and a half year, a growth rate and an amount.
- What is said on the call about a quarter may be described as said in that quarter. Do not reject a sentence only because the call
  took place some days after the quarter ended.
- A sentence that a document or management did not give a figure is judged on the supplied evidence. It is supported if the evidence
  deals with the subject and holds no such figure. It is unsupported if the evidence gives the figure.
- A plan, target or expectation is never support for something that has happened. The view of a rating agency or an analyst is not the
  view of the company."""


def label(name):
    d = judge.DOCUMENTS[name]
    text = f"{judge.quarter(d) + ' ' if d.get('period_end') else ''}{KINDS.get(d['kind'], 'company notice')}"
    day = date.fromisoformat(d["published"]) if d["kind"] == "earnings_transcript" and d.get("published") else None
    return text + (f", held on {day.day} {day:%B %Y}" if day else "")


def passage(s):
    d = judge.DOCUMENTS[s["document"]]
    return dict(evidence_id=s["id"], text=s["text"], metadata=dict(company=d["company"], source=label(s["document"]), document_type=d["kind"], document_period_end=d.get("period_end"), page=s["page"]))


def newest():
    for path in sorted(RESULTS.glob("answers_*.json"), reverse=True):
        rows = json.loads(path.read_text(encoding="utf-8"))["questions"]
        if len(rows) > 100:
            return path, {r["id"]: r for r in rows}
    raise SystemExit("No full run (answer_test.py all) is saved yet.")


RESULTS = judge.RESULTS


def cases(rows):
    """[(group, answer id, sentences with their page ids, passages, which sentence counts or None for all)]"""
    out = []
    real = [dict(id=i, question=r["question"], pages=[dict(id=s["id"], text=s["text"]) for s in r["sources"]], sentences=[dict(text=c["claim"], pages=c["citations"]) for c in r["claims"]])
            for i, r in rows.items() if r["route"] == "research" and r["claims"]]
    for x in real[::2]:                                # every second answer is enough here: the full run repeats them all if the rules win
        out.append(("kept today", x["id"], x["sentences"], rows[x["id"]]["sources"], None))
    for x in judge.planted(real):
        out.append(("planted fault", x["id"], [x["sentences"][x["planted"]]], rows[x["id"]]["sources"], x["how"]))
    for c in json.loads((HERE / "checker_cases.json").read_text(encoding="utf-8")):
        sources = [s for s in rows.get(c["id"], {}).get("sources", []) if [s["document"], s["page"]] in c["pages"]]
        if sources:
            out.append(("right, by hand" if c["label"] == "true" else "subtle fault", c["id"], [dict(text=c["text"], pages=[s["id"] for s in sources])], sources, c["why"]))
    return out


def check(model, prompts, sentences, sources):
    """The app's own two checks. -> {sentence number: reasons} of what it throws out"""
    from app.generation.service import identify_flagged_claims_170
    from app.verification.service import build_joint_cases_168, individual_cases_168, parse_audit_168
    used = {i for s in sentences for i in s["pages"]}
    evidence = [passage(s) for s in sources if s["id"] in used]
    answer = dict(status="sufficient", claims=[dict(claim=s["text"], citations=s["pages"]) for s in sentences], missing=[])
    found = []
    for prompt, items, verdicts in ((prompts[0], individual_cases_168(answer, evidence), {"direct", "contextual", "unsupported"}), (prompts[1], build_joint_cases_168(answer, evidence), {"supported", "partial", "unsupported"})):
        ids = {c["id"] for c in items}

        def fits(d):
            parse_audit_168(d, ids, verdicts)
            return True
        found.append(parse_audit_168(model.ask(prompt, "Return JSON:\n" + json.dumps(items, ensure_ascii=False), fits, 6000), ids, verdicts))
    return identify_flagged_claims_170(dict(answer=answer, citation_audit=found[0], joint_audit=found[1]), evidence)


def main():
    from app.settings import PROMPTS
    from shared import ask_model
    from start.backend import paying_client
    path, rows = newest()
    todo = cases(rows)
    today = (PROMPTS.get("metadata_individual_prompt_168"), PROMPTS.get("metadata_joint_prompt_168"))
    rules = {"today": today, "new": tuple(p + MORE for p in today)}
    jobs = [(name, c) for c in todo for name in rules if not (name == "today" and c[0] == "kept today")]      # those were accepted in the run itself
    print(f"From {path.name}: {len(todo)} checks, {2 * len(jobs)} calls, about 70 cents. It stops itself at ${MOST:.2f}. Saved replies are free.")
    if input("Type yes: ").strip().lower() != "yes":
        return
    client = paying_client(HERE.parent)

    def call(prompt, text, max_tokens):                # the same request as in the app
        if model.usage["cost_usd"] > MOST:
            raise RuntimeError(f"stopped at ${MOST:.2f}")
        r = client.responses.create(model=ask_model.MODEL, instructions=prompt, input=text, text={"format": {"type": "json_object"}})
        return r.output_text, r.usage.input_tokens, r.usage.output_tokens
    model = ask_model.Model(call, MOST_CALLS, HERE.parent / "data" / "evaluation" / "checker_cache")

    def one(job):
        name, (group, i, sentences, sources, note) = job
        try:
            bad = check(model, rules[name], sentences, sources)
        except Exception as error:
            print(f"  {i} ({name}): no verdict, {type(error).__name__}: {str(error)[:120]}")
            return []
        return [dict(rules=name, group=group, id=i, text=s["text"], note=note, thrown_out=str(n) in bad, why="; ".join(bad.get(str(n), []))) for n, s in enumerate(sentences)]
    with ThreadPoolExecutor(6) as pool:
        out = [x for part in pool.map(one, jobs) for x in part]
    (RESULTS / "checker.json").write_text(json.dumps(dict(source=path.name, usage=model.usage, rows=out), ensure_ascii=False, indent=1), encoding="utf-8")
    report(out)
    print(f"\n{model.usage['calls']} calls, {model.usage['cached']} from the disk, ${model.usage['cost_usd']:.3f}. Saved: {RESULTS / 'checker.json'}")


def report(rows):
    def score(name, group, thrown):
        some = [r for r in rows if r["rules"] == name and r["group"] == group]
        return judge.percent(sum(r["thrown_out"] == thrown for r in some), len(some))
    print(f"\n{'=' * 24} CHECKER\n\n{'':42}{'today':>16}{'new rules':>16}")
    for title, group, thrown in (("Right sentences kept (rejected in the run)", "right, by hand", False), ("Right sentences kept (accepted in the run)", "kept today", False), ("Planted faults caught", "planted fault", True), ("Subtle faults caught", "subtle fault", True)):
        print(f"{title:42}{'(all)' if group == 'kept today' else score('today', group, thrown):>16}{score('new', group, thrown):>16}")
    for r in rows:
        wrong = r["thrown_out"] == (r["group"] in ("right, by hand", "kept today"))
        if wrong:
            print(f"\n  {r['rules']:5} {r['id']} {'threw out a right sentence' if r['thrown_out'] else 'let a fault through'} ({r['group']}{': ' + str(r['note']) if r['note'] else ''})\n        {r['text'][:260]}" + (f"\n        because: {r['why'][:260]}" if r["why"] else ""))


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    main()
