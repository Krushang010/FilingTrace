"""Free check of the rules of 31 December 2026. No model call, no PDF needed.

    .venv\\Scripts\\python evaluation\\safety_test.py

In:  nothing
Out: one line per rule, and "ALL GOOD" or what failed
"""
import re
import sys
from itertools import permutations
from pathlib import Path
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "Application")]

from figures import number_engine as engine                               # noqa: E402
from research.research_answers import only_printed_years, unchanged, unclear_percent                # noqa: E402
from shared.chat_pdfs import not_used                                        # noqa: E402
from shared.text_tools import same_company, settled                          # noqa: E402
from summaries.call_summary import RATING_APPROVED, add_margins, merge_same, result_quality, shown_result      # noqa: E402
from summaries.document_summary import table_metrics                      # noqa: E402
from summaries.promises import counted, counts                               # noqa: E402

bad = []


def check(name, good):
    print(("ok      " if good else "FAILED  ") + name)
    if not good:
        bad.append(name)


# 1. After the check, code may only touch dates
def dates(claim, printed):
    """What the date step makes of a sentence, and whether the guard lets it through."""
    passage = [dict(text=printed, metadata=dict(page=3))]
    shown = only_printed_years(claim, passage, NS(turns=[], pieces=passage), [])
    return shown if unchanged(claim, shown) else claim


for claim, printed in (("In March, 2025 crore was collected.", "In March, 2,025 crore was collected."), ("In May, 2026 units were shipped.", "In May, 2,026 units were shipped."),
                       ("In March 2025 crore was collected.", "Collections in March were Rs. 2025 crore."), ("In May, 2026 was the number of units.", "In May the number was 2,026 units."),
                       ("In June, Rs. 2030 crore was paid.", "In June, Rs. 2,030 crore was paid."), ("In April, 2040 MW ran.", "In April, 2040 MW ran."), ("In March, 2025 of 3000 units were delivered.", "March deliveries: 2025 of 3000 units."),
                       ("In March, 2025 were delivered.", "March deliveries: 2,025 of 3,000 units."), ("In March, 2025 and in April, 2030 were sold.", "Sold: March 2,025, April 2,030."), ("By March, 2025.", "Units by March: 2,025"),
                       *(("In March, 2025 were delivered.", f"March deliveries: {x} units.") for x in ("2,025.00", "2025.00", "2,025.0", "2025.50", "2 025", "2\u00a0025", "2\u2019025", "Rs.2,025", "(2,025)", "2,025.00/-"))):
    check(f"stays whole: {claim}", dates(claim, printed) == claim)
for claim, want in (("It starts on January 19, 2027 with 50 MW.", "It starts on January 19 with 50 MW."), ("The plant opens in March 2028.", "The plant opens in March.")):
    check(f"a year that is not printed still goes: {claim}", dates(claim, "It starts on January 19 with 50 MW. The plant opens in March.") == want)
for a, b in (("In March, 2025 crore was collected.", "In March crore was collected."), ("In May, 2026 units were shipped.", "In May units were shipped."), ("Profit changed by -5%.", "Profit changed by +5%."),
             ("Profit changed by -5%.", "Profit changed by 5%."), ("Profit changed by \u22125%.", "Profit changed by 5%."), ("It paid Rs. 5 crore.", "It paid $5 crore."), ("It paid \u20b95 crore.", "It paid 5 crore."),
             ("Revenue rose 20% and EBITDA 21%.", "Revenue rose 21% and EBITDA 20%."), ("EBITDA rose 21%.", "Profit rose 21%."), ("The margin fell 5%.", "The margin fell 5 percentage points."),
             ("EBITDA was 91.49 crore.", "EBITDA was 9.149 crore."), ("Rs. 5 crore", "Rs. 5 lakh"), ("Cost was 1,250 crore.", "Cost was 1 250 crore."), ("in March 5% growth", "in March 6% growth")):
    check(f"refused: {a} -> {b}", not unchanged(a, b))
check("an added date is allowed", unchanged("Done by the end of the month, 20 MW.", "Done by the end of the month (said on 6 November 2026), 20 MW."))
check("an ISO date may be spelled out", unchanged("Due 2027-01-19 for 5 crore.", "Due 19 January 2027 for 5 crore."))
said = "EBITDA stood at Rs. 91.49 crores as against Rs. 87.98 crores. Though in absolute terms there is an improvement of 5.17%, however in percentage terms there is a dip of 2.38%"
notes = []
unclear_percent("EBITDA declined by 2.38% in percentage terms.", [dict(text=said)], notes)
check("an unclear percent gets a note", len(notes) == 1 and "2.38%" in notes[0])
notes = []
unclear_percent("Sales grew 36.26%.", [dict(text=said)], notes)
check("other percents get no note", not notes)

