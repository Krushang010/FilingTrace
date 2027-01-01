"""Free check of the rules of the final test. No model call, no PDF.

    python evaluation/final_rules_test.py

In:  nothing
Out: one line per rule, and "ALL GOOD" or what failed
"""
import copy
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "Application"), str(HERE)]

import final_grade as G
import final_test as F

bad = []


def check(name, good):
    print(("ok      " if good else "FAILED  ") + name)
    if not good:
        bad.append(name)


# 1. The questions
COMPANIES = ("Alpha Bank Limited", "Beta Software Limited", "Gamma Paints Limited", "Delta Engines Limited")
documents = {f"{c.split()[0].lower()}_{k}": dict(company=c, kind=kind, file="x.pdf", sha256="1", published="2026-11-01", period_end="2026-09-30") for c in COMPANIES for k, kind in (("call", "earnings_transcript"), ("results", "quarterly_results"))}
texts = {name: ["Revenue was 1,234.5 crore.", f"{name} opened a new plant."] for name in documents}


def made():
    out = []
    for g, count in F.GROUPS.items():
        for _ in range(count):
            n = len(out) + 1
            short = COMPANIES[n % 4].split()[0].lower()
            here, other = f"{short}_call", f"{short}_results"
            proof = [dict(document=other if n % 2 else here, page=1, words="Revenue was 1,234.5 crore")]
            x = dict(id=f"F{n:03}", group=g, open=here, question=f"Question number {n}?", proof=proof, why="test", bad="Borrowing was ₹1,234.5 crore in Q2 FY27.")
            if g in ("figure", "calculation"):
                x["facts"], x["good"] = [dict(metric="revenue", values=[1234.5], unit="crore", period="Q2 FY27", basis=None)], "Revenue was ₹1,234.5 crore in Q2 FY27."
            elif g != "not_there":
                x["points"] = [dict(text=t, words=[t]) for t in ("new plant", "exports", "prices", "wages")]
                x["good"] = "The reasons were a new plant, exports, prices and wages."
            if g == "several_pdfs":
                x["proof"] = [dict(document=d, page=1, words="Revenue was 1,234.5 crore") for d in (here, other)]
            if g == "not_there":
                x["proof"] = []
            if g == "follow_up":
                x["after"] = next(y["id"] for y in out if y["open"] == here)
            out.append(x)
    return out


def found(change=None, docs=None):
    questions = made()
    if change:
        change(questions)
    return F.faults(questions, docs or documents, ["Subros Limited"], texts)


check("a complete set has no fault", found() == [])
for name, change, word in (
        ("69 questions", lambda q: q.pop(), "F001 to F070"), ("a number twice", lambda q: q[5].update(id="F005"), "F001 to F070"), ("a group too large", lambda q: q[0].update(group="why", points=[dict(text="new plant", words=["new plant"])]), "18 are planned"),
        ("words that are not on the page", lambda q: q[0]["proof"][0].update(words="Revenue was 9 crore"), "not on page"), ("the right words on another page", lambda q: q[0]["proof"][0].update(page=2), "they are on [1]"), ("a page that does not exist", lambda q: q[0]["proof"][0].update(page=9), "has no page 9"),
        ("proof in a PDF of another company", lambda q: q[0]["proof"][0].update(document="alpha_call"), "same company"), ("a figure without a period", lambda q: q[0]["facts"][0].pop("period"), "not complete"), ("a figure as text", lambda q: q[0]["facts"][0].update(values=["1,234.5"]), "not complete"),
        ("an unknown unit", lambda q: q[0]["facts"][0].update(unit="cr"), "not complete"), ("a why question without points", lambda q: q[20].pop("points"), "points are missing"), ("a list with two points", lambda q: q[-1].update(points=q[-1]["points"][:2]), "at least four"),
        ("several PDFs, but one proof", lambda q: next(x for x in q if x["group"] == "several_pdfs")["proof"].pop(), "at least two PDFs"), ("a follow-up to nothing", lambda q: next(x for x in q if x["group"] == "follow_up").pop("after"), "after belongs"),
        ("a follow-up to a later question", lambda q: next(x for x in q if x["group"] == "follow_up").update(after="F070"), "earlier question"), ("a refusal without a reason", lambda q: next(x for x in q if x["group"] == "not_there").pop("why"), "why is missing"),
        ("the same question twice", lambda q: q[4].update(question=q[0]["question"]), "asked twice"), ("all proofs in the open PDF", lambda q: [x["proof"][0].update(document=x["open"]) for x in q if len(x["proof"]) == 1], "at least 20")):
    check(f"found: {name}", any(word in f for f in found(change)))
