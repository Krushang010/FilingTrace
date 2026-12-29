"""Results that are only a picture: the model copies the table, then every number is checked twice.

In:  a scanned PDF
Out: numbers that add up AND that a second reader saw too

Totals alone are not enough: 36.60 + 29.99 = 66.59 fits, although the page prints 30.45 and 67.05. A model that misreads one
number can misread the total to match. So a second reader must agree: the machine text under the picture, or a second copy.
The same goes for what gives a number its meaning: the period of its column, consolidated or standalone, crore or million.
"""
import base64
import re
from collections import Counter
from difflib import SequenceMatcher

import pymupdf

from reading.annual_report import cut
from reading.page_facts import column_dates, columns_right, printed_basis, printed_unit
from reading.pdf_reader import is_photo_results
from reading.pdf_text import cell_value
from shared.text_tools import period_index, signed
from summaries.prompts import PICTURE

RESULT_LINES = [("other_income", r"other income"), ("total_income", r"total (?:income|revenue)"), ("revenue", r"(?:total )?(?:revenue|income|sales).{0,8}from operations?"), ("total_expenses", r"total expenses"),
         ("share", r"share of .{0,30}(?:profit|loss).{0,40}(?:joint|associate|investee|equity.accounted)"), ("before_items", r"profit.{0,10}before .{0,30}exceptional"), ("before_share", r"profit.{0,10}before (?:(?!after).){0,40}?share (?:of|in)\b"), ("pbt", r"profit.{0,10}before tax"),
         ("current_tax", r"current tax"), ("deferred_tax", r"deferred tax"), ("tax", r"total tax|tax expenses? ?\(?[ivx]*\)?$"), ("pat", r"(?:net )?profit.{0,10}(?:for the (?:period|quarter|year)|after tax)"),
         ("finance", r"finance costs?"), ("depreciation", r"depreciation"), ("eps", r"basic")]
PROVEN = ("sum", "near", "seen")
TRUST = .8                                           # share of the copied numbers that the machine text must have too
LONG = 40                                            # a filing of 195 pages has the results in front, then the full accounts
SECOND = " This is a second, independent copy. Read every digit slowly, column by column."


def pictures(data, pages, dpi=165):
    """Each page as one or two sharp JPEGs, without the white border. Two, so that small digits are not shrunk."""
    out = []
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        for n in pages:
            page = pdf[n - 1]
            words = [w for w in page.get_text("words") if w[4].strip()]
            box = page.rect
            if words:
                box = pymupdf.Rect(page.rect.x0, max(page.rect.y0, min(w[1] for w in words) - 8), page.rect.x1, min(page.rect.y1, max(w[3] for w in words) + 8))
            half = box.y0 + box.height * .53
            for part in [box] if box.height < box.width * .75 else [pymupdf.Rect(box.x0, box.y0, box.x1, half), pymupdf.Rect(box.x0, half - box.height * .05, box.x1, box.y1)]:
                out.append(base64.b64encode(page.get_pixmap(dpi=dpi, clip=part, colorspace=pymupdf.csGRAY).tobytes("jpeg", jpg_quality=88)).decode())
    return out


def needs_pictures(data):
    """Is this a scanned results PDF? Then more calls must be approved before it starts."""
    try:
        return is_photo_results(data)
    except Exception:
        return False


def line_name(label):
    text = re.sub(r"^\W*(?:\(?[ivxlIVXL\d]{1,5}\)|[IVX]+\b|[a-z]\)|\d{1,2}\.(?=\s))\W*", "", str(label)).strip()
    if re.search(r"comprehensive|relating to|adjustment", text, re.I):
        return None
    return next((k for k, rx in RESULT_LINES if re.match(rx, text, re.I)), None)


SHEET_LINES = dict(
    results=("revenue from operations", "other income", "total income", "cost of materials consumed", "employee benefits expenses", "finance costs", "depreciation and amortisation expenses", "total expenses",
             "profit before tax", "current tax", "deferred tax", "total tax expenses", "profit for the period"),
    balance_sheet=("total non current assets", "total current assets", "total assets", "inventories", "trade receivables", "cash and cash equivalents", "total equity", "borrowings", "total non current liabilities", "total current liabilities"),
    cash_flow=("cash flow from operating activities", "net cash generated from operating activities", "cash flow from investing activities", "cash flow from financing activities", "net cash used in investing activities"))
LOOKS_LIKE = str.maketrans("01345678|!$", "oieasgtbiis")


def almost(line, phrase):
    """Is this the phrase, with letters misread by the scanner? "Re.venur rrorn op,m1ttons" is "revenue from operations"."""
    a, b = re.sub(r"[^a-z]", "", line.lower().translate(LOOKS_LIKE)), phrase.replace(" ", "")
    return any(len(a) > n + 3 and SequenceMatcher(None, a[n:n + len(b)], b, False).ratio() >= .7 for n in (0, 1, 2))


