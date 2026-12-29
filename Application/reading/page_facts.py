"""What does the page itself print above a table: which periods, consolidated or standalone, crore or million? By code, from the place of the words.

In:  a page of a results PDF
Out: the facts that give a number its meaning, or None where the page is not readable

A model can copy every digit right and still swap two columns, or write million for crore. Then right digits are a wrong answer.
"""
import re

import pymupdf

from reading.pdf_text import cell_value
from shared.text_tools import MONTHS, month_end, period_index, spoken_date

SHORT = [m[:3] for m in MONTHS]
UNITS = (("INR lakh", r"lakhs?|lacs?"), ("INR crore", r"crores?|crs?"), ("INR million", r"millions?|mn"))


def end_of(label):
    """The month in which a column ends: "Q2 FY27", "H1 FY27", "FY26", "30 Sep 2026" -> (2026, 9)"""
    n = period_index(label)
    if n:
        last = month_end(1999 + (n - 1) // 4, 3 + 3 * ((n - 1) % 4 + 1))
        return last.year, last.month
    day = spoken_date(str(label))
    return (day.year, day.month) if day else None


def month_of(word):
    """"September" and "Sept" are 9. "Marketing" and "Mayor" are nothing."""
    w = word.lower()
    return next((n for n, x in enumerate(MONTHS, 1) if w == x or w == x[:3] or w == "sept" and n == 9), None)


def column_dates(data, n, count):
    """What is printed above each column of numbers: [(year or None, month or None)]. None if the columns cannot be found."""
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        words = [w for w in pdf[n - 1].get_text("words") if w[4].strip()]
    rows = []
    for w in sorted(words, key=lambda w: (w[1] + w[3]) / 2):
        if cell_value(w[4]) is None or not re.search(r"\d[.,]\d", w[4]):      # 192.33 or 1,928, never a year or a day
            continue
        mid = (w[1] + w[3]) / 2
        if rows and abs(rows[-1][0] - mid) < 3.5:
            rows[-1][1].append(w)
        else:
            rows.append((mid, [w]))
    full = [(y, sorted(ws)) for y, ws in rows if len(ws) == count]
    if count < 2 or len(full) < 4:
        return None
    right = [sorted(ws[c][2] for _, ws in full)[len(full) // 2] for c in range(count)]
    wide = [max(ws[c][2] - ws[c][0] for _, ws in full) for c in range(count)]
    centre = [x - w / 2 for x, w in zip(right, wide)]
    gaps = [b - a for a, b in zip(centre, centre[1:])]
    if min(gaps) < 8:
        return None
    edges = [centre[0] - gaps[0] * .6, *((a + b) / 2 for a, b in zip(centre, centre[1:])), centre[-1] + gaps[-1] * .6]
    out, top = [(set(), set()) for _ in centre], full[0][0]
    place = lambda w: sum((w[0] + w[2]) / 2 > e for e in edges) - 1
    above = [w for w in words if top - 130 < (w[1] + w[3]) / 2 < top - 2 and 0 <= place(w) < count]
    years = [((w[1] + w[3]) / 2, place(w)) for w in above if re.search(r"(?<!\d)20[12]\d(?!\d)|\d[./-]\d\d$", w[4])]
    if not years:
        return None
    line = max((y for y, _ in years), key=lambda y: (len({c for z, c in years if abs(z - y) < 9}), y))      # the line with a year in most columns. A date in the title above it is not a heading
    for w in above:
        x0, y0, x1, y1, t = w[:5]
        c = place(w)
        if not line - 24 < (y0 + y1) / 2 < line + 14:
            continue
        whole = re.fullmatch(r"\W*\d{1,2}[./-](\d{1,2}|[A-Za-z]{3,9})[./-](?:20)?(\d\d)\W*", t)      # 30.09.2026, 30-Sep-26
        name = re.match(r"\W*([A-Za-z]{3,9})", t)
        out[c][0].update([2000 + int(whole[2])] if whole else [int(y) for y in re.findall(r"(?<!\d)(20[12]\d)(?!\d)", t)])
        out[c][1].update(m for m in [int(whole[1]) if whole and whole[1].isdigit() else month_of(whole[1]) if whole else month_of(name[1]) if name else None] if m)
    one = lambda v: next(iter(v)) if len(v) == 1 else None
    return [(one(y), one(m)) for y, m in out]


def columns_right(columns, dates, revenue):
    """True: every label is what the page prints. False: at least one is not. None: the page cannot tell. revenue: the row of numbers, or None"""
    ends = [end_of(c) for c in columns]
    if len(set(columns)) < len(columns):
        return False
    long = {"Q": 1, "H": 2, "9": 3, "F": 4}          # Q2 FY26 and H1 FY26 end on the same day, but half a year sells more than its quarter
    size = [(long.get(c[:1].upper(), 0), (period_index(c) - 1) // 4, v) for c, v in zip(columns, revenue or ()) if period_index(c) and v]
    if any(a[1] == b[1] and a[0] < b[0] and a[2] >= b[2] for a in size for b in size):
        return False
    if not dates or len(dates) != len(ends):
        return None
    if any(e and (y and y != e[0] or m and m != e[1]) for e, (y, m) in zip(ends, dates)):
        return False
    return all(e and d == e for e, d in zip(ends, dates)) or None


def printed_basis(text, is_group, others=()):
    """Consolidated or standalone, as the heading prints it. others: the other results pages of the same PDF."""
    m = re.search(r"statement\s+of\s.{0,90}?results?\b.{0,60}", text[:1500], re.I | re.S)
    said = {b for b in ("consolidated", "standalone") if re.search(b, m[0] if m else text[:900], re.I)}
    if len(said) == 1:
        return said.pop()
    if not said and m and not is_group(text) and any(is_group(t) for t in others):
        return "standalone"                          # "Statement of results of Infosys Limited", next to a consolidated one
    return None


def printed_unit(text):
    """"(INR in Crores, except EPS)" -> "INR crore". None if the page names no unit, or two."""
    rx = r"(?:\b(?:in|of)\s+(?:(?:rs\.?|inr|[^\w\s])\s*|\w\s+)?|(?:₹|\brs\.?|\binr)\s*)(?:{})\b"
    said = {name for name, words in UNITS if re.search(rx.format(words), text[:2500], re.I)}
    return said.pop() if len(said) == 1 else None
