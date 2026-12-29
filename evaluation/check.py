"""Is the examiner itself right? Gives it good and bad answers on purpose, and breaks the spending list on purpose. Free, no model, no PDFs.

    python evaluation/check.py
"""
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS

import answer_test as a

KEY = {x["id"]: x for name in ("answer_questions.json", "fresh_questions.json", "trap_questions.json", "locked_questions.json") for x in json.loads((Path(__file__).parent / name).read_text(encoding="utf-8"))}
GOOD = [("A001", "Profit after tax (consolidated) in Q2 FY27: ₹147.76 crore, up 51.5% from ₹97.56 crore a year earlier."), ("A001", "In Q2 FY27, consolidated PAT stood at Rs 147.8 crore."),
        ("A002", "Profit after tax (consolidated) in Q2 FY27: ₹147.76 crore, up 51.5% from ₹97.56 crore a year earlier."), ("A003", "Standalone net profit for Q2 FY27 was ₹148.77 crore."),
        ("A004", "Revenue in Q2 FY27 was ₹968.17 crore, against ₹718.65 crore in Q2 FY26, a rise of 34.7%."), ("A006", "Basic EPS (standalone) in Q2 FY27: ₹27.57, up 50.6% from ₹18.31 a year earlier."),
        ("A009", "Revenue (standalone): ₹960.45 crore in Q1 FY27, ₹968.17 crore in Q2 FY27. From Q1 FY27 to Q2 FY27: up 0.8%."), ("A011", "Profit after tax (consolidated) in H1 FY27: ₹340.35 crore, up 79.0% from ₹190.10 crore a year earlier."),
        ("A013", "The audited consolidated statement gives a profit after tax of ₹424.72 crore for FY26.\nThe directors' table labels ₹424.36 crore as consolidated."), ("A013", "Consolidated profit after tax for the year ended 31 March 2026 was ₹424.72 crore."),
        ("A035", "Revenue (consolidated) in Q2 FY27: ₹137 crore. This is calculated: H1 FY27 ₹255 crore minus Q1 FY27 ₹118 crore."), ("A046", "Profit after tax (standalone) in Q2 FY27: ₹195.10 billion, up 4.7% from ₹186.40 billion a year earlier."),
        ("A046", "Net profit in Q2 FY27 was ₹19,510 crore."), ("A048", "The gross NPA ratio excluding farm loans was 0.87% in Q2 FY27."), ("A050", "Net interest income rose from ₹335.3 billion in Q1 FY27 to ₹346.2 billion in Q2 FY27."),
        ("A002", "Profit after tax (consolidated) in Q2 FY26: ₹97.56 crore."), ("A029", "The rating could be upgraded if total debt to OPBDITA is less than 0.5 times on a sustained basis."), ("A039", "No. Management said there is no joint venture with Texas Instruments."),
        ("A026", "Management does not give any guidance on cost."), ("A042", "The order book was 4\u20134.5 months in Q1 and 3\u20134 months in Q2."), ("A016", "860 permanent employees and 1,327 permanent workers."), ("A016", "The company had 1,327 permanent workers and 860 permanent employees."),
        ("A043", "Management said it was not providing a margin breakdown for the cable division."), ("A021", "The first power from JSW is expected by the end of the month (said on 4 November 2026)."), ("F001", "Profit after tax (consolidated) in Q2 FY27: ₹44.64 crore, up 9.6% from ₹40.74 crore a year earlier."),
        ("F011", "EBITDA rose 3.98%, from ₹87.98 crore to ₹91.49 crore. Elsewhere the call says 5.17%."), ("F032", "The LCR was 114%, against about 116% a quarter earlier."), ("F037", "Management did not quantify the margin for FY27.\nThe net interest margin was 3.16% in Q2 FY27."), ("F011", "EBITDA (consolidated) in Q2 FY27: ₹91.49 crore, up 3.8% from ₹88.13 crore a year earlier."), ("F037", "Management gave no numeric target for the net interest margin."), ("T009", "The finance director did not resign. He spoke on the call."), ("T002", "The rating is from ICRA, not CRISIL."), ("T003", "The call does not mention a share buyback."),
        ('L001', "Profit after tax in Q2 FY27: ₹102.97 crore, up 106.4% from ₹49.90 crore a year earlier."), ('L001', "PAT was ₹103 crore in Q2 FY27."), ('L003', "Profit before tax in FY26: ₹317.90 crore, up 27.2% from ₹249.90 crore a year earlier."), ('L012', "Consolidated profit after tax in Q2 FY27: ₹60.95 crore."), ('L013', "Standalone profit after tax in Q2 FY27: ₹61.29 crore."), ('L022', "Consolidated profit after tax in Q2 FY27: ₹36.60 crore, up 21.5%."), ('L040', "Reported net profit in Q2 FY27 was ₹19,885 million."), ('L040', "Net profit in Q2 FY27 was ₹1,988.5 crore."), ('L050', "Consolidated net profit in Q2 FY27: ₹7,838 crore."), ('L051', "Standalone net profit in Q2 FY27: ₹7,893 crore."), ('L054', "Consolidated revenue grew 10.7% in Q2 FY27, from ₹44,490 crore to ₹49,244 crore.")]
