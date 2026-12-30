"""One page with every score, component by component. Reads saved runs only, so it is free.

    python evaluation/component_report.py

In:  evaluation/results/locked_run.json, judge_locked.json and the newest search_<date>.json, plus locked_causes.json and repair_check.json
Out: evaluation/component_report.md for people, evaluation/component_report.json for the dashboard. No question of yours and no PDF text is in them.
"""
import json
import statistics
import sys
from pathlib import Path

import metrics
from scorecard import RESULTS, found, late

HERE = Path(__file__).resolve().parent
WAYS = dict(words="Words only (BM25)", meaning="Meaning only (embeddings)", both="Both together (the app)")
UNSEEN, KNOWN = "unseen companies", "development companies"


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def line(part, asks, right, whole, on, note=""):
    low, high = metrics.wilson(right, whole)
    return dict(part=part, asks=asks, right=right, whole=whole, share=round(right / whole, 4), low=round(low, 4), high=round(high, 4), on=on, note=note)


def search_scores(rows):
    """Every way of searching, at every depth. right: pieces that hold the proof."""
    out = {}
    for name, some in (("all", rows), ("short", [r for r in rows if r["pieces_in_pdf"] < 60]), ("long", [r for r in rows if r["pieces_in_pdf"] >= 60])):
        ways = {}
        for way in WAYS:
            at = {str(k): {m: round(v, 4) for m, v in metrics.average([r["scores"][way][str(k)] for r in some]).items()} for k in (5, 10, 20)}
            low, high = metrics.interval([r["scores"][way]["5"]["recall"] for r in some])
            ways[way] = dict(at, recall5_range=[round(low, 3), round(high, 3)])
        read_ = [r["agent"] for r in some]
        right = [set().union(*map(set, r["right"])) for r in some]
        out[name] = dict(questions=len(some), pdfs=len({r["document"] for r in some}), ways=ways, best_precision5=round(sum(min(5, len(x)) / 5 for x in right) / len(some), 4),
                         reads=dict(recall=round(metrics.average(read_)["recall"], 4), pieces=round(metrics.average(read_)["pieces"], 1), precision=round(sum(len(x & set(r["read"])) / len(r["read"]) for x, r in zip(right, some)) / len(some), 4)))
    return out


def components(run, questions, judged, causes, search):
    key, rows = {x["id"]: x for x in questions}, run["questions"]
    ok = lambda some: sum(r["verdict"] == "RIGHT" for r in some)
    has, none = [r for r in rows if r["group"] != "no_answer"], [r for r in rows if r["group"] == "no_answer"]
    seen = [found(key[r["id"]], r["retrieved"]) for r in has if r.get("searches") and not r.get("not_heard")]
    facts = [b for _, b, _ in seen if b is not None]
    lost = {p: len(v["questions"]) for p, v in causes["parts"].items()}
    figures = [r for r in has if r["route"] == "numbers"]
    mine, planted = [r for r in judged["rows"] if not r["planted"]], [r for r in judged["rows"] if r["planted"]]
    cited, all_ = [r for r in rows if r["page_right"] is not None], search["all"]["ways"]["both"]
    routed = [r for r in rows if r.get("expected_route")]
    money = [r for r in has if key[r["id"]]["facts"]]
    quiet = [r for r in has if r["verdict"] == "SILENT"]
    out = [line("Whole app", "Is the answer right?", ok(rows), len(rows), UNSEEN, "the published score"),
           line("Whole app", "Questions that ask for one figure: is it right in every way?", ok(money), len(money), UNSEEN, f"value, name, unit, period and basis. All {len(money) - ok(money)} misses began in PDF reading and were right when asked again after the repairs. Most of the others were not asked again"),
           line("1 Reading the PDF", "Questions not lost because the PDF was misread", len(rows) - lost["reading"], len(rows), UNSEEN, "two photographed results PDFs and one 195-page filing"),
           line("2 Router", "Did the question go to an expected engine?", sum(r["route"] in r["expected_route"] for r in routed), len(routed), UNSEEN, "all 12 others are on the PDFs that were misread: there was no table to send them to"),
           line("3 Search", "Is a right page among the pieces? (hit rate)", sum(a for a, _, _ in seen), len(seen), UNSEEN), line("3 Search", "Are all needed facts there? (recall, whole answer)", sum(facts), len(facts), UNSEEN),
           line("4 Number engine", "Is a figure from the tables right?", ok(figures), len(figures), UNSEEN, "only questions that reached this engine, so it says nothing about figures lost earlier. The other one: 14.5% calculated, 14.4% printed"),
           line("5 Writing", "Is each sentence proven by its page? (faithfulness)", sum(r["verdict"] == "proven" for r in mine), len(mine), UNSEEN, f"by an AI judge that caught {sum(r['verdict'] != 'proven' for r in planted)} of {len(planted)} planted mistakes. It covers only written answers that were given"),
           line("5 Writing", "Is a right page cited?", sum(r["page_right"] for r in cited), len(cited), UNSEEN, "a figure on a second page counts as wrong here, so this is strict"),
           line("6 Checker", "Questions not lost because it threw out something right", len(rows) - lost["checker"], len(rows), UNSEEN), line("7 Refusing", "Nothing in the PDF: does it say so?", ok(none), len(none), UNSEEN), line("7 Refusing", "The PDF has it: does the app give an answer?", len(has) - len(quiet), len(has), UNSEEN)]
    speed = lambda some: dict(questions=len(some), p50=round(statistics.median(r["seconds"] for r in some), 1), p95=round(late([r["seconds"] for r in some], .95), 1), usd=round(statistics.mean(r["usd"] for r in some), 5))
    return dict(app=run["app"].split(",")[0], when=run.get("when"), questions=len(rows), lines=out, causes={v["name"]: v["questions"] for v in causes["parts"].values()}, verdicts={v: sum(r["verdict"] == v for r in rows) for v in ("RIGHT", "PART", "SILENT", "WRONG", "ERROR")},
                wrong_answers=sum(r["verdict"] == "WRONG" for r in rows), unproven=sum(r["verdict"] != "proven" for r in mine), sentences=len(mine),
                speed={w: speed([r for r in rows if w in ("all", r["route"])]) for w in ("all", "research", "numbers")})