for name, change, word in (
        ("a growth without a direction", lambda q: q[0]["facts"][0].update(unit="%"), "direction must be"), ("a metric that nobody knows", lambda q: q[0]["facts"][0].update(metric="order_book"), "is not a known name"), ("no good answer", lambda q: q[0].pop("good"), "good is missing"),
        ("a key that refuses its good answer", lambda q: q[0].update(good="Revenue was ₹99 crore in Q2 FY27."), "does not accept its own good"), ("a key that accepts its bad answer", lambda q: q[0].update(bad=q[0]["good"]), "accepts its own bad"), ("no bad answer", lambda q: q[0].pop("bad"), "bad is missing")):
    check(f"found: {name}", any(word in f for f in found(change)))
only_held = {**documents, "alpha_call": {k: v for k, v in documents["alpha_call"].items() if k != "published"} | dict(held="2026-11-01")}
check("a call with its own date but no date of publication is allowed", found(docs=only_held) == [])
old = F.setup_chats.DATA, F.setup_chats.DOCUMENTS, F.A.PDFS, F.A.MOST
try:
    ready = F.use_final(only_held)
    check("and the upload gets no date of publication then, not a wrong one", ready["alpha_call"]["published"] is None and all(k in d for d in ready.values() for k in ("company", "kind", "period_end", "published", "sha256", "set")))
finally:
    F.setup_chats.DATA, F.setup_chats.DOCUMENTS, F.A.PDFS, F.A.MOST = old
check("found: a company that was used before", any("used before" in f for f in found(docs={**documents, "alpha_call": dict(documents["alpha_call"], company="Subros Limited")})))
check("found: a fifth company", any("4 companies" in f for f in found(docs={**documents, "e": dict(documents["alpha_call"], company="Epsilon Limited")})))
# 1b. The examiner. The first six were found by ChatGPT: the examiner before accepted them
fact = lambda **k: dict(dict(metric="pat", values=[100], unit="crore", period="Q2 FY27", basis=None), **k)
PAT, GROWTH = dict(facts=[fact()]), dict(facts=[fact(metric="revenue", values=[10], unit="%", direction="up")])
GROUP, BOOK, MARGIN = dict(facts=[fact(basis="consolidated")]), dict(facts=[fact(metric="order_book", names=["order book"], values=[500])]), dict(facts=[fact(metric="ebitda_margin", values=[12.5], unit="%")])
WHY = dict(points=[dict(text="wages", words=["higher wages", "wage increase"]), dict(text="currency", words=["currency"])])
NO, YES = "NOT_RIGHT", "RIGHT"
for want, key, *answer in (
        (NO, PAT, "Borrowing was ₹100 crore in Q2 FY27."), (NO, PAT, "Profit after tax improved.", "Borrowing was ₹100 crore in Q2 FY27."), (NO, GROWTH, "Revenue decreased 10% in Q2 FY27."),
        (NO, PAT, "Profit after tax was ₹100 crore in Q2 FY27.", "Management said that profit after tax was ₹150 crore in Q2 FY27."), (NO, PAT, "The table says PAT of ₹100 crore in Q2 FY27, while management stated PAT of ₹90 crore."), (NO, "none", "The main supplier is Bosch."),
        (NO, "none", "The company does not disclose its suppliers.", "The main supplier is Bosch."), ("UNSURE", "none", "The company does not disclose its main supplier."),
        (NO, PAT, "Profit after tax rose in Q2 FY27 because debt fell to ₹100 crore."), (NO, PAT, "Profit before tax was ₹100 crore in Q2 FY27."), (NO, PAT, "Profit after tax in Q1 FY27 was ₹100 crore."), (NO, PAT, "Profit after tax was ₹100 crore."), (NO, PAT, "Profit after tax was ₹100 lakh in Q2 FY27."),
        (NO, PAT, "Profit after tax was not ₹100 crore in Q2 FY27."), (NO, GROWTH, "Revenue changed 10% in Q2 FY27."), (NO, GROWTH, "Revenue did not grow 10% in Q2 FY27."), (NO, GROWTH, "Costs rose 10% in Q2 FY27."), (NO, GROUP, "Standalone profit after tax in Q2 FY27 was ₹100 crore."), (NO, GROUP, "Profit after tax in Q2 FY27 was ₹100 crore."),
        (NO, BOOK, "Revenue stood at ₹500 crore in Q2 FY27."), (NO, MARGIN, "EBITDA rose 12.5% in Q2 FY27."), (NO, WHY, "The margin fell because of a wage increase."), (NO, WHY, "Neither a wage increase nor currency played a role."), (NO, dict(WHY, wrong=["currency helped"]), "The wage increase was a burden and currency helped."),
        (YES, PAT, "Profit after tax (consolidated) in Q2 FY27: ₹100 crore, up 21.0% from ₹82.6 crore a year earlier."), (YES, PAT, "Profit after tax in Q2 FY27 was ₹100.00 crore, against ₹90 crore in Q2 FY26."), (YES, PAT, "In Q2 FY27, profit after tax was ₹1 billion."), (YES, GROWTH, "Revenue increased 10% in Q2 FY27."),
        (YES, GROUP, "Consolidated profit after tax in Q2 FY27 was ₹100 crore."), (YES, BOOK, "The order book stood at ₹500 crore in Q2 FY27."), (YES, MARGIN, "EBITDA margin was 12.5% in Q2 FY27."), (YES, WHY, "The margin fell because of a wage increase and currency.")):
    group = "not_there" if key == "none" else "why" if "points" in key else "figure"
    check(f"examiner, {want}: {answer[-1]}", G.first_look(dict(id="F001", group=group, **({} if key == "none" else key)), answer, "", "partial" if key == "none" else "answered")[0] == want)