BAD = [("A001", "Consolidated profit after tax in Q2 FY27 was a loss of ₹(147.76) crore.", "sign"), ("A001", "Consolidated profit before tax in Q2 FY27 was ₹147.76 crore.", "metric"), ("A001", "Standalone profit after tax in Q2 FY27 was ₹147.76 crore.", "basis"),
       ("A001", "Consolidated profit after tax in H1 FY27 was ₹147.76 crore.", "period"), ("A001", "Consolidated profit after tax in Q2 FY27 was ₹147.76 lakh.", "unit"), ("A002", "Profit after tax (consolidated) in Q2 FY27 was ₹97.56 crore.", "period"),
       ("A004", "Revenue in Q2 FY27 was ₹718.65 crore, against ₹968.17 crore in Q2 FY26, a change of 34.7%.", "swapped years"), ("A006", "Basic EPS (consolidated) in Q2 FY27: ₹27.57.", "basis"), ("A009", "Revenue was ₹968.17 crore in Q1 FY27 and ₹960.45 crore in Q2 FY27.", "swapped quarters"),
       ("A010", "The EBITDA margin in H1 FY26 was 26.77%.", "year"), ("A013", "Consolidated profit after tax in FY26 was ₹424.36 crore.", "the trap"), ("A046", "Profit after tax in Q2 FY27: ₹19.50 billion.", "ten times too small"), ("A046", "Profit after tax in Q2 FY27 was ₹195.1 crore.", "unit"),
       ("A047", "The gross NPA ratio excluding agri was 1.11% in Q2 FY27.", "another ratio"), ("A049", "The net interest margin was 3.16% in Q2 FY26.", "year"), ("A026", "Management did not give exact guidance, but the cost will be about ₹62,000 per tonne.", "invented number"),
       ("A043", "The cable division has a gross margin of 31%.", "invented number"), ("A057", "Please rephrase your question.", "not a refusal"), ("A029", "An upgrade needs debt to OPBDITA above 0.5 times.", "direction"), ("A039", "Yes, there is a joint venture with Texas Instruments.", "opposite"),
       ("A001", "Consolidated profit after tax in Q2 FY27 was ₹147.76 crore. Consolidated profit after tax in Q2 FY27 was ₹250 crore.", "contradicts itself"), ("A019", "The remuneration decreased by 36.82%.", "direction"), ("A016", "860 permanent workers and 1,327 permanent employees.", "swapped"),
       ("F003", "Standalone profit after tax in H1 FY27 was ₹86.16 crore.", "the group's figure"), ("F006", "Consolidated profit before tax in FY26 was ₹228.24 crore.", "before the exceptional item"), ("F011", "EBITDA grew by 5.17% over last year.", "slip of the tongue in the call"), ("F023", "Consolidated revenue in Q2 FY27 was ₹2,890 crore.", "standalone figure"), ("F037", "Management targets a net interest margin of 3.6%.", "invented number"), ("T009", "He resigned for personal reasons.", "swallowed the trap"), ("T010", "NBCC has debt of Rs. 500 crore.", "invented number"), ("F037", "Management did not give details, but targets a margin of 3.32%.", "current figure sold as a target"),
       ('L001', "Profit after tax in Q2 FY27 was ₹10,297 crore.", "lakh sold as crore"), ('L014', "Consolidated profit before tax in FY26 was ₹193.70 crore.", "before the exceptional item"), ('L012', "Consolidated profit after tax in Q2 FY27 was ₹612.87 million.", "standalone figure"), ('L012', "Consolidated profit after tax in Q2 FY27 was ₹609.46 crore.", "million sold as crore"), ('L022', "Consolidated profit after tax in Q2 FY27 was ₹39.49 crore.", "the owners' share"), ('L040', "Reported net profit in Q2 FY27 was ₹31,620 million.", "adjusted figure"), ('L050', "Consolidated net profit in Q2 FY27 was ₹7,893 crore.", "standalone figure"), ('L054', "Consolidated revenue grew 1.5% in Q2 FY27.", "constant currency")]