def kind_of_page(text):
    """Which statement is on this page? The hidden text of a scan can be so bad that no word is right, so several lines must almost fit."""
    if re.search(r"revenue from operations", text, re.I) and re.search(r"total (?:expenses|income)", text, re.I):
        return "results"
    for kind, rx in (("balance_sheet", r"total (?:current|non.?current) (?:assets|liabilities)"), ("cash_flow", r"operating activities"), ("notes", r"notes? to the .{0,60}resu"), ("segments", r"segment (?:revenue|result|assets)")):
        if re.search(rx, text, re.I):
            return kind
    if len(re.findall(r"\d[\d,]*\.\d\d\b", text)) < 15:
        return ""
    names = [re.split(r" \| ", l)[0] for l in text.split("\n")]
    score = {kind: sum(any(almost(l, x) for l in names) for x in lines) for kind, lines in SHEET_LINES.items()}
    best = max(score, key=score.get)
    return best if score[best] >= (5 if best == "results" else 3) else ""


def is_group(text):
    """Does the heading say "consolidated", also when it was misread as "Consotfdatod"?"""
    return bool(re.search(r"conso\w{2,5}dated", text[:900], re.I)) or any(SequenceMatcher(None, w.lower().translate(LOOKS_LIKE), "consolidated", False).ratio() >= .7 for w in re.findall(r"\S{9,15}", text[:900]))


def words_of(label):
    return re.sub(r"[^a-z]", "", str(label).lower().translate(LOOKS_LIKE))


def printed_rows(sheet, hidden_text):
    """{row: the numbers of the same line in the machine text}. Only if exactly one line fits best and it has one number for each column."""
    lines, out, number = [], {}, r"^\W*(?:\d{1,2}|[ivx]{1,4}|[a-z])[.)]?\s"
    name = lambda l: words_of(re.sub(number, "", l, flags=re.I))
    for l in hidden_text.split("\n"):
        cells = [c.strip() for c in l.split(" | ")]
        n = len(cells)
        while n and cell_value(cells[n - 1]) is not None:
            n -= 1
        if n and len(cells) - n == len(sheet["columns"]) and name(" ".join(cells[:n])):
            lines.append((name(" ".join(cells[:n])), cells[n:]))
    for i, r in enumerate(sheet["rows"]):
        fit = sorted(((SequenceMatcher(None, l, name(r[0]), False).ratio(), n) for n, (l, _) in enumerate(lines)), reverse=True) if name(r[0]) else []
        if fit and fit[0][0] >= .85 and (len(fit) < 2 or fit[1][0] < fit[0][0]):
            out[i] = lines[fit[0][1]][1]
    return out


def number_stream(text):
    """Every number and every lone dash of the machine text, in reading order."""
    return [cell_value(t) for t in re.findall(r"\(?-?\d[\d,]*(?:\.\d+)?\)?|(?<!\S)[-\u2013\u2014](?!\S)", text) if cell_value(t) is not None]


def meaning(x, text, dates, others=()):
    """Period, basis and unit of a copied page against the page itself. True, False, or None if the page does not say it readably."""
    revenue = next((r[1:] for r in x["rows"] if line_name(r[0]) == "revenue" and any(cell_value(v) for v in r[1:])), None) if x["kind"] == "results" else None
    basis, unit = printed_basis(text, is_group, others), printed_unit(text)
    if basis is None and x["kind"] != "results" and is_group(text):
        basis = "consolidated"
    columns = columns_right(x["columns"], dates, [cell_value(v) for v in revenue] if revenue else None)
    halves = sum(" + " in f and " = H1 " in f for f in check_sheet(dict(x, second=set()), text)[1]) if x["kind"] == "results" else 0
    if halves >= max(3, len(x["rows"]) / 2):         # Q1 + Q2 is H1 in no line: two labels are swapped
        columns = False
    return dict(columns=columns, basis=None if basis is None else x["basis"] == basis, unit=None if unit is None else x["unit"] == unit)


def text_agrees(sheet, hidden_text):
    """How much of the copy is also in the machine text under the picture? 0.0 to 1.0. Below TRUST that text is too bad to be a second reader."""
    known = {round(abs(x), 2) for x in signed(hidden_text)}
    cells = [cell_value(x) for r in sheet["rows"] for x in r[1:] if len(re.sub(r"\D", "", x)) > 2]
    cells = [x for x in cells if x is not None]
    return sum(round(abs(x), 2) in known for x in cells) / len(cells) if len(cells) >= 10 else 0.0


