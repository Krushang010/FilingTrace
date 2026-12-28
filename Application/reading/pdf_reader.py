"""Reads a whole PDF: what kind of document is it, which company, which quarter, who said what. No model.

In:  the bytes of a PDF
Out: pages, passages, company, quarter
"""
import re
from collections import Counter
from hashlib import sha256
from pathlib import Path

import pymupdf

from reading.annual_report import choose_pages, cut, from_halves, statements
from reading.pdf_text import half_texts, is_scan, page_text
from shared.text_tools import month_end, spoken_date, squash

def find_quarter(front):
    m = re.search(r"\bQ([1-4])\W*(?:(?:&|and)\W*H[12]\W*)?(?:of\s+)?FY\W*(?:20)?(\d\d)(?:\s*[-/]\s*(\d\d)\b)?", front, re.I)
    if m:
        return f"Q{m[1]} FY{m[3] or m[2]}"
    m = re.search(r"quarter\b[^.]{0,40}?ended\s+(?:on\s+)?(?:\d{1,2}\w*\s+)?(March|June|September|December)\b\D{0,3}(?:\d{1,2}\w*\W+)?20(\d\d)", front, re.I)
    if m:  # Indian fiscal year: April to March
        q = {"june": 1, "september": 2, "december": 3, "march": 4}[m[1].lower()]
        return f"Q{q} FY{int(m[2]) + (q != 4):02d}"
    return None


INITIAL = r"(?:[A-Z]{1,2}|[A-Z][a-z]{1,2})\."            # K.  Dr.  Shri is a normal word
NAME = rf"(?:{INITIAL} ?){{0,3}}[A-Z][A-Za-z'’-]+(?: (?:{INITIAL}|[A-Z][A-Za-z'’-]*(?![.\w]))){{0,4}}"
INTRO = re.compile(r"(?:line of|questions? (?:is |comes |coming )?from)\s+(?:the line of\s+)?(?:Mr\.?|Ms\.?|Mrs\.?|Dr\.?)?\s*(" + NAME + ")")


def read_call(path, quarter=None):
    """PDF -> numbered passages that know their page, speaker and side (MGMT / ANALYST)."""
    data = path if isinstance(path, bytes) else Path(path).read_bytes()
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        pages = [[" ".join(s.split()) for s in p.get_text().splitlines() if s.strip()] for p in pdf]
    if sum(len(s) for p in pages for s in p) < 1500:
        raise ValueError("Almost no readable text. This looks like a scanned PDF and needs OCR first.")
    # A header or footer sits at the edge of most pages, about once per page. A busy speaker does not.
    edge, total = Counter(s for p in pages for s in {*p[:5], *p[-5:]}), Counter(s for p in pages for s in p)
    junk = {s for s, n in edge.items() if len(pages) > 3 and n > len(pages) * .6 and total[s] <= len(pages) * 1.2}
    lines = [(n, s) for n, p in enumerate(pages, 1) for s in p
             if s not in junk and not re.fullmatch(r"(?:Page\s*)?\d+(?:\s*of\s*\d+)?", s, re.I)]
    front = " ".join(s for n, s in lines if n <= 3)
    quarter = quarter or find_quarter(front)
    if not quarter:
        raise ValueError("Could not find the quarter in this PDF. Pass it: quarters={file: 'Q2 FY27'}")

    # Two common layouts: the speaker's name alone on a line, or "Name: words".
    host = r"(?:Moderator|Operator)"
    alone = sum(bool(re.fullmatch(host, s)) for _, s in lines) >= 2
    shape = re.compile(rf"({NAME})()" if alone else rf"({NAME})\s*:\s*(.*)")
    tally = Counter(m[1] for _, s in lines if len(s) < 400 and (m := shape.fullmatch(s)))
    guests = {g.strip(" .") for g in INTRO.findall(" ".join(s for _, s in lines))}
    names = {n for n, c in tally.items() if c >= 2 or n in guests}

    turns, speaker = [], ""
    for page, s in lines:
        m = shape.fullmatch(s)
        if m and m[1] in names and (speaker or re.fullmatch(host, m[1]) or not alone):
            speaker, s = m[1], m[2]
            turns.append([page, speaker, []])
        elif not turns or turns[-1][0] != page:
            turns.append([page, speaker, []])
        if s:
            turns[-1][2].append(s)

    def side(name):
        if not name:
            return "FRONT"
        if re.fullmatch(host, name):
            return "HOST"
        return "ANALYST" if any(name == g or g.startswith(name + " ") or name.startswith(g + " ") for g in guests) else "MGMT"

    passages = {}
    for page, name, words in turns:
        chunk = ""
        for sentence in re.split(r"(?<=[.?!])\s+(?=[A-Z'\"“])", " ".join(words)):
            if chunk and len(chunk) + len(sentence) > 600:
                passages[len(passages) + 1] = dict(page=page, speaker=name, side=side(name), text=chunk)
                chunk = ""
            chunk = (chunk + " " + sentence).strip()
        if chunk:
            passages[len(passages) + 1] = dict(page=page, speaker=name, side=side(name), text=chunk)
    return dict(quarter=quarter, passages=passages, sha=sha256(data).hexdigest(), pages=len(pages), front=" ".join(s for p in pages[:3] for s in p),
                congrats=congratulations(passages))


def congratulations(passages):
    """How many different analysts said congratulations, out of all who spoke."""
    analysts = {p["speaker"] for p in passages.values() if p["side"] == "ANALYST"}
    happy = {}
    for p in passages.values():
        if p["side"] == "ANALYST" and re.search(r"\bcongrat(?:s\b|ulat)", p["text"], re.I):
            happy.setdefault(p["speaker"], p["page"])
    return dict(count=len(happy), analysts=len(analysts), pages=sorted(set(happy.values())))


