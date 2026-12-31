"""Does the search find the passage that holds the answer? No answer is written, so this costs about one cent, once.

    python evaluation/search_test.py

In:  search_questions.json: each question with the page and the words that prove the answer
Out: a table on the screen, and evaluation/results/search_<date>.json with every question
"""
import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "Application"), str(HERE)]

import metrics
from setup_chats import ROOT, open_app

DEPTHS = (5, 10, 20)
solid = lambda text: re.sub(r"[^a-z0-9%$]", "", text.lower())


def right_pieces(source, needs):
    """For each needed fact: the pieces that hold its words. A label that was cut in two counts for both halves."""
    text, out = [solid(p["text"]) for p in source.pieces], []
    for options in needs:
        hits = set()
        for o in options:
            words = solid(o["words"])
            here = [i for i, p in enumerate(source.pieces) if p["metadata"].get("page") == o["page"]]
            whole = {i for i in here if words in text[i]}
            hits |= whole or {j for i, n in zip(here, here[1:]) if words in text[i][-len(words):] + text[n][:len(words)] for j in (i, n)}
        if not hits:
            raise RuntimeError(f"These words are in no piece: {options}")
        out.append(hits)
    return out


def orders(source, desk, question):
    """Four ways to order the same pieces: words only, meaning only, both (what the app does), and what the agent finally reads."""
    import numpy as np
    from app.retrieval.service import financial_tokenize
    from research import research_graph as rg
    from research.planner import THIS_ONE, engine, filing_words, per_call_question
    phrase = " ".join(engine.tidy(THIS_ONE.sub(" ", per_call_question(question)[1].replace("in this call", " "))).split()) or question      # as in planner.interpret
    both = source.rank(desk, [phrase, *filing_words(question)])
    v = np.asarray(desk.embed([phrase], "retrieval")[0], dtype="float32")
    word, meaning = source.service._bm25.get_scores(financial_tokenize(phrase)), np.asarray(desk.embed([p["text"] for p in source.pieces], "session_document_retrieval")) @ (v / np.linalg.norm(v))
    read = source.pick(both, rg.topic(" ".join([question, *filing_words(question)])), 10, question)
    return dict(words=[int(i) for i in np.argsort(-word, kind="stable")], meaning=[int(i) for i in np.argsort(-meaning, kind="stable")], both=both), read


def measure(questions, app):
    from research.research_answers import Desk, shelf
    research, rows, books = app["q"].research, [], {}
    for x in questions:
        chat, package = app["where"][x["document"]]
        if x["document"] not in books:
            snapshot = research.evidence.load(chat, package)
            source = next(s for s in shelf(research, chat, snapshot["document"]["company"], package, snapshot) if s.package == package)
            books[x["document"]] = source, Desk(research, chat)
        source, desk = books[x["document"]]
        needs, start = right_pieces(source, x["needs"]), time.time()
        ranked, read = orders(source, desk, x["question"])
        row = dict(id=x["id"], document=x["document"], kind=x["kind"], question=x["question"], pieces_in_pdf=len(source.pieces), right=[sorted(n) for n in needs], seconds=round(time.time() - start, 2),
                   top={name: order[:10] for name, order in ranked.items()}, read=read, scores={name: {k: metrics.search_scores(order, needs, k) for k in DEPTHS} for name, order in ranked.items()})
        row["agent"] = dict(recall=sum(bool(n & set(read)) for n in needs) / len(needs), complete=float(all(n & set(read) for n in needs)), pieces=len(read))
        rows.append(row)
    for source, _ in books.values():
        source.close()
    return rows


def report(rows):
    pages = {r["document"]: r["pieces_in_pdf"] for r in rows}
    for title, some in (("ALL", rows), ("SHORT PDFs (under 60 pieces)", [r for r in rows if r["pieces_in_pdf"] < 60]), ("LONG PDFs (60 pieces or more)", [r for r in rows if r["pieces_in_pdf"] >= 60])):
        if some:
            print(f"\n{'=' * 20} {title}")
            table(some)
    print("\nPieces in each PDF:", ", ".join(f"{d} {n}" for d, n in sorted(pages.items(), key=lambda x: x[1])))
    details(rows)


def table(rows):
    names = dict(words="Words only (BM25)", meaning="Meaning only (embeddings)", both="Both, RRF (the app)")
    print(f"\n{len(rows)} questions, {len({r['document'] for r in rows})} PDFs\n")
    print(f"{'':28}" + "".join(f"{h:>13}" for h in ("Recall@5", "Recall@10", "Recall@20", "Complete@10", "Precision@5", "MRR@10", "nDCG@10")))
    for name, label in names.items():
        at = {k: metrics.average([r["scores"][name][k] for r in rows]) for k in DEPTHS}
        print(f"{label:28}" + "".join(f"{v:13.1%}" for v in (at[5]["recall"], at[10]["recall"], at[20]["recall"], at[10]["complete"], at[5]["precision"])) + f"{at[10]['mrr']:13.3f}{at[10]['ndcg']:13.3f}")
    low, high = metrics.interval([r["scores"]["both"][5]["recall"] for r in rows])
    print(f"\nRecall@5 of the app, 95% range: {low:.0%} to {high:.0%}")
    agent = [r["agent"] for r in rows]
    print(f"What the agent finally reads: recall {metrics.average(agent)['recall']:.1%}, complete {metrics.average(agent)['complete']:.1%}, {metrics.average(agent)['pieces']:.1f} pieces on average")
    for other in ("words", "meaning"):
        gap = [r["scores"]["both"][5]["recall"] - r["scores"][other][5]["recall"] for r in rows]
        low, high = metrics.interval(gap)
        print(f"Both minus {names[other]}, Recall@5: {sum(gap) / len(gap):+.1%} (95% range {low:+.0%} to {high:+.0%}): " + ("a real difference" if low > 0 or high < 0 else "too small to tell"))


def details(rows):
    for field in ("kind", "document"):
        print()
        for value in sorted({r[field] for r in rows}):
            some = [r for r in rows if r[field] == value]
            print(f"  {value:20} {len(some):3} questions   Recall@5 {sum(r['scores']['both'][5]['recall'] for r in some) / len(some):6.1%}   agent {sum(r['agent']['recall'] for r in some) / len(some):6.1%}")
    missed = [r for r in rows if r["agent"]["recall"] < 1]
    print(f"\nThe agent did not get everything for {len(missed)} questions:")
    for r in missed:
        print(f"  {r['id']} {r['document']}: {r['question']}")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    questions = json.loads((HERE / "search_questions.json").read_text(encoding="utf-8"))
    from start.backend import paying_client
    from start.rehearsal import stop
    if input(f"{len(questions)} questions. New PDFs are prepared for search once, which costs about 1 cent. Later runs are free. Type yes: ").strip().lower() != "yes":
        return
    app = open_app(sorted({x["document"] for x in questions}), paying_client(ROOT))
    try:
        app["connection"]["allow_calls"](150)
        rows = measure(questions, app)
        report(rows)
        spent = app["gate"].attempts
        out = HERE / "results" / f"search_{time.strftime('%Y%m%d_%H%M')}.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps(dict(when=time.strftime("%Y-%m-%d %H:%M"), calls=len(spent), questions=rows), ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nCalls made: {len(spent)}. Saved: {out}")
    finally:
        stop(app["connection"], app["server"], app["thread"])


if __name__ == "__main__":
    main()