# 2. Company names
for a, b, want in (("Subros Limited", None, False), (None, None, False), ("", "Limited", False), ("ABC India Limited", "ABC Limited", False), ("ABC Private Limited", "ABC Limited", False),
                   ("Tata Power", "Tata Power Renewable Energy", False), ("The Tata Power Company Limited", "Tata Power", True), ("tatapowercompany", "The Tata Power Company Limited", True),
                   ("NBCC (India) Limited", "nbccindia", True), ("SUBROS LIMITED", "Subros Ltd.", True), ("subroslimited", "Subros Limited", True)):
    check(f"{a} / {b}: {'same' if want else 'not the same'}", same_company(a, b) is want)
pdf = lambda name, company, n: dict(package_sha256=n, research_ready=True, name=name, identified_metadata=dict(company=company))
box = [pdf("a.pdf", "ABC India Limited", "1"), pdf("b.pdf", "ABC Limited", "2"), pdf("c.pdf", None, "3"), pdf("d.pdf", "Other Limited", "4"), pdf("e.pdf", "ABC India Ltd", "5")]
names = {d["package_sha256"]: d["identified_metadata"]["company"] for d in box}
app = NS(evidence=NS(load=lambda chat, p: dict(document=dict(company=names[p]))))
told = not_used(app, "chat", box, "1", "ABC India Limited")
check("PDFs that were left out are named", len(told) == 2 and told[0].startswith("b.pdf") and told[1].startswith("c.pdf"))
check("an open PDF without a company is used alone, and it says so", len(not_used(app, "chat", box, "3", None)) == 1)

# 3. Result rating
row = lambda basis: [dict(metric=m, basis=basis, period="Q2 FY27", value=120, prior=100, unit="INR crore") for m in ("revenue", "pat", "ebitda")]
r = result_quality(row("unspecified"), "Q2 FY27")
check("unknown basis is Not assessed, with its figures", r["label"] == "Not assessed" and "+20.0%" in r["why"])
r = result_quality(row("consolidated"), "Q2 FY27")
check("known basis has no grade until the rules are approved", r["label"] == ("Strong" if RATING_APPROVED else "Not rated") and "+20.0%" in r["why"])
r = shown_result(dict(label="Average", why="Revenue +36.3%, profit +9.6% vs last year (unspecified)"))
check("an old saved Average on an unknown basis is Not assessed", r["label"] == "Not assessed")

of = lambda **k: [dict(metric=m, basis="consolidated", period="Q2 FY27", value=v, prior=100, unit="INR crore") for m, v in k.items()]
why = lambda **k: result_quality(of(**k), "Q2 FY27")["why"]
r = result_quality(of(revenue=120, ebitda=121), "Q2 FY27")
check("EBITDA alone is never shown as profit", r["label"] == "Not assessed" and r["why"].startswith("Revenue +20.0%, EBITDA +21.0% vs"))
check("profit after tax keeps its name", "profit after tax +15.0%" in why(revenue=120, pat=115, pbt=130))
check("profit before tax keeps its name", "profit before tax +30.0%" in why(revenue=120, pbt=130))
check("total income is not called revenue", why(total_income=120, pat=115).startswith("Total income +20.0%") and "Revenue" not in why(total_income=120, pat=115))
old = dict(label="Average", why="Revenue +20.0%, profit +21.0%, EBITDA +21.0% vs last year (consolidated)")
check("an old saved line loses the false profit", "rofit" not in shown_result(old, of(revenue=120, ebitda=121), "Q2 FY27")["why"].split(". ")[0])
check("an old saved line gets the right name", "profit after tax +21.0%" in shown_result(old, of(revenue=120, pat=121, ebitda=121), "Q2 FY27")["why"])


def saved(*rows):
    """Figures as an old summary holds them: metric, basis, value, last year."""
    return [dict(metric=m, basis=b, period="Q2 FY27", value=v, prior=p, unit="INR crore") for m, b, v, p in rows]


def screen(why, *rows):
    return shown_result(dict(label="Average", why=why), saved(*rows), "Q2 FY27")["why"].split(". Shown without")[0]


