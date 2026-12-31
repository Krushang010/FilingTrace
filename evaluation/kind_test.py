"""Free check: is every kind of PDF taken for what it is? Small PDFs are made here, no model call.

    python evaluation/kind_test.py

In:  nothing. Real PDFs in data/evaluation/pdfs are checked too, if they are there
Out: one line per rule, and "ALL GOOD" or what failed
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "Application")]

import pymupdf

from reading import pdf_reader
from shared import chat_pdfs

bad = []


def check(name, good):
    print(("ok      " if good else "FAILED  ") + name)
    if not good:
        bad.append(name)


def pdf(*pages, wide=False):
    with pymupdf.open() as d:
        for text in pages:
            d.new_page(width=842 if wide else 595, height=595 if wide else 842).insert_textbox((50, 50, 540, 560), text, fontsize=9)
        return d.tobytes()


def read(data):
    try:
        return pdf_reader.read_call(data)["quarter"]
    except ValueError:
        return ""


talk = "\nModerator: Ladies and gentlemen, welcome to the call.\nA Kumar: Thank you. " + "Revenue grew because of more orders and better prices in the quarter. " * 14 + "\nModerator: The next question is from B Shah.\nB Shah: What about margins?\nA Kumar: They will improve. " + "We expect better margins from the new plant. " * 8 + "\nModerator: Thank you."
more = "The company expects steady demand and will add capacity in the current fiscal year. " * 22
PDFS = {
    "rating report": ("rating_update", pdf("ABC Limited: Ratings reaffirmed\nICRA rating action\nKey rating drivers: strong market share in Q1 FY27.\nSales: 100\nMargin: 9\nSales: 110\nMargin: 8\n" + more, "Rating sensitivities\n" + more)),
    "earnings call": ("", pdf("ABC Limited Q2 FY27 Earnings Conference Call\nNovember 4, 2026" + talk, talk)),
    "call that speaks about ratings and audited financial results": ("", pdf("ABC Limited Q2 FY27 Earnings Conference Call. ICRA gave a better rating action. The unaudited financial results are out." + talk, talk)),
    "call behind a letter to the exchange": ("", pdf("To BSE Limited. Sub: Transcript of the earnings call on the unaudited financial results for Q2 FY27.\n" + more, "Management: Welcome. " + more)),
    "presentation": ("investor_presentation", pdf("ABC Limited\nInvestor Presentation Q2 FY27\nRevenue: 100\nExports: 20\nMargin: 9\n" + more, "Revenue: 110\nExports: 25\nMargin: 8\n" + more, wide=True)),
    "results filing": ("quarterly_results", pdf("ABC Limited\nStatement of unaudited standalone financial results for the quarter ended Q2 FY27\n" + more, more)),
    "order notice": ("order_notice", pdf("Regulation 30. ABC Limited has received an order. Name of the entity awarding the order: Railways. Q2 FY27.\n" + more)),
}
for name, (kind, data) in PDFS.items():
    check(f"{name}: {'read as a call' if not kind else 'not read as a call'}", (read(data) == "Q2 FY27" if not kind else read(data) == "") and pdf_reader.TRUE_KIND.get(pdf_reader.other_kind(data), "") == kind)

# Old chats: what was saved stays, only the wrong label is put right when the PDF is opened
chat_pdfs.authorized_pdf = lambda research, chat, snap: PDFS[snap["package_sha256"]][1]


def opened(name, saved):
    first = dict(package_sha256=name, document=dict(company="ABC Limited", document_type=saved), chunks=[dict(chunk_id="c1", text="words", metadata=dict(page=1, document_type=saved))])
    before = json.dumps(first)
    snap = chat_pdfs.true_kind(NS(), lambda chat, package: first)("chat", name)
    kinds = {snap["document"]["document_type"], snap["chunks"][0]["metadata"]["document_type"]}
    return kinds.pop() if len(kinds) == 1 and json.dumps(first) == before and snap["chunks"][0]["text"] == "words" and snap["chunks"][0]["chunk_id"] == "c1" else "changed too much"


for name, saved, want in (("rating report", "earnings_transcript", "rating_update"), ("rating report", None, "rating_update"), ("rating report", "rating_update", "rating_update"), ("rating report", "annual_report", "annual_report"),
                          ("earnings call", "earnings_transcript", "earnings_transcript"), ("earnings call", None, None), ("call that speaks about ratings and audited financial results", "earnings_transcript", "earnings_transcript"),
                          ("presentation", "earnings_transcript", "investor_presentation"), ("presentation", "investor_presentation", "investor_presentation"), ("presentation", None, None), ("results filing", "earnings_transcript", "quarterly_results"), ("results filing", "quarterly_results", "quarterly_results")):
    check(f"old chat, {name} saved as {saved}: shown as {want}", opened(name, saved) == want)


def broken(*_):
    raise ValueError("Original PDF unavailable")


chat_pdfs.authorized_pdf = broken
check("a PDF that cannot be opened keeps its saved kind", opened("rating report", "earnings_transcript") == "earnings_transcript")

# The label on the screen. Only its small functions are run, not the screen itself
import ast
source, names = ast.parse((HERE.parent / "Application" / "screen.py").read_text(encoding="utf-8")), ("ready", "info", "summaries", "quarters", "doc_label")
INSIDE = {"rating": "kind rating", "call": "Q2 FY27", "deck": "kind presentation", "results": "kind results", "unreadable": "kind ", "offline": ""}
box = dict(TRUE_KIND=pdf_reader.TRUE_KIND, call_quarter=lambda chat, package: INSIDE[package])
for n in source.body:
    if getattr(n, "name", None) in names or isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "KIND":
        exec(compile(ast.Module([n], []), "screen.py", "exec"), box)
for package, saved, summary, want in (
        ("rating", "earnings_transcript", None, "Credit rating"), ("rating", None, None, "Credit rating"), ("rating", "earnings_transcript", "Q1 FY27", "Credit rating"), ("rating", None, "Q1 FY27", "Credit rating"), ("rating", "rating_update", None, "Credit rating"),
        ("call", "earnings_transcript", None, "Earnings call \u00b7 Q2 FY27"), ("call", "earnings_transcript", "Q2 FY27", "Earnings call \u00b7 Q2 FY27"), ("call", None, None, "Document"), ("call", None, "Q2 FY27", "Document \u00b7 Q2 FY27"),
        ("deck", "earnings_transcript", None, "Presentation"), ("deck", None, None, "Document"), ("results", "earnings_transcript", None, "Results"), ("unreadable", "earnings_transcript", None, "Earnings call"),
        ("offline", "earnings_transcript", "Q2 FY27", "Earnings call \u00b7 Q2 FY27"), ("unreadable", "annual_report", None, "Annual report")):
    d = dict(package_sha256=package, research_ready=True, identified_metadata=dict(document_type=saved))
    turns = [("q", dict(response=dict(summary_report=dict(results=[dict(kind="call", package=package, data=dict(latest=dict(quarter=summary)))]))))] if summary else []
    check(f"screen, {package} saved as {saved}{', old call summary' if summary else ''}: {want}", box["doc_label"](d, box["quarters"](turns, "chat", [d])) == want)

known, folder = {d["sha256"]: (n, d["kind"]) for n, d in json.loads((HERE / "documents.json").read_text(encoding="utf-8")).items()}, HERE.parent / "data" / "evaluation" / "pdfs"
from hashlib import sha256
for file in sorted(folder.glob("*.pdf")) if folder.is_dir() else ():
    data = file.read_bytes()
    name, kind = known.get(sha256(data).hexdigest(), ("", ""))
    if name:
        check(f"real PDF {name}: {kind}", bool(read(data)) if kind == "earnings_transcript" else not read(data))

print("\nALL GOOD" if not bad else f"\nFAILED: {len(bad)}")
sys.exit(bool(bad))