def page(d):
    pct = lambda v: f"{v:.0%}"
    s, c = d["search"], d["components"]
    out = ["# FilingTrace: which part works how well?", "", f"Whole-app and component scores: {c['questions']} questions on companies the app had never seen, app `{c['app']}`, run once. Search ranking scores: {s['all']['questions']} questions on {s['all']['pdfs']} development PDFs, because the locked run did not save the rank.", "",
           "## Every component", "", "| Component | Question it answers | Score | 95% range |", "|---|---|---|---|"]
    out += [f"| {x['part']} | {x['asks']} | **{x['right']}/{x['whole']} = {pct(x['share'])}** | {pct(x['low'])} to {pct(x['high'])} |" for x in c["lines"]]
    notes = [f"- **{x['part']}** ({x['right']}/{x['whole']}): {x['note']}." for x in c["lines"] if x["note"]]
    total = sum(len(v) for v in c["causes"].values())
    out += ["", *notes, f"- **Hallucination:** {c['unproven']} of {c['sentences']} judged sentences were not proven by their page.", f"- Wrong answers given to the user: {c['wrong_answers']} of {c['questions']}.", "",
            "## Which part caused the errors?", "", f"{total} of {c['questions']} questions were not fully right. The part that broke first:", "", "| Part | Questions | Share of all errors |", "|---|---|---|"]
    out += [f"| {n} | {len(v)} | {pct(len(v) / total)} |" for n, v in sorted(c["causes"].items(), key=lambda x: -len(x[1]))]
    out += ["", "## Search, ranked", "", "| Search | Recall@5 | Recall@10 | Recall@20 | Precision@5 | MRR@10 | nDCG@10 |", "|---|---|---|---|---|---|---|"]
    out += [f"| {WAYS[w]} | {v['5']['recall']:.1%} | {v['10']['recall']:.1%} | {v['20']['recall']:.1%} | {v['5']['precision']:.1%} | {v['10']['mrr']:.2f} | {v['10']['ndcg']:.2f} |" for w, v in s["all"]["ways"].items()]
    both = lambda n: s[n]["ways"]["both"]
    out += ["", f"- Precision@5 cannot pass {s['all']['best_precision5']:.1%} here: most questions have only one right piece, so four of five must be wrong.",
            f"- Short PDFs: Recall@5 {both('short')['5']['recall']:.1%}. The long annual report: {both('long')['5']['recall']:.1%} ({s['long']['questions']} questions, one PDF, so a rough figure).",
            f"- What the agent really reads: recall {s['all']['reads']['recall']:.1%} with {s['all']['reads']['pieces']} pieces.", "",
            "## Speed and cost", "", "| Way | Questions | p50 | p95 | Cost each |", "|---|---|---|---|---|"]
    out += [f"| {w} | {v['questions']} | {v['p50']} s | {v['p95']} s | ${v['usd']:.4f} |" for w, v in c["speed"].items()]
    if d.get("repair"):
        out += ["", "## After the repairs", "", f"The failed questions and {d['repair']['asked'] - total} related ones asked again on app `{d['repair']['app']}`: {d['repair']['right']} of {d['repair']['asked']} right. These are known questions: it shows that the repairs work, it is not a new score."]
    out += ["", "## Not measured yet", "", "- Rank scores (MRR, nDCG) on unseen companies.", "- How complete the summaries are.", "- Whether users are satisfied: the app now has a thumb under each answer, and the dashboard counts them."]
    return out


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    searches = sorted(RESULTS.glob("search_*.json"))
    needed = [RESULTS / "locked_run.json", RESULTS / "judge_locked.json"]
    if not searches or not all(p.is_file() for p in needed):
        raise SystemExit("evaluation/results must hold locked_run.json, judge_locked.json and one search_<date>.json. The finished report is component_report.md.")
    search, tested = search_scores(read(searches[-1])["questions"]), read(searches[-1])["when"]
    fixed = read(HERE / "repair_check.json")
    d = dict(search=search, search_when=tested, components=components(read(needed[0]), read(HERE / "locked_questions.json"), read(needed[1]), read(HERE / "locked_causes.json"), search),
             repair=dict(app=fixed["app"], asked=fixed["questions"], right=fixed["right_after"]))
    lines = page(d)
    (HERE / "component_report.json").write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    (HERE / "component_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines) + "\n\nSaved: evaluation/component_report.md")


if __name__ == "__main__":
    main()