C, S = "consolidated", "standalone"
line = "Revenue +20.0%, profit +21.0%, EBITDA +21.0% vs last year (consolidated)"
base = (("revenue", C, 120, 100), ("ebitda", C, 121, 100))
gone = "Revenue +20.0%, EBITDA +21.0% vs last year (consolidated). A saved figure is left out"
check("mixed bases: standalone profit gives no name to a consolidated figure", screen(line, *base, ("pat", S, 87, 100)).startswith(gone))
check("same basis but no figure of last year: left out", screen(line, *base, ("pat", C, 87, None)).startswith(gone))
check("same basis but another growth: left out", screen(line, *base, ("pat", C, 87, 100)).startswith(gone))
check("two different values: left out", screen(line, *base, ("pat", C, 121, 100), ("pat", C, 87, 100)).startswith(gone))
check("no saved figures at all: no revenue and no profit is claimed", screen(line).startswith("EBITDA +21.0% vs last year (consolidated). A saved figure is left out"))
check("matching profit after tax gets its name", screen(line, *base, ("pat", C, 121, 100)) == line.replace("profit", "profit after tax"))
check("matching profit before tax gets its name", screen(line, *base, ("pat", C, 87, None), ("pbt", C, 121, 100)) == line.replace("profit", "profit before tax"))
check("saved total income is not called revenue", screen(line, ("total_income", C, 120, 100), ("revenue", S, 150, 100), ("pat", C, 121, 100)).startswith("Total income +20.0%, profit after tax +21.0%"))
check("a negative growth is matched too", "profit after tax -13.0%" in screen("Revenue +20.0%, profit -13.0% vs last year (standalone)", ("revenue", S, 120, 100), ("pat", S, 87, 100)))
quarterly = saved(*base) + [dict(saved(("pat", C, 121, 100))[0], period="H1 FY27")]
check("a half-year profit gives no name to a quarter", shown_result(dict(label="Average", why=line), quarterly, "Q2 FY27")["why"].startswith(gone))

# 3b. Last year's figure given in two ways: the order must never matter
def call_rows(*rows):
    return merge_same([dict(m, yoy_pct=y, src=[n], pages=[n]) for n, (m, y) in enumerate(((saved(r[:4])[0], r[4] if len(r) > 4 else None) for r in rows), 1)])


def orders(*rows):
    """The same rows in every order -> all the different outcomes. There must be one."""
    seen = {}
    for x in permutations(rows):
        m = call_rows(*x)
        add_margins(m)
        r = result_quality(m, "Q2 FY27")
        seen[(r["label"], r["why"], tuple(sorted((k["metric"], str(k["prior"]), k.get("conflict") or "") for k in m)))] = m
    return list(seen.items())


rev, one, two = ("revenue", C, 120, 100), ("pat", C, 121, 100), ("pat", C, 121, 110)
found = orders(rev, one, two)
check("two figures for last year: the same answer in every order", len(found) == 1)
check("two figures for last year: no growth, and it says why", "given as 100 and 110" in found[0][0][1] and not re.search(r"profit after tax [+-]", found[0][0][1]))
check("three figures for last year: the same in every order", len(orders(rev, one, two, ("pat", C, 121, 105))) == 1)
found = orders(rev, (*one, 21.0), (*two, 10.0))
check("spoken rates do not bring the growth back", len(found) == 1 and "+21" not in found[0][0][1] and "+10" not in found[0][0][1])
found = orders(rev, ("pat", C, 121, 46.7), ("pat", C, 121, 46.72))
check("46.7 and 46.72 are one figure, rounded: the longer one counts", len(found) == 1 and "profit after tax +159.0%" in found[0][0][1])
found = orders(rev, ("pat", C, 130, 100), ("ebitda", C, 121, 100), ("ebitda", C, 121, 110))
check("EBITDA in two ways: no margin change is worked out from it", len(found) == 1 and "margin" not in found[0][0][1] and "EBITDA +" not in found[0][0][1])
found = orders(("revenue", C, 120, 100), ("revenue", C, 120, 90), one)
check("revenue in two ways: not used either", len(found) == 1 and "given as 90 and 100" in found[0][0][1] and "Revenue +" not in found[0][0][1])


def before(first):
    """An older saved summary: it noticed both figures, but worked with the first one."""
    return [*saved(rev, ("ebitda", C, 121, first)), dict(saved(("pat", C, 121, first))[0], priors=[100, 110], conflict="Last year's figure is given as 100 and 110")]


for first, x in ((100, "+21.0%"), (110, "+10.0%")):
    r = shown_result(dict(label="Average", why=f"Revenue +20.0%, profit {x}, EBITDA {x} vs last year (consolidated)"), before(first), "Q2 FY27")["why"]
    check(f"old saved summary, {first} came first: the profit growth is left out", "profit" not in r.split(". ")[0] and "left out" in r)