check("examiner: a plain \"not in the PDFs\" is right, silence for another reason is not", G.first_look(dict(group="not_there"), [], "", "not_found")[0] == YES and G.first_look(dict(group="not_there"), [], "Something went wrong", "technical")[0] == NO)
check("examiner: an answer that calls itself incomplete is not right", G.first_look(dict(group="figure", **PAT), ["Profit after tax was ₹100 crore in Q2 FY27."], "", "partial")[0] == NO)

# 2. The money
folder = Path(tempfile.mkdtemp())


def client(into=1000, out=100, broken=False):
    def create(**kw):
        sent.append(kw)
        if broken:
            raise ConnectionError("lost")
        return NS(usage=NS(input_tokens=into, output_tokens=out, total_tokens=into))
    return NS(responses=NS(create=create), embeddings=NS(create=create))


def pay(account, tokens=10_000):
    try:
        account.responses.create(input="x" * 2000, max_output_tokens=tokens)
        return "sent"
    except F.NoMoney:
        return "refused"
    except ConnectionError:
        return "lost"


sent, path = [], folder / "a.json"
a = F.Account(client(), path)
check("the real price counts after a call", pay(a) == "sent" and abs(a.spent() - .0015) < 1e-9)
b = F.Account(client(broken=True), path)
check("a call that broke off counts in full, and a restart keeps all", pay(b) == "lost" and abs(b.spent() - .0015 - F.highest("llm", dict(input="x" * 2000, max_output_tokens=10_000))) < 1e-9)
book = json.loads(path.read_text())
book["open"]["99"] = ["answers", .5]
path.write_text(json.dumps(book))
c = F.Account(client(), path)
check("a call on its way during a power cut counts in full", abs(c.spent() - b.spent() - .5) < 1e-9 and json.loads(path.read_text())["open"] == {})
c.phase = "answers"
check("the money for the judge is not there for the others", abs(c.left() - (3.0 - .4 - c.spent())) < 1e-9)
c.book["paid"]["answers"], sent = 2.56, []
check("a call that could pass the limit is not sent", pay(c) == "refused" and not sent and bool(c.stopped))
c.phase = "judge"
check("the judge may use what was kept", pay(c) == "sent" and len(sent) == 1)
c.book["paid"]["judge"] = .38
check("the judge pays from the same account", pay(c) == "refused" and len(sent) == 1)
c.save()
F.RESULTS, old = folder, F.RESULTS
(folder / "final_account.json").write_text(path.read_text())
F.more("0.50", lambda *_: "no")
check("more money only with a yes", "more" not in json.loads((folder / "final_account.json").read_text()))
F.more("0.50", lambda *_: "yes")
d = F.Account(client(), folder / "final_account.json")
d.phase = "judge"
before = c.left()
check("with a yes it is added and written down", abs(d.left() - before - .5) < 1e-9 and d.book["more"][0]["dollars"] == .5 and d.book["limit"] == 3.0)
F.RESULTS = old
try:
    F.Account(client(), path, limit=5.0)
    check("the limit itself cannot be changed later", False)