def find_kind(texts, landscape):
    front, everything = " ".join(texts[:4]), " ".join(texts)
    has = lambda rx, t=everything: bool(re.search(rx, t, re.I))
    if len(re.findall(r"\b(?:Moderator|Operator)\b", everything)) >= 3 and has(r"ladies and gentlemen|conference call|earnings call"):
        return "call"
    if len(texts) <= 15 and has(r"entity awarding the order|regulation 30", front) and has(r"(?:receipt|award|received|bagged|secured|won|wins)\b[^.]{0,60}\b(?:orders?|contracts?|letter of (?:award|intent))\b", front) and not has(r"statement of .{0,60}results", front):
        return "order"
    if len(texts) > 60 and has(r"annual\s+report|directors.{0,3} report") and has(r"balance sheet"):
        return "annual_report"
    if has(r"\b(?:ICRA|CRISIL|CARE|CareEdge|India Ratings|Acuit[eé]|Brickwork|Infomerics)\b") and has(r"rating (?:action|rationale|sensitivities|history)|key rating drivers"):
        return "rating"
    if landscape or has(r"(?:investor|earnings|results|corporate) presentation", " ".join(texts[:2])) and len(front) < 9000:
        return "presentation"
    if has(r"(?:un)?audited\s+(?:standalone\s+|consolidated\s+)*(?:and\s+\w+\s+)?financial results|statement of .{0,60}results"):
        return "results"
    return "other"


def without_edges(texts):
    """Drops the headers and footers that stand on most pages, and lines that are only a page number."""
    edge = Counter(l for t in texts.values() for l in {*t.split("\n")[:4], *t.split("\n")[-3:]})
    return {n: "\n".join(l for l in t.split("\n") if not (len(texts) > 5 and edge[l] > len(texts) * .4) and not re.fullmatch(r"\W*\d{0,3}\W*", l))
            for n, t in texts.items()}


def read_doc(data, name="document.pdf"):
    """PDF -> its type, period and numbered passages. Hidden text is dropped, unreadable pages are named."""
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        wide = sum(p.rect.width > p.rect.height * 1.15 for p in pdf) > len(pdf) / 2
        quick = [p.get_text() for p in pdf]
        kind = find_kind(quick, wide)
        doc = dict(name=name, kind=kind, data=data, sha=sha256(data).hexdigest(), pages=len(pdf))
        if kind == "call":
            return dict(doc, company=company_guess(" ".join(quick[:3])))
        texts, hidden = {}, []
        for n, p in enumerate(pdf, 1):
            texts[n], hid = page_text(p)
            if hid:
                hidden.append(n)
        halves = {(n, side): t for n, p in enumerate(pdf, 1) for side, t in enumerate(half_texts(p))} if kind == "annual_report" and wide else {}
        images = [n for n, p in enumerate(pdf, 1) if len(texts[n]) < 60 and p.get_images()]
        scans = [n for n, p in enumerate(pdf, 1) if is_scan(p)]
    if sum(map(len, texts.values())) < 500:
        raise ValueError("Almost no readable text. This looks like a scanned PDF and needs OCR first.")
    texts = without_edges(texts)
    front = " ".join(texts[n] for n in list(texts)[:3])
    doc.update(company=company_guess(front), hidden=hidden, images=images, scans=scans, texts=texts, statements=None, calc=[])
    use = list(texts)
    if kind == "annual_report":
        use, where = choose_pages(texts)
        doc.update(statements=statements(texts, where))
        if halves and not (doc["statements"] and where["basis"] == "consolidated"):      # two printed pages side by side: look at each one alone
            st, sheets = from_halves(without_edges(halves))
            if st and (not doc["statements"] or st["basis"] == "consolidated"):
                doc.update(statements=st, halves=sheets)
                use = sorted({*use, *st["sheets"]})
    return dict(doc, used=use, passages=cut(texts, use, (doc["statements"] or {}).get("calc", [])))


def company_guess(front):
    names = re.findall(r"\b((?:[A-Z][\w&.'’-]*\s+){1,5})(?:Limited|LIMITED|Ltd)\b", front)
    names = [squash(n) for n in names]
    names = [n for n in names if not re.search(r"stockexchange|^bse|ratings?$|securities|capital|equities|research|broking", n)]
    return Counter(names).most_common(1)[0][0] if names else ""


def call_day(passages, quarter, extra=""):
    """The day of the call, printed on its first pages. By code: a model reply without a date must not switch the deadline check off."""
    front = " ".join(" ".join(p["text"].split()) for p in passages.values() if p["page"] <= 3) + " " + extra
    held = re.search(r"\b(?:held|hosted|conducted|scheduled) on (?:\w+day,? )?(.{8,40})", front)
    q = re.match(r"Q([1-4]) FY(\d\d)", quarter or "")      # Q1 FY27 = April to June 2026, and the call comes after it
    first = month_end(1999 + int(q[2]), 3 + 3 * int(q[1])) if q else None
    fits = lambda d: d and (not first or 0 <= (d - first).days <= 200)
    for text in ([held[1]] if held else []) + [m[0] for m in re.finditer(r"(?:\d{1,2}(?:st|nd|rd|th)?\s+)?[A-Z][a-z]{2,8}\.?,?\s+(?:\d{1,2}(?:st|nd|rd|th)?,?\s+)?20\d\d", front)]:
        if fits(spoken_date(text)):
            return spoken_date(text)
    return None