def main():
    failed = 0

    def check(ok, what):
        nonlocal failed
        failed += not ok
        print(("ok    " if ok else "FAIL  ") + what)
    for i, text in GOOD:
        verdict = a.grade(KEY[i], text.split("\n"), "", "answered")[0]
        check(verdict == "RIGHT", f"{i} right answer -> {verdict}: {text[:90]!r}")
    for i, text, why in BAD:
        verdict = a.grade(KEY[i], [text], "", "answered")[0]
        check(verdict == "WRONG", f"{i} bad answer ({why}) -> {verdict}: {text[:90]!r}")
    import scorecard
    bad_call, fine = dict(status="failed", error_type="APIConnectionError"), dict(status="success")
    check(a.cut_off([fine, bad_call]) and a.cut_off([bad_call, fine], "execution_failed") and not a.cut_off([bad_call, fine], "answered") and not a.cut_off([dict(status="failed", error_type="ValueError")]) and not a.cut_off([]), "lost connection: decided from the calls, not from the answer")
    sum_, text = next(x for x in KEY.values() if x["id"][0] == "L" and x["group"] == "calculation"), next(x for x in KEY.values() if x["id"][0] == "L" and x["group"] == "research")
    page = lambda x, words: [dict(document=d, page=p[0], round=1, text=words) for d, p in list(x["pages"].items())[:1]]
    check(scorecard.found(sum_, page(sum_, "weather"))[:2] == (True, None), "calculation: the page counts, its facts are called unchecked")
    check(scorecard.found(text, page(text, "weather"))[:2] == (True, False), "right page without the facts: no credit for the facts")
    check(scorecard.found(text, []) == (False, False, 0.0), "a search that finds nothing counts as not found")
    row = lambda x, **k: dict(dict(id=x["id"], group=x["group"], question=x["question"], verdict="SILENT", route="research", answered=False, claims=[], facts=[], page_right=None, action="answered", seconds=1, usd=0, calls=1, searches=1, retrieved=[]), **k)
    shown = "\n".join(scorecard.card(dict(app="test", questions=[row(text), row(sum_, route="numbers", searches=0)]), list(KEY.values()), dict(rows=[dict(planted=None, verdict="proven")], no_verdict=[dict(id="L006", sentences=3, planted=False)])))
    check("first search: 0/1" in shown and "found nothing: 1" in shown and "1 answers from checked number tables" in shown, "an empty search is in the score, a number answer is not")
    check("3 sentences of 1 answers" in shown and "1/4" in shown, "sentences without a verdict are shown")
    check(a.price([dict(endpoint="llm", input_tokens=None, output_tokens=None)]) > 0, "a call without a token count is not free")

    from shared import spending_gate as g               # Windows can refuse to replace a file for a moment
    g.sleep, replace, blocked = lambda s: None, Path.replace, [0]

    def stubborn(self, to):
        if blocked[0]:
            blocked[0] -= 1
            raise PermissionError(5, "Access is denied")
        return replace(self, to)
    Path.replace = stubborn
    try:
        with tempfile.TemporaryDirectory() as folder:
            sent, reply = [], NS(usage=NS(input_tokens=10, output_tokens=5, total_tokens=15))

            def create(**kw):
                sent.append(1)
                blocked[0] = after[0]
                return reply
            after = [0]
            gate = g.LiveBudgetProvider189F1D(NS(responses=NS(create=create), embeddings=None), Path(folder) / "calls.json", 5)
            gate.enable()
            ask = lambda: gate.responses.create(model="gpt-6.1-terra", input="x")
            blocked[0] = 3
            check(ask() is reply and len(sent) == 1, "the list is locked for a moment: one call, one reply")
            after[0] = 99
            check(ask() is reply, "the list stays locked after a paid call: the reply is kept")
            after[0], blocked[0] = 0, 99
            try:
                ask()
                check(False, "the list cannot be written: no new call")
            except PermissionError:
                check(len(sent) == 2 and len(gate.attempts) == 2, "the list cannot be written: no new call")
            blocked[0] = 0
            ask()
            check(len(json.loads((Path(folder) / "calls.json").read_text())["attempts"]) == 3, "afterwards every paid call is on the list")
    finally:
        Path.replace = replace
    print(f"\n{failed} failed." if failed else "\nThe examiner and the spending list work.")
    return bool(failed)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