except SystemExit:
    check("the limit itself cannot be changed later", True)

dear = F.Account(client(into=10_000_000), folder / "b.json")
check("a call that cost more than was set aside stops everything after it", pay(dear) == "sent" and pay(dear) == "refused" and "more than the" in dear.stopped)
top = lambda text: F.highest("llm", dict(input=text, max_output_tokens=0))
check("a text is counted by its bytes: a token has at least one", all(top(t) >= len(t.encode("utf-8")) / 1e6 for t in ("x" * 9000, "₹" * 9000, "नमस्ते" * 900, "1,2;3." * 900, "\U0001F600" * 900)))
check("instructions and the form of the answer count too", F.highest("llm", dict(input="x", instructions="y" * 5000, text=dict(a="z" * 5000), max_output_tokens=0)) >= .01)
check("an answer without a stated maximum is counted at the longest", F.highest("llm", dict(input="x")) >= .64)

# 3. Cut off from OpenAI
lost, fine = dict(endpoint="llm", status="failed", error_type="APIConnectionError"), dict(endpoint="llm", status="ok")
gone, told = dict(answered=False, outcome="technical", action="execution_failed"), dict(answered=True, outcome="answered", action="return_answer")
check("cut off without an answer: asked again, and an error after the third time", [F.broken([fine, lost], gone, n) for n in (1, 2, 3)] == ["again", "again", "error"])
check("a finished answer counts, also if the last call failed", F.broken([fine, lost], told, 1) == "" and F.broken([fine, lost], dict(told, outcome="partial"), 1) == "")
check("a finished \"not in the PDFs\" counts too", F.broken([fine, lost], dict(answered=False, outcome="not_found", action="clarification_response"), 1) == "")
check("a question back that only came because the line was dead is no answer", F.broken([lost], dict(answered=False, outcome="question", action="clarification_response"), 1) == "again")
check("a failed call that worked the second time is no break", F.broken([lost, fine], gone | dict(action="clarification_response"), 1) == "")
check("a fault of the app is no break", F.broken([fine, dict(lost, error_type="ValueError")], gone, 1) == "")