old = [dict(m, priors=[100, 110]) if m["metric"] == "ebitda" else m for m in saved(rev, one, ("ebitda", C, 24, 100))] + [dict(metric="ebitda_margin", basis=C, period="Q2 FY27", value=20.0, prior=18.0, unit="%", calculated=True)]
r = shown_result(dict(label="Average", why="Revenue +20.0%, profit after tax +21.0%, EBITDA margin +2.0 pp vs last year (consolidated)"), old, "Q2 FY27")["why"]
check("old saved summary: a margin built on it is left out too", "margin" not in r.split(". ")[0] and "profit after tax +21.0%" in r)
rows = lambda last: dict(basis=C, unit="INR crore", title="Results", columns=["Q2 FY27", "Q2 FY26"], rows=[dict(label="Profit after tax", values=["121", last], src=[1], pages=[1])])
seen = [next(m for m in table_metrics(x) if m["metric"] == "pat") for x in ([rows("100"), rows("110")], [rows("110"), rows("100")])]
check("two tables of one PDF: the same in both orders, no last year", seen[0]["priors"] == seen[1]["priors"] == [100, 110] and seen[0]["prior"] is seen[1]["prior"] is None)


def asked(question, *facts):
    """The number engine, with one figure from each PDF."""
    facts = [dict(metric="pat", basis=C, period=(q, y), value=v, unit="INR crore", prior=p, prior_ids=["E2"], stated=s, source=src, quarter=("Q2", 27), ids=["E1"], conflict="", special="", filed=filed) for q, y, v, p, s, src, filed in facts]
    out = engine.answer(engine.understand(question, "X Limited"), facts, ("Q2", 27), [("Q2", 27)])
    return out["claims"][0]["claim"], tuple(out["notes"])


ask = "What was the consolidated profit after tax in Q2 FY27?"
call, deck, filing = ("Q2", 27, 121, 100, 21, "call", False), ("Q2", 27, 121, 110, 10, "presentation", False), ("Q2", 27, 121, 110, None, "results PDF", True)
a, b = asked(ask, call, deck), asked(ask, deck, call)
check("two PDFs disagree about last year: the same answer in both upload orders, no growth", a == b and "up" not in a[0] and "100" in str(a[1]) and "110" in str(a[1]))
a, b = asked(ask, call, filing), asked(ask, filing, call)
check("the results PDF settles it", a == b and "10.0%" in a[0])
a, b = asked(ask.replace("27", "26"), call, deck), asked(ask.replace("27", "26"), deck, call)
check("asked for last year itself: both figures are named, in both orders", a == b and "100" in str(a) and "110" in str(a))

# One rule for "is this the same figure?" in summaries, tables and the number engine
for x, y, exact in ((100, 110, None), (46.7, 46.8, None), (46.7, 46.72, 46.72), (47, 46.72, 46.72), (46.65, 46.7, 46.65), (46.72, 46.73, None)):
    ways = [orders(rev, ("pat", C, 121, x), ("pat", C, 121, y))]
    check(f"summary, {x} and {y}: {exact or 'no growth'}", len(ways[0]) == 1 and next(m for m in ways[0][0][1] if m["metric"] == "pat")["prior"] == exact)
    seen = [next(m for m in table_metrics([rows(str(a)), rows(str(b))]) if m["metric"] == "pat") for a, b in ((x, y), (y, x))]
    check(f"tables, {x} and {y}: {exact or 'no growth'}", all(m["prior"] == exact and bool(m.get("conflict")) == (exact is None) for m in seen))
    pdfs = [("Q2", 27, 121, p, None, name, False) for p, name in ((x, "call"), (y, "presentation"))]
    a, b = asked(ask, *pdfs), asked(ask, *pdfs[::-1])
    check(f"two PDFs, {x} and {y}: {exact or 'no growth'}", a == b and (f"up {(121 / exact - 1) * 100:.1f}% from ₹{exact:.2f} crore" in a[0] and not a[1] if exact else "up" not in a[0] and "no growth is shown" in str(a[1])))
    a, b = asked(ask.replace("27", "26"), *pdfs), asked(ask.replace("27", "26"), *pdfs[::-1])
    check(f"last year itself, {x} and {y}: the same in both orders", a == b and (f"{exact:.2f}" in a[0] if exact else "Please check" in str(a[1])))
old = [dict(saved(("pat", C, 121, 46.7))[0], priors=[46.7, 46.72], conflict="The document says 159.1% and 12%. Last year's figure is given as 46.7 and 46.72, so no growth is shown")]
check("an old warning goes when it was only rounding, other warnings stay", settled(old)[0]["prior"] == 46.72 and settled(old)[0]["conflict"] == "The document says 159.1% and 12%")

# 4. Management: counts only
rows = [dict(area="growth", status=s) for s in ("achieved", "achieved", "missed", "delayed", "not_due", "partly", "silent")]
c = counts(rows)
check("every commitment is counted once", sum(c.values()) == len(rows) and c["Achieved"] == 2 and c["Partly done"] == c["Missed or cut"] == c["Delayed"] == c["Pending"] == 1)
check("no grade is left", all(not isinstance(v, str) for _, x in counted(rows) for v in x.values()))

print("\nALL GOOD" if not bad else f"\nFAILED: {len(bad)}")
sys.exit(bool(bad))