def check_sheet(sheet, hidden_text):
    """Is every number right? -> {(row, column): "sum" | "near" | "text" | ""}, and the sums that fail.
    "sum": a second reader saw the same number and the printed totals fit. "near": the same within rounding. "seen": two readers saw it in this very place, but one of its printed totals does not fit. "text": no total uses it, two readers saw it.
    A sheet without a second reader yet (no "second", bad machine text) is only judged by its totals: good for choosing a copy, not for showing it."""
    rows, n = sheet["rows"], len(sheet["columns"])
    v = [[cell_value(x) if x not in ("", "?") else None for x in r[1:]] for r in rows]
    where, size = {}, max((abs(x) for r in v for x in r if x is not None), default=0)
    for i, r in enumerate(rows):
        k = line_name(r[0])
        if k and (k not in where or k == "pbt" and not {"current_tax", "deferred_tax", "tax", "pat"} & set(where)) and any(x is not None for x in v[i]):
            where[k] = i                             # two lines called "profit before tax": the last one before the tax is the final one
    tenth = .011 if any("." in x for r in rows for x in r[1:] if not re.search(r"per share|basic|diluted", r[0], re.I)) and size < 1e5 else 1.01
    good, near, doubt, failed = set(), set(), set(), []

    def test(name, col, plus, total, minus=()):
        """plus rows added together, less the minus rows, must be the total. A small difference is rounding in the document."""
        ids = [*plus, *minus, total]
        if None in ids or any(v[i][col] is None for i in ids):
            return
        gap = abs(sum(v[i][col] for i in plus) - sum(v[i][col] for i in minus) - v[total][col])
        if gap < tenth * .02:
            good.update((i, col) for i in ids)
        elif gap <= tenth * max(1, len(ids) / 3):
            near.update((i, col) for i in ids)
        else:
            doubt.update((i, col) for i in ids)
            failed.append(f"{sheet['columns'][col]}: {name}")
    g = where.get
    if sheet["kind"] == "results":
        for c in range(n):
            test("revenue + other income = total income", c, [g("revenue"), g("other_income")], g("total_income"))
            if g("total_income") is not None and g("total_expenses") is not None:
                inside = [i for i in range(g("total_income") + 1, g("total_expenses")) if any(x is not None for x in v[i])]
                if inside:
                    test("the expenses add up", c, inside, g("total_expenses"))
            top = g("before_items") if g("before_items") is not None else g("pbt")
            test("income - expenses = profit before tax", c, [g("total_income")] + ([g("share")] if g("share") is not None and top is not None and g("share") < top else []), top, [g("total_expenses")])
            late = g("before_items") is not None and g("before_share") is not None and g("before_items") < g("before_share")      # one-time items first, then the share of associates
            after_items = g("before_share") if late else g("pbt")
            if g("before_items") is not None and after_items is not None:
                items = [i for i in range(g("before_items") + 1, after_items) if any(x is not None for x in v[i])]
                if items and all(v[i][c] is not None for i in items):
                    test("exceptional items", c, [g("before_items")], after_items, items) if abs(v[g("before_items")][c] or 0) >= abs(v[after_items][c] or 0) else test("exceptional items", c, [g("before_items"), *items], after_items)
            if g("before_share") is not None and g("share") is not None and g("pbt") is not None and g("before_share") < g("share") < g("pbt"):
                test("profit before the share + share of associates = profit before tax", c, [g("before_share"), g("share")], g("pbt"))
            taxes = [g("current_tax"), g("deferred_tax")]
            if None not in (*taxes, g("tax")) and g("current_tax") < g("deferred_tax") < g("tax"):      # with "tax of earlier years" between them
                taxes = [i for i in range(g("current_tax"), g("tax")) if v[i][c] is not None]
            test("current + deferred tax = total tax", c, taxes, g("tax"))
            if g("before_share") is not None and not late:
                test("income - expenses = profit before the share of associates", c, [g("total_income")], g("before_share"), [g("total_expenses")])
            test("profit before tax - tax = profit after tax", c, [g("pbt")], g("pat"), [g("tax")])
        when = {re.sub(r"\W", "", x).upper(): i for i, x in enumerate(sheet["columns"])}
        for y in {x[-2:] for x in when if re.fullmatch(r"(?:Q[1-4]|H1|9M)FY\d\d", x)}:
            for whole, parts in (("H1", ("Q1", "Q2")), ("9M", ("H1", "Q3"))):
                ids = [when.get(f"{p}FY{y}") for p in (*parts, whole)]
                if None in ids:
                    continue
                a, b, c = ids
                for i, r in enumerate(rows):         # each amount again: Q1 + Q2 = H1
                    if None in (v[i][a], v[i][b], v[i][c]) or re.search(r"per share|basic|diluted|capital|equity|face value", r[0], re.I) and line_name(r[0]) != "revenue":
                        continue
                    gap = abs(v[i][a] + v[i][b] - v[i][c])
                    if gap <= 2 * tenth:
                        (good if gap < tenth * .02 else near).update({(i, a), (i, b), (i, c)})
                    else:
                        doubt.update({(i, a), (i, b), (i, c)})
                        failed.append(f"{r[0][:40]}: {parts[0]} + {parts[1]} = {whole} FY{y}")
    elif sheet["kind"] == "balance_sheet":
        find = lambda rx: next((i for i, r in enumerate(rows) if re.match(r"\W*" + rx, r[0], re.I) and any(x is not None for x in v[i])), None)
        assets, both, equity = find(r"total assets"), find(r"total equity (?:and|&) liabilities"), find(r"total equity\W*$")
        nca, ca, ncl, cl = find(r"total non.?current assets"), find(r"total current assets"), find(r"total non.?current liabilities"), find(r"total current liabilities")
        for c in range(n):
            test("assets = equity and liabilities", c, [assets], both)
            test("non-current + current assets = total assets", c, [nca, ca], assets)
            test("equity + liabilities = total", c, [equity, ncl, cl], both)
            for first, last in ((0, nca), (nca, ca), (assets, equity), (equity, ncl), (ncl, cl)):
                if first is not None and last is not None:
                    start = first if first == 0 else first + 1
                    inside = [i for i in range(start, last) if v[i][c] is not None and not re.match(r"\W*total (?:liabilities|assets|equity)\W*$", rows[i][0], re.I)]
                    if inside:
                        test(f"the lines add up to {rows[last][0].lower()[:40]}", c, inside, last)
    elif sheet["kind"] == "cash_flow":
        numeric = [i for i in range(len(rows)) if any(x is not None for x in v[i])]
        stops = [i for i in numeric if re.match(r"\W*(?:operating profit before|cash (?:generated|flow)s? (?:from|before)|net cash)", rows[i][0], re.I)]
        change = next((i for i in numeric if re.match(r"\W*net (?:increase|decrease|\(decrease|change)", rows[i][0], re.I)), None)
        begin, end = (next((i for i in numeric if re.search(r"cash.*\b" + w, rows[i][0], re.I) and i != change), None) for w in ("beginning|cash.*opening", "end\\b|cash.*closing"))
        for c in range(n):
            last = None
            for t in stops:
                inside = [i for i in numeric if (last is None or i > last) and i < t and v[i][c] is not None]
                if last is not None and not re.match(r"\W*net cash", rows[last][0], re.I):
                    inside = [last] + inside
                if inside:
                    test(f"the lines add up to {rows[t][0].lower()[:40]}", c, inside, t)
                last = t
            nets = [i for i in stops if re.match(r"\W*net cash", rows[i][0], re.I)]
            if len(nets) == 3 and change is not None:
                test("operating + investing + financing", c, nets, change)
            if None not in (change, begin, end):
                test("opening cash + change = closing cash", c, [change, begin], end)
    if sheet["kind"] == "results" and "pat" in where:
        find = lambda rx: next((i for i, r in enumerate(rows) if i > where["pat"] and re.search(rx, r[0], re.I) and any(x is not None for x in v[i])), None)
        oci, tci = find(r"other comprehensive (?:income|loss).{0,40}(?:for the|net of tax)"), find(r"total comprehensive")
        for c in range(n):
            inside = [i for i in range(where["pat"] + 1, oci or 0) if any(x is not None for x in v[i])]
            if inside:
                test("the lines add up to other comprehensive income", c, inside, oci)
            test("profit + other comprehensive income = total", c, [where["pat"], oci], tci)
        face = find(r"face value")
        for i, r in enumerate(rows):                 # the face value stands in the heading of the profit per share again
            m = re.search(r"(?:of|value)\W+(?:Rs\.?|₹|INR)\s*(\d+)", r[0], re.I)
            if face is not None and m and i != face:
                good.update((face, c) for c in range(n) if v[face][c] == float(m[1]))
        dil = find(r"\bdiluted\b")
        if dil is not None and "eps" in where and dil != where["eps"]:
            ratio = {c: v[where["pat"]][c] / v[dil][c] for c in range(n) if v[where["pat"]][c] and v[dil][c]}
            usual = sorted(ratio.values())[len(ratio) // 2] if ratio else 0
            good.update((dil, c) for c, x in ratio.items() if len(ratio) > 2 and abs(x / usual - 1) < .006 and (where["pat"], c) in good)
    if sheet["kind"] == "cash_flow":
        hand, bank = (next((i for i, r in enumerate(rows) if re.match(r"\W*" + w, r[0], re.I) and any(x is not None for x in v[i])), None) for w in ("cash on hand", "balances? with banks?"))
        for c in range(n):
            if None not in (hand, bank, end):
                test("cash on hand + bank = closing cash", c, [hand, bank], end)
    if sheet["kind"] == "results" and "pat" in where and "eps" in where:      # profit per share must be the same number of shares in every column
        share = {c: v[where["pat"]][c] / v[where["eps"]][c] for c in range(n) if v[where["pat"]][c] and v[where["eps"]][c]}
        usual = sorted(share.values())[len(share) // 2] if share else 0
        doubt.update((where["eps"], c) for c, x in share.items() if abs(x / usual - 1) >= .006)
        good.update((where["eps"], c) for c, x in share.items() if len(share) > 2 and abs(x / usual - 1) < .006 and (where["pat"], c) in good)
    known, second = {round(abs(x), 2) for x in signed(hidden_text)}, sheet.get("second")
    usable = text_agrees(sheet, hidden_text) >= TRUST
    judged = second is not None or usable
    line, stream = (printed_rows(sheet, hidden_text), number_stream(hidden_text)) if usable else ({}, [])
    run = {i for i, r in enumerate(v) if len(r) > 2 and None not in r and i not in line and any(stream[a:a + len(r)] == r for a in range(len(stream) - len(r) + 1))}      # its name is misread, but the whole row stands there in this order

    def seen(i, c, x):
        """Did the second reader see this number in this very place? The same number somewhere else on the page proves nothing."""
        if not judged:
            return round(abs(x), 2) in known
        return usable and (cell_value(line[i][c]) == x if i in line else i in run) or (i, c) in (second or ())
    twice = {(i, c) for i, r in enumerate(v) for c, x in enumerate(r) if x is not None and seen(i, c, x)}
    state = {}
    for i, r in enumerate(v):
        for c, x in enumerate(r):
            if x is None or rows[i][1 + c] in ("-", "\u2013", "\u2014"):
                continue
            k, fits = (i, c), "sum" if (i, c) in good else "near" if (i, c) in near else ""
            digits = len(re.sub(r"\D", "", rows[i][1 + c]))
            if not judged:
                state[k] = fits or ("text" if k in twice and k not in doubt and digits > 1 else "")
            elif k not in twice:
                state[k] = ""                        # also if the totals fit: 40.64 - 10.51 is 30.13, but the page prints 30.12, rounded by the company
            elif k in doubt and i != where.get("eps"):      # one total fits, another does not: only its own printed line can say who is right, never a second copy by the same model
                state[k] = "seen" if fits and i in line and cell_value(line[i][c]) == x else ""
            else:
                state[k] = fits or ("text" if digits > 1 and (i != where.get("eps") or i in line or second is not None) else "")
    return state, failed, where


def prose(text):
    """The share of everyday English words. A letter has many, a table of numbers has few."""
    words = re.findall(r"[A-Za-z]+", text)
    return len(re.findall(r"\b(?:the|and|of|to|in|for|with|is|on|that|by|as|at|are|our|has|have|been|which|this)\b", text, re.I)) / max(40, len(words))


def clean_sheet(x, allowed):
    """The model's copy of one page in a safe shape, or None."""
    cols, rows = x.get("columns"), x.get("rows")
    if x.get("page") not in allowed or not isinstance(cols, list) or not isinstance(rows, list):
        return None
    good = [[str(c if c is not None else "").strip() for c in r] for r in rows if isinstance(r, list) and r and str(r[0]).strip()]
    good = [r + [""] * (len(cols) + 1 - len(r)) for r in good if len(r) <= len(cols) + 1]
    return dict(page=x["page"], kind=x.get("kind") or "other", title=str(x.get("title") or ""), basis=x.get("basis") if x.get("basis") in ("standalone", "consolidated") else "unspecified",
                unit=str(x.get("unit") or ""), columns=[str(c) for c in cols], rows=good, notes=[str(t) for t in x.get("notes") or [] if str(t).strip()])


def take_printed_rows(x, hidden_text):
    """The machine text is good, but some numbers of the copy differ from it. Take its line, unless the totals then fit worse. Free."""
    if text_agrees(x, hidden_text) < TRUST:
        return x
    lines, rows = printed_rows(x, hidden_text), x["rows"]
    differ = [i for i, l in lines.items() if any(re.search(r"\d", a) and cell_value(a) != cell_value(b) or a == "?" for a, b in zip(rows[i][1:], l))]
    mix = lambda taken: dict(x, rows=[[r[0], *lines[i]] if i in taken else r for i, r in enumerate(rows)])
    fails = lambda taken: len(check_sheet(mix(taken), hidden_text)[1])
    taken = set(differ)                              # all at once: profit and tax can both be misread, and one alone would look worse
    for i in differ:                                 # then put back every line in which the machine text itself has the slip
        if fails(taken - {i}) < fails(taken):
            taken -= {i}
    return mix(taken) if fails(taken) <= fails(set()) else x


def agreed(x, y):
    """The cells in which two copies of one page show the same number. Rows are matched by their name, columns by their period."""
    seen, out, place = {}, set(), {re.sub(r"\W", "", c).upper(): n for n, c in enumerate(y["columns"])}
    for r in y["rows"]:
        seen.setdefault(words_of(r[0]), []).append(r)
    count = Counter()
    for i, r in enumerate(x["rows"]):
        k = words_of(r[0])
        other = seen.get(k, [])
        r2 = other[count[k]] if count[k] < len(other) else None
        count[k] += 1
        for c, name in enumerate(x["columns"]) if r2 else ():
            n = place.get(re.sub(r"\W", "", name).upper())
            a, b = cell_value(r[1 + c]), cell_value(r2[1 + n]) if n is not None else None
            if a is not None and a == b:
                out.add((i, c))
    return out


def titled(text):
    """"Statement of unaudited consolidated financial results": the heading of the results table itself, not of the full accounts behind it."""
    return bool(re.search(r"statement\s+of\s.{0,90}?results?\b", text[:1500], re.I | re.S))


def read_pictures(doc, model):
    """A scanned results PDF. The pages with numbers are read from the picture and every number is checked twice, or shown as "?"."""
    raw, pages = doc["texts"], {}
    front = [n for n in raw if n <= LONG or doc["pages"] <= 60]
    printed = [n for n in front if n not in doc["scans"] and titled(raw[n]) and kind_of_page(raw[n]) == "results"]      # only the signed notes are a photo, the tables are text
    with_text = [n for n in front if n not in doc["scans"] and kind_of_page(raw[n]) in ("balance_sheet", "cash_flow")] if printed else []
    for n in sorted({*(n for n in doc["scans"] if n in front), *printed, *with_text}):
        t = raw[n]
        basis, kind = "consolidated" if is_group(t) else "standalone", kind_of_page(t)
        if kind:
            pages[n] = (kind, basis)
    both = {b for k, b in pages.values() if k == "results"} == {"standalone", "consolidated"}
    skip = [n for n, (k, b) in pages.items() if both and b == "standalone" and k in ("balance_sheet", "cash_flow")]      # the group is what counts, the company alone is left to the PDF
    main, rest = [n for n, (k, _) in pages.items() if k == "results"], [n for n, (k, _) in pages.items() if k != "results" and n not in skip]
    unknown = [] if main else [n for n in sorted(doc["scans"], key=lambda n: prose(raw[n])) if n in front and prose(raw[n]) < .03][:4]      # the machine text is so bad that no line is right: look at the pictures
    if not main and not unknown:
        raise ValueError("This PDF is a scan and its results table was not found. Nothing is shown, because the hidden text of a scan often has wrong numbers.")
    shape = lambda want: lambda d: isinstance(d.get("pages"), list) and {x.get("page") for x in d["pages"] if isinstance(x, dict)} >= set(want)

    def read(group, more="", dpi=165):
        text = "These pictures are pages " + ", ".join(map(str, group)) + " of the PDF, in this order. Use these page numbers." + more + f"\nFILE {doc['sha'][:16]}"
        return {x["page"]: x for x in (clean_sheet(x, group) for x in model.ask(PICTURE, text, shape(group), 20000, pictures(doc["data"], group, dpi))["pages"] if isinstance(x, dict)) if x}
    if unknown:
        sheets = read(sorted(unknown))
        main = [n for n, x in sheets.items() if x["kind"] == "results" and x["rows"] and "pat" in check_sheet(x, raw[n])[2]]
        if not main:
            raise ValueError("This PDF is a scan and its results table was not found, neither in its text nor in the pictures of its pages. Nothing is shown. If you have the company's own PDF instead of the photo, add that one.")
        rest = []                                    # those pages were read in the same call
    else:
        sheets = read(main)
    for n in main:                                   # a main figure without proof: read that page once more, and keep the better copy
        def lost(x):
            state, failed, where = check_sheet(x, raw[n])
            return sum(state.get((where[k], c)) not in PROVEN for k in ("revenue", "pbt", "pat") if k in where for c in range(len(x["columns"]))) + 10 * sum(k not in where for k in ("revenue", "pbt", "pat"))
        if n not in sheets or lost(sheets[n]):
            again = read([n], " A first copy had a wrong digit: its totals did not add up. Read every digit slowly.")
            if n in again and (n not in sheets or lost(again[n]) < lost(sheets[n])):
                sheets[n] = again[n]
    sheets.update(read(rest) if rest else {})
    sheets = {n: take_printed_rows(x, raw[n]) for n, x in sheets.items()}

    def open_cells(n, x):
        """Numbers that only one reader has seen, or that the machine text shows differently."""
        with_second, alone = check_sheet(dict(x, second={(i, c) for i, r in enumerate(x["rows"]) for c in range(len(r) - 1)}), raw[n])[0], check_sheet(x, raw[n])[0]
        return text_agrees(x, raw[n]) < TRUST or any(how and not alone[k] for k, how in with_second.items())
    dates = {n: column_dates(doc["data"], n, len(x["columns"])) for n, x in sheets.items() if x["columns"] and x["rows"]}
    says = lambda n, x: meaning(x, raw[n], dates[n], [raw[m] for m in main if m != n])
    open_ = [n for n in sorted(dates) if open_cells(n, sheets[n]) or any(v is not True for v in says(n, sheets[n]).values())]
    plain = lambda x: [re.sub(r"\W", "", c).upper() for c in x["columns"]]
    for group in [g for g in ([n for n in open_ if n in main], [n for n in open_ if n not in main]) if g]:      # a second copy must agree
        copy = read(group, SECOND, 200)
        for n in group:
            a, b = sheets[n], copy.get(n)
            if not b or not b["rows"]:
                sheets[n] = dict(a, second=set())
                continue
            b = take_printed_rows(b, raw[n])
            rank = lambda x: (sum(v is False for v in says(n, x).values()), len(check_sheet(x, raw[n])[1]))
            if rank(b) < rank(a):                    # the page itself and the totals say which copy is the better one
                a, b = b, a
            sheets[n] = dict(a, second=agreed(a, b), same=dict(columns=plain(a) == plain(b), basis=a["basis"] == b["basis"], unit=a["unit"] == b["unit"]))
    refused = {n: [k for k, v in says(n, sheets[n]).items() if v is False or v is None and not (sheets[n].get("same") or {}).get(k)] for n in dates}
    refused = {n: v for n, v in refused.items() if v}
    texts, out, calc = dict(raw), [], []
    equity = {}                                      # "Other equity" of the year is printed again in the balance sheet of the same group
    for n, x in sheets.items():
        if x["kind"] == "balance_sheet":
            row = next((r for r in x["rows"] if re.match(r"\W*other equity", r[0], re.I)), None)
            state = check_sheet(x, raw[n])[0] if row else {}
            equity[x["basis"]] = {row[1 + c] for c in range(len(x["columns"])) if state.get((x["rows"].index(row), c)) in PROVEN} if row else set()
    for n in skip:
        texts[n] = ""
    for n, x in sorted(sheets.items()):
        note = "\n".join(x["notes"])
        if not x["columns"] or not x["rows"]:
            texts[n] = f"{x['title']}\n{note}"
            continue
        state, failed, where = check_sheet(x, raw[n])
        for (i, c), how in state.items():
            if not how and re.match(r"\W*(?:[IVX]+\b\W*)?other equity", x["rows"][i][0], re.I) and x["rows"][i][1 + c] in equity.get(x["basis"], ()):
                state[i, c] = "sum"
        if n in refused:                             # right digits under a wrong heading are wrong numbers
            state = dict.fromkeys(state, "")
        unsure = [k for k, s in state.items() if not s]
        for i, c in unsure:
            x["rows"][i][1 + c] = "?"
        missing = sum(cell == "?" for r in x["rows"] for cell in r[1:])
        lines = [" | ".join(r) if any(r[1:]) else r[0] for r in x["rows"]]
        texts[n] = "\n".join([x["title"], f"{x['basis']}, {x['unit']}", " | ".join(["Particulars", *x["columns"]]), *lines, note])
        proof = Counter(state.values())
        table = dict(title={"results": "Results", "balance_sheet": "Balance sheet", "cash_flow": "Cash flow"}.get(x["kind"], x["title"][:60] or "Numbers") + (f" ({x['basis']})" if x["basis"] != "unspecified" else ""), unit=x["unit"], basis=x["basis"], columns=x["columns"],
                     rows=[dict(label=r[0], values=[y or "-" for y in r[1:]], src=[], pages=[n]) for r in x["rows"] if any(r[1:])],
                     gap=f"{missing} number{'s' if missing > 1 else ''} could not be read safely from the scan and {'are' if missing > 1 else 'is'} shown as ?. Open page {n}." + (" Not confirmed on this page: " + ", ".join(dict(columns="the periods of the columns", basis="consolidated or standalone", unit="crore, lakh or million")[k] for k in refused[n]) + "." if n in refused else "") if missing else "",
                     proof=f"Read from the picture of page {n}. {proof['sum']} numbers fit their totals and were read the same way twice" + (f", {proof['near']} within rounding" if proof["near"] else "") + (f", {proof['text']} more were read the same way twice" if proof["text"] else "") + (f", {proof['seen']} were read the same way twice but one printed total does not fit" if proof["seen"] else "") + ".")
        if not refused.get(n) and None in says(n, x).values() and text_agrees(x, raw[n]) < TRUST:      # nothing on the page itself could confirm it: the reader must know
            poor = f"The scan of page {n} is poor. Digits, periods and unit were read the same way twice from its picture, but nothing else confirms them. Please compare with the page"
            table["proof"] += " " + poor + "."
        else:
            poor = ""
        metrics = [] if n in refused else [dict(m, conflict=poor) for m in sheet_metrics(x, state, where)] if x["kind"] == "results" else []
        out.append(dict(table=table, metrics=metrics, order=(x["kind"] != "results", x["basis"] != "consolidated", n)))
        calc += [(line, n) for line in worked_out(x, state, where)] if x["kind"] == "results" and n not in refused else []
    out.sort(key=lambda x: x["order"])
    use = [n for n in doc["used"] if texts[n].strip()]
    doc = dict(doc, texts=texts, used=use, sheets=out, passages=cut(texts, use, calc), ebitda=[y for n, x in sorted(sheets.items()) if x["kind"] == "results" and x["rows"] and n not in refused for y in made_ebitda(x, *check_sheet(x, raw[n])[::2])])
    for x in out:                                    # each table row and metric points at the passage of its page
        at = [i for i, p in doc["passages"].items() if p["page"] == x["table"]["rows"][0]["pages"][0] and p["side"] == "DOC"] if x["table"]["rows"] else []
        for r in x["table"]["rows"] + x["metrics"]:
            r["src"] = at[:1]
    return doc


def sheet_metrics(x, state, where):
    """Revenue, total income, PBT and PAT for every period, only with proof by a sum. In crore."""
    size, out = {"INR lakh": .01, "INR million": .1, "INR crore": 1}.get(x["unit"]), []
    at = {(c[:2].upper(), period_index(c)): i for i, c in enumerate(x["columns"]) if period_index(c)}
    for k in ("revenue", "total_income", "pbt", "pat", "eps") if size else ():
        if k not in where:
            continue
        row = x["rows"][where[k]]
        value = lambda c: round(cell_value(row[1 + c]) * (1 if k == "eps" else size), 4) if state.get((where[k], c)) in (*PROVEN, *["text"] * (k == "eps")) else None      # EPS is in no total: two readers are enough
        for (kind, when), c in at.items():
            if value(c) is not None:
                old = at.get((kind, when - 4))
                out.append(dict(metric=k, basis=x["basis"], period=x["columns"][c], value=value(c), unit="INR" if k == "eps" else "INR crore", prior=None if old is None else value(old), yoy_pct=None, src=[], pages=[x["page"]],
                                line=f"{x['title']} ({x['unit']}). {row[0]}: " + ", ".join(f"{a} {b}" for a, b in zip(x["columns"], row[1:]) if b)))
    return out


def add_eps(b):
    """Summaries saved before EPS was in the table of numbers: take it from their own proven results rows. Free."""
    have = list(b.get("metrics") or [])
    if b.get("kind") != "results" or any(m["metric"] == "eps" for m in have):
        return have
    for t in b.get("tables") or []:
        row = next((r for r in t["rows"] if re.search(r"\bbasic\b", r["label"], re.I)), None) if re.match(r"Results \(", t["title"]) else None
        at = {(c[:2].upper(), period_index(c)): i for i, c in enumerate(t["columns"]) if period_index(c)}
        value = lambda i: cell_value(row["values"][i]) if i is not None and re.search(r"\d", row["values"][i]) and "?" not in row["values"][i] else None
        for (kind, when), i in at.items() if row else ():
            if value(i) is not None and abs(value(i)) < 5000:
                have.append(dict(metric="eps", basis=t["basis"], period=t["columns"][i], value=value(i), unit="INR", prior=value(at.get((kind, when - 4))), yoy_pct=None, src=[], pages=row["pages"],
                                 line=f"{t['title']}. {row['label']}, in rupees: " + ", ".join(f"{a} {v}" for a, v in zip(t["columns"], row["values"]) if v)))
    return have


def finance_costs(x, state, where, c):
    """Finance costs of one column. Some companies print only a heading, with the interest and the currency loss as lines under it: add those."""
    if "finance" in where:
        return cell_value(x["rows"][where["finance"]][1 + c]) if state.get((where["finance"], c)) in PROVEN else None
    top = next((i for i, r in enumerate(x["rows"]) if line_name(r[0]) == "finance"), None)
    parts = []
    for i in range(top + 1, len(x["rows"])) if top is not None else ():
        if not re.match(r"\W*(?:interest|loss on|(?:net )?(?:foreign )?exchange|other (?:borrowing|finance)|unwinding)", x["rows"][i][0], re.I):
            break
        cell = x["rows"][i][1 + c]
        parts.append(0.0 if cell in ("-", "\u2013", "\u2014", "") else cell_value(cell) if state.get((i, c)) in PROVEN else None)
    return sum(parts) if parts and None not in parts else None


def made_ebitda(x, state, where):
    """Profit before tax and one-time items + finance costs + depreciation, with and without other income. In crore, only from proven numbers."""
    size, out = {"INR lakh": .01, "INR million": .1, "INR crore": 1}.get(x["unit"]), []
    top = "before_items" if "before_items" in where else "pbt"
    for c, name in enumerate(x["columns"]) if size else ():
        v = {k: cell_value(x["rows"][where[k]][1 + c]) if k in where and state.get((where[k], c)) in PROVEN else None for k in (top, "finance", "depreciation", "other_income", "revenue")}
        v["finance"] = finance_costs(x, state, where, c)
        if None not in v.values():
            full = v[top] + v["finance"] + v["depreciation"]
            out.append({"basis": x["basis"], "period": name, "with": round(full * size, 4), "without": round((full - v["other_income"]) * size, 4), "revenue": round(v["revenue"] * size, 4)})
    return out


def worked_out(x, state, where):
    """EBITDA and growth, by code, from proven numbers. Results never print EBITDA."""
    size, cols, out = {"INR lakh": .01, "INR million": .1, "INR crore": 1}.get(x["unit"]), x["columns"], []
    if not size:
        return out

    def get(k, c):
        return cell_value(x["rows"][where[k]][1 + c]) * size if k in where and state.get((where[k], c)) in PROVEN else None
    top = "before_items" if "before_items" in where else "pbt"
    fig = {c: {k: get(k, c) for k in ("revenue", "other_income", top, "finance", "depreciation", "pbt", "pat")} for c in range(len(cols))}
    for c, f in fig.items():
        cost = finance_costs(x, state, where, c)
        f["finance"] = None if cost is None else cost * size
        parts = [f[top], f["finance"], f["depreciation"]]
        f["EBITDA with other income"] = sum(parts) if None not in parts else None
        f["EBITDA without other income"] = sum(parts) - f["other_income"] if None not in parts and f["other_income"] is not None else None
    for a in range(len(cols)):
        for b in range(len(cols)):
            p, q = period_index(cols[a]), period_index(cols[b])
            if not p or not q or cols[a][:1] != cols[b][:1] or not (p - q == 4 or p - q == 1 and cols[a][:1] == "Q"):
                continue
            for k, name in (("revenue", "Revenue"), ("EBITDA with other income",) * 2, ("EBITDA without other income",) * 2, ("pbt", "Profit before tax"), ("pat", "Profit after tax")):
                now, old = fig[a][k], fig[b][k]
                if now is not None and old and old > 0:
                    margin = [100 * fig[c][k] / fig[c]["revenue"] if k.startswith("EBITDA") and fig[c]["revenue"] else None for c in (a, b)]
                    out.append(f"{name} ({x['basis']}): {cols[a]} ₹{now:,.2f} crore, {cols[b]} ₹{old:,.2f} crore, change {(now / old - 1) * 100:+.1f}%" + (f", margin {margin[0]:.1f}% against {margin[1]:.1f}%" if None not in margin else ""))
    return out