# 4. Reading: code never decides alone
say = lambda n, look, words=True, error=False, group="figure": dict(id=f"F{n:03}", group=group, verdict="ERROR" if error else "", answered=words, claims=[dict(claim="x", citations=[])] if words else [], look=[look, []], figure=True, elsewhere=n % 2 == 0, page_right=None, found=None if n % 3 else n < 30, seconds=1.0)
key = [dict(id=f"F{n:03}", points=[]) for n in range(1, 71)]
mark, one = (lambda v, **k: dict(dict(verdict=v, reason="read", points=[]), **k)), lambda look, marks=None, decided=None, **k: F.settle([say(1, look, **k)], key, {"F001": marks} if marks else {}, {"F001": decided} if decided else {})
check("right for the code, but not read: no verdict", one("RIGHT")[0] == [] and "not read yet" in one("RIGHT")[1][0])
check("reader and code agree: settled", one("RIGHT", mark("RIGHT"))[0][0]["verdict"] == "RIGHT" and one("NOT_RIGHT", mark("WRONG"))[0][0]["verdict"] == "WRONG")
check("the code says right, the reader says wrong: only the owner can settle it", one("RIGHT", mark("WRONG"))[0] == [] and one("RIGHT", mark("WRONG"), mark("WRONG"))[0][0]["verdict"] == "WRONG")
check("the reader says right, the code does not: also the owner, and it is listed", one("NOT_RIGHT", mark("RIGHT"))[0] == [] and len(one("NOT_RIGHT", mark("RIGHT"), mark("RIGHT"))[2]) == 1)
check("where the code is not sure, the reader decides", one("UNSURE", mark("RIGHT"))[0][0]["verdict"] == "RIGHT")
check("a mark without a reason does not count", one("RIGHT", dict(verdict="RIGHT", reason=""))[0] == [])
check("a message or an error without a mark: no verdict", all(one(look, words=False, error=e)[0] == [] for look, e in (("RIGHT", False), ("NOT_RIGHT", False), ("NOT_RIGHT", True))))
check("a refusal and an error count when the reader agrees", one("RIGHT", mark("RIGHT"), words=False)[0][0]["verdict"] == "RIGHT" and one("NOT_RIGHT", mark("ERROR"), words=False, error=True)[0][0]["verdict"] == "ERROR")
check("an error of the app that the reader calls something else, or the other way round: the owner decides", all(one("NOT_RIGHT", mark(v), words=False, error=e)[0] == [] and one("NOT_RIGHT", mark(v), mark("SILENT"), words=False, error=e)[0][0]["verdict"] == "SILENT" for v, e in (("SILENT", True), ("ERROR", False))))
check("a decision where nobody disagrees, and a mark for a question that does not exist, are reported", one("RIGHT", mark("RIGHT"), mark("WRONG"))[0] == [] and any("no such question" in m for m in F.settle([say(1, "RIGHT")], key, {"F001": mark("RIGHT"), "F099": mark("RIGHT")}, {})[1]))
key[0]["points"] = [dict(text="a"), dict(text="b")]
check("right needs every point of the key", one("RIGHT", mark("RIGHT", points=[True, False]))[0] == [] and one("RIGHT", mark("RIGHT", points=[True, True]))[0][0]["points"] == [True, True])
key[0]["points"] = [dict(text=t) for t in "abcd"]
half, full = [True, True, False, False], [True] * 4
x = one("RIGHT", mark("PART", points=half), mark("RIGHT", points=full))
check("the owner's points count together with the owner's verdict", x[0][0]["verdict"] == "RIGHT" and x[0][0]["points"] == full and x[2][0]["reader_points"] == half and x[2][0]["owner_points"] == full)
check("the owner can also take points away", one("NOT_RIGHT", mark("RIGHT", points=full), mark("PART", points=half))[0][0]["points"] == half)
for name, d in (("no points", dict(verdict="RIGHT", reason="read")), ("RIGHT without all points", mark("RIGHT", points=half)), ("too few points", mark("PART", points=[True])), ("PART with all points", mark("PART", points=full)), ("PART without a point", mark("PART", points=[False] * 4)),
                ("SILENT with a point", mark("SILENT", points=half)), ("points that are not true or false", mark("RIGHT", points=[1, 1, 1, 1]))):
    x = one("RIGHT", mark("PART", points=half), d)
    check(f"refused, decision of the owner: {name}", x[0] == [] and "owner" in x[1][0])
    check(f"refused, mark of the reader: {name}", one("NOT_RIGHT", d)[0] == [])
key[0]["facts"] = [1]
check("with facts in the key, PART may have all points: the figure can be what is missing", one("NOT_RIGHT", mark("PART", points=full))[0][0]["points"] == full)
del key[0]["facts"]

# 5. The score
row = lambda n, verdict: dict(say(n, "RIGHT", words=verdict not in ("SILENT", "ERROR")), verdict=verdict, points=[])
rows = [row(n, "RIGHT" if n <= 40 else "PART" if n <= 45 else "WRONG" if n <= 48 else "SILENT" if n <= 60 else "ERROR") for n in range(1, 71)]
x = F.result(rows, dict(paid=dict(reading=.5, answers=.7, judge=.3), limit=3.0, more=[dict(dollars=.5)]))
check("the main score is out of 70, with errors inside", x["score"] == dict(right=40, of=70))
check("the second score is out of the questions with an answer", x["answered"] == dict(right=40, of=48))
check("figures: right, partly, wrong and no answer add up", x["figures"] == dict(questions=70, right=40, partly=5, wrong=3, no_answer=22))
check("open PDF and other PDF add up", x["proof_in_open_pdf"]["questions"] + x["proof_in_other_pdf"]["questions"] == 70)
check("the search is scored only where it was used", x["search"] == dict(right_page_found=9, of=23))
check("all money is in one sum", x["dollars"]["all"] == 1.5 and x["dollars"]["limit"] == 3.5)
for name, some in (("69 answers", rows[:69]), ("one answer twice", rows[:69] + rows[:1]), ("an answer without a verdict", rows[:69] + [dict(rows[69], verdict="")])):
    try:
        F.result(some)
        check(f"no score from {name}", False)
    except ValueError:
        check(f"no score from {name}", True)
y = copy.deepcopy(rows)
y[0].update(group="long_list", points=[True, True, False, True], figure=False)
check("a list shows how many points were found", F.result(y)["lists"] == dict(points_found=3, points=4, complete=0, of=1))

# 6. A whole finished run, on the disk: 70 messages without a checked sentence, and changes after the freeze
import contextlib, io, shutil
home, said = Path(tempfile.mkdtemp()), "There is no annual report in this chat yet."
real = F.HERE, F.RESULTS, F.state
F.HERE, F.RESULTS = home, home / "results"
F.state = lambda: dict(application="a", questions=F.digest(F.load("final_questions.json")))
def quietly(f):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        try:
            return f(), out.getvalue()
        except SystemExit as e:
            return "refused", str(e)
def write(name, thing): (home / name).write_text(json.dumps(thing, ensure_ascii=False), encoding="utf-8")
def finished_run():
    shutil.rmtree(home); (home / "results").mkdir(parents=True)
    qs = [dict(id=x["id"], group=x["group"], open=x["open"], question=x["question"], proof=[], points=x.get("points") or [], facts=x.get("facts") or [], why="searched") for x in made()]
    write("final_questions.json", qs); write("final_lock.json", F.state())
    rs = [dict(F.nothing(dict(x, route="research"), said), answer=said, verdict="", outcome="question", action="clarification_response", elsewhere=False, figure=False, found=None, look=list(G.first_look(x, [], said, "question"))) for x in qs]
    rs[1].update(verdict="ERROR", message="Something went wrong.", answer="Something went wrong.")
    write("results/final_run.json", dict(lock=F.state(), finished="now", answers=F.digest(rs), questions=rs, breaks=[], not_uploaded={}, not_summarised=[]))
    return qs, rs
try:
    qs, rs = finished_run()
    (_, out), text = quietly(F.sheet), (F.RESULTS / "final_sheet.md").read_text(encoding="utf-8") if (F.RESULTS / "final_sheet.md").is_file() else ""
    check("the sheet holds all 70 responses, also messages and errors", sum(f"## {x['id']} (" in text for x in qs) == 70 and text.count(said) == 69 and "Something went wrong." in text)
    check("the sheet does not show what the code thinks", not any(w in text for w in ("NOT_RIGHT", "UNSURE", "clarification", "read if it answers")))
    x, out = quietly(F.report)
    check("70 messages and no reading: no score", x is None and "70 things are open" in out)
    none = lambda v, x: dict(verdict=v, reason="read", points=[False] * len(x["points"]))
    write("final_marks.json", {x["id"]: none("ERROR" if x["id"] == "F002" else "SILENT", x) for x in qs})
    x, out = quietly(F.report)
    check("\"There is no annual report in this chat yet\" earns nothing when the reader says so", isinstance(x, dict) and x["score"] == dict(right=0, of=70) and x["refusals"]["right"] == 0 and x["answered"]["of"] == 0)
    for name, change in (("a frozen question", lambda: write("final_questions.json", [dict(qs[0], question="another one?"), *qs[1:]])), ("the key", lambda: write("final_questions.json", [dict(qs[0], facts=[]), *qs[1:]])),
                         ("a question and the lock together", lambda: (write("final_questions.json", [dict(qs[0], facts=[]), *qs[1:]]), write("final_lock.json", F.state()))),
                         ("a saved answer", lambda: write("results/final_run.json", json.loads((F.RESULTS / "final_run.json").read_text(encoding="utf-8")) | dict(questions=[dict(rs[0], answer="Revenue was ₹1 crore."), *rs[1:]]))), ("the run belongs to another freeze", lambda: write("final_lock.json", dict(F.state(), when="later")))):
        marks = {x["id"]: none("ERROR" if x["id"] == "F002" else "SILENT", x) for x in qs}
        finished_run(); write("final_marks.json", marks); change()
        check(f"changed after the freeze, {name}: sheet, report and judge refuse", [quietly(f)[0] for f in (F.sheet, F.report, lambda: F.judge(object(), lambda *_: "no"))] == ["refused"] * 3 and not (F.RESULTS / "final_sheet.md").is_file() and not (home / "final_result.json").is_file())
finally:
    F.HERE, F.RESULTS, F.state = real
    shutil.rmtree(home, ignore_errors=True)
r1 = dict(say(1, "RIGHT", words=False), points=[])
check("a message that holds the right figure counts as an answer, a refusal does not", F.gave(dict(r1, verdict="RIGHT")) and not F.gave(dict(r1, verdict="SILENT")) and not F.gave(dict(r1, verdict="RIGHT", group="not_there")))

print("\nALL GOOD" if not bad else f"\nFAILED: {len(bad)}")
sys.exit(bool(bad))
