"""The annual report: picks the pages that matter, copies the three statements and calculates the ratios. No model.

In:  the text of all pages
Out: statements, ratios, page numbers
"""
import re

from reading.pdf_text import cell_value, cells, is_table_line
from shared.text_tools import HISTORY, MONEY, numbers

def cut(texts, use, calc=()):
    """Texts by page -> numbered passages. A table stays in one piece."""
    passages = {}
    for n in use:
        limit, chunk = 5000 if sum(bool(is_table_line(l)) for l in texts[n].split("\n")) >= 4 else 1300, ""   # keep a table in one piece
        for line in texts[n].split("\n"):
            for bit in ([line] if len(line) < 900 else re.split(r"(?<!Rs\.)(?<!No\.)(?<!Mr\.)(?<!Ms\.)(?<=[.?!])\s+(?=[A-Z0-9(])", line)):
                if chunk and len(chunk) + len(bit) > limit:
                    passages[len(passages) + 1] = dict(page=n, speaker="", side="DOC", text=chunk)
                    chunk = ""
                chunk = (chunk + "\n" + bit).strip()
        if chunk:
            passages[len(passages) + 1] = dict(page=n, speaker="", side="DOC", text=chunk)
    for text, page in calc:
        passages[len(passages) + 1] = dict(page=page, speaker="", side="CALCULATED", text=text)
    return passages


TITLES = {"balance": r"balance sheet", "profit": r"statement of profit (?:and|&) loss|profit (?:and|&) loss (?:account|statement)", "cash": r"cash flows?"}
TOPICS = [   # (what, pattern, pages to take, only in the notes?)
    ("letter", r"dear (?:share|stake|members|friends)|chair\w*(?:.s)? (?:message|statement)|\bdear\b", 2, False),
    ("highlights", r"financial highlights|(?:five|ten|5|10).year|key (?:financial )?ratios", 2, False),
    ("results", r"financial results|financial performance|state of (?:the )?(?:company|affairs)", 2, False),
    ("dividend", r"recommended.{0,60}dividend|dividend of", 1, False),
    ("statutory dues", r"disputed.{0,200}statutory dues|statutory dues.{0,400}dispute", 1, False),
    ("remuneration", r"median remuneration", 1, False),
    ("receivables", r"trade receivables.{0,900}ageing|ageing.{0,60}trade receivables", 1, True),
    ("borrowings", r"non.?current borrowings.{0,900}(?:repay|interest rate|term loan)", 2, True),
    ("revenue", r"revenue from operations.{0,900}(?:sale of products|contracts with customers)", 1, True),
    ("contingent", r"contingent liabilit.{0,900}(?:not acknowledged|matters|claims)", 1, True),
    ("commitments", r"capital commitments|estimated (?:amount|value) of contracts", 1, True),
    ("projects", r"capital work.in.progress.{0,900}(?:ageing|less than)", 1, True),
    ("customers", r"(?:10|ten) ?(?:%|per ?cent) or more|single customer|major customer|concentration", 2, True),
    ("related party contracts", r"(?:details of|particulars of) material contracts|form (?:no\. )?AOC.?2", 1, False),
    ("related party approvals", r"material related party transactions.{0,900}(?:subsidiary|shareholding|promoter)", 1, None),
    ("top customers", r"concentration of (?:sales|purchases)", 1, False),
    ("shareholding", r"shareholding pattern", 1, False),
    ("segments", r"segment (?:revenue|information|reporting)", 1, True),
    ("exceptional", r"exceptional items?.{0,500}(?:lakh|crore|million|impact)", 1, True),
    ("related parties", r"related part(?:y|ies) (?:disclosures?|transactions?)\s*(?:\n|$)", -4, True),
    ("ratios", r"debt.equity ratio.{0,900}(?:current ratio|turnover)|current ratio.{0,900}debt.equity", 1, True),
    ("later events", r"(?:subsequent events|events after the (?:reporting|balance))", 1, True),
]
BUDGET = 170_000                         # characters, about 45,000 tokens


def choose_pages(texts):
    tables = {n: sum(bool(is_table_line(l)) for l in t.split("\n")) for n, t in texts.items()}
    head = {n: " ".join(t.split("\n")[:9]) for n, t in texts.items()}

    def sheet(rx, group):
        for n in texts:
            if tables[n] >= 8 and re.search(rx, head[n], re.I) and bool(re.search("consolidated", head[n], re.I)) == group:
                return n
    where = {k: sheet(rx, True) for k, rx in TITLES.items()}
    group = all(where.values())
    if not group:
        where = {k: sheet(rx, False) for k, rx in TITLES.items()}
    where["basis"] = "consolidated" if group else "standalone"
    must = [n for k, n in where.items() if k != "basis" and n]
    must += [n + 1 for n in must if n + 1 in texts and re.search(r"(?:continued|contd|financing activities)", texts[n + 1][:3000], re.I) and not re.search("financing", texts[n], re.I)]
    first = min(must) if must else 1
    other = sheet(TITLES["balance"], not group) or 0
    last = other - 1 if other > first else max(texts)
    pick = list(dict.fromkeys(must))
    opinion = [n for n in texts if re.search(r"independent auditor.{0,3}s.{0,3} report", texts[n][:900], re.I) and re.search(r"\bopinion\b", texts[n], re.I) and n < first]
    for n in opinion[-40:]:
        if re.search(r"we have audited|key audit matters|emphasis of matter|qualified opinion|material uncertainty related", texts[n][:6000], re.I):
            pick.append(n)
    pick = pick[:len(must)] + [n for n in pick[len(must):] if not group or re.search("consolidated", texts[n][:900], re.I)][:3]
    # Management's own discussion and the directors' report: read from their first real page.
    for title, stop, count in ((r"management.{0,3}s? discussion (?:and|&) analysis", r"(?:directors|board).{0,3} report|corporate governance report", 8),
                               (r"(?:directors|board).{0,3}s? report", r"corporate governance report|annexure|management.{0,3}s? discussion", 4)):
        starts = [n for n in texts if n < first and len(texts[n]) > 1500 and re.search(title, texts[n][:300], re.I) and not re.search(r"\bcontents\b|statutory\s+auditors?:", texts[n][:1500], re.I)]
        for n in range(starts[0], starts[0] + count) if starts else ():
            if n not in texts or n > starts[0] and re.search(stop, texts[n][:200], re.I):
                break
            pick.append(n)
    for _, rx, count, notes in TOPICS:
        rx = re.compile(rx, re.I | re.S)
        zone = [n for n in texts if (notes is None or (first <= n <= last if notes else n < first))]
        hits = sorted(((len(rx.findall(texts[n])) + min(tables[n], 20) * .1 * bool(notes), -n) for n in zone if rx.search(texts[n])), reverse=True)
        pick += [-n for _, n in hits[:count]] if count > 0 else [p for _, n in hits[:1] for p in range(-n, -n - count) if p in texts]   # minus = pages in a row
    kept, size = [], 0
    for n in dict.fromkeys(pick):
        if size + len(texts[n]) <= BUDGET:
            kept.append(n)
            size += len(texts[n])
    return sorted(kept), where


LINES = dict(
    profit=dict(revenue=r"(?:total )?revenue from operations", other_income=r"other income", expenses=r"total expenses?", finance=r"finance costs?",
                depreciation=r"depreciation", before_one_off=r"profit.{0,20}before exceptional.{0,40}tax", pbt=r"profit.{0,20}before tax", tax=r"total tax",
                pat=r"(?:net )?profit.{0,20}(?:for the (?:year|period)|after tax)", eps=r"(?:-|\(?[ia1]\)?|\W)*basic"),
    balance=dict(equity=r"total equity\s*(?:\||$)", debt=r"(?:\W*[iva]+\W+)?borrowings", receivables=r"(?:\W*[iva]+\W+)?trade receivables",
                 inventory=r"(?:\W*[a-z]\W+)?inventories", cash=r"(?:\W*[iva]+\W+)?cash and cash equivalents", cwip=r"(?:\W*[a-z]\W+)?capital work", assets=r"total assets"),
    cash=dict(cfo=r"net cash.{0,60}operating activities", capex=r"(?:payments?|purchase|acquisition|expenditure).{0,30}property,? plant",
              dividend=r"(?:final |interim )?dividends? paid"))
NAMES = dict(revenue="Revenue from operations", growth="Revenue growth", other_income="Other income", ebitda="EBITDA (without other income)", ebitda_margin="EBITDA margin (without other income)",
             ebitda_all="EBITDA (with other income)", all_margin="EBITDA margin (with other income)", finance="Finance costs", depreciation="Depreciation",
             pbt="Profit before tax", one_off="Exceptional items", pat="Profit after tax", pat_margin="PAT margin", eps="EPS", equity="Total equity", debt="Borrowings",
             debt_equity="Debt to equity", cash="Cash and cash equivalents", receivables="Trade receivables", receivable_days="Receivable days", inventory="Inventories",
             inventory_days="Inventory days (on revenue)", cwip="Capital work in progress", cfo="Cash from operations", cash_quality="Cash from operations ÷ profit after tax",
             capex="Capex paid", free_cash="Free cash flow (cash from operations − capex)", dividend="Dividend paid")
KIND_OF = dict(ebitda_margin="%", all_margin="%", pat_margin="%", cash_quality="%", debt_equity="x", receivable_days="days", inventory_days="days", eps="₹")


def statements(texts, where):
    """Code, not the model, copies the main lines from the three statements and works out the ratios."""
    got, page = {}, {}
    for sheet, wanted in LINES.items():
        n = where.get(sheet)
        if not n:
            continue
        lines = texts[n].split("\n") + (texts[n + 1].split("\n") if sheet == "cash" and "dividend" not in texts[n].lower() and n + 1 in texts else [])
        dates = [int(y) for y in re.findall(r"20\d\d", " ".join(lines[:12])) if 2000 < int(y) < 2100][-2:]
        flip = len(dates) == 2 and dates[0] < dates[1]
        for key, rx in wanted.items():
            found = []
            for i, l in enumerate(lines):
                label = re.sub(r"^\s*(?:[IVX]+\s*\|\s*|\([a-zivx]+\)\s*|[a-z]\)\s*|\d{1,2}\.\s+)", "", l)
                if not re.match(rx, label, re.I) or re.search(r"proceeds", label, re.I):
                    continue
                for near in (l, *lines[i + 1:i + 2], *lines[i - 1:i]):
                    if near is not l and re.search(r"[A-Za-z]{3}", near):
                        continue
                    v = [cell_value(c) for c in cells(near)]
                    v = [x for x in v if x is not None]
                    if len(v) >= 2:
                        found.append(v[-2:][::-1] if flip else v[-2:])
                        break
            if found:                    # borrowings appear twice: long term and short term
                got[key] = [round(sum(x), 2) for x in zip(*found[:2])] if key == "debt" else found[-1] if key in ("assets",) else found[0]
                page[key] = n
    if "revenue" not in got or "pat" not in got:
        return None
    unit = re.search(r"(?:₹|Rs\.?|INR|rupees|in)\W{0,4}(?:H\s+)?(?:in\s+)?(lakh|crore|million)", " ".join(texts[where["profit"]].split("\n")[:12]), re.I)      # "in H crore": the font shows ₹ as H
    unit = unit[1].lower() if unit else ""
    scale = {"lakh": .01, "million": .1}.get(unit, 1)
    front = " ".join(texts[where["profit"]].split("\n")[:12])
    years = re.findall(r"(?:March|December|June|September)\W+\d{1,2}\W+20(\d\d)", front) or re.findall(r"\b\d{1,2}(?:st|nd|rd|th)?\W+(?:March|December|June|September)\W+20(\d\d)", front)      # "March 31, 2026" or "31 March 2026"
    now = max(map(int, years)) if years else None
    for k in got:
        if k != "eps":
            got[k] = [x * scale for x in got[k]]
    has = lambda *ks: all(k in got for k in ks)

    def put(key, fn, *need):
        if has(*need):
            try:
                got[key] = [fn(*(got[k][i] for k in need)) for i in (0, 1)]
                page[key] = page[need[0]]
            except ZeroDivisionError:
                pass
    put("ebitda", lambda r, e, f, d: r - (e - f - d), "revenue", "expenses", "finance", "depreciation")
    put("ebitda_margin", lambda e, r: e / r * 100, "ebitda", "revenue")
    put("ebitda_all", lambda e, o: e + o, "ebitda", "other_income")
    put("all_margin", lambda e, r: e / r * 100, "ebitda_all", "revenue")
    put("pat_margin", lambda p, r: p / r * 100, "pat", "revenue")
    put("one_off", lambda b, p: b - p, "before_one_off", "pbt")
    put("debt_equity", lambda d, q: d / q, "debt", "equity")
    put("receivable_days", lambda x, r: x / r * 365, "receivables", "revenue")
    put("inventory_days", lambda x, r: x / r * 365, "inventory", "revenue")
    put("capex", abs, "capex")
    put("dividend", abs, "dividend")
    put("free_cash", lambda c, x: c - x, "cfo", "capex")
    if has("cfo", "pat") and min(got["pat"]) > 0:
        put("cash_quality", lambda c, p: c / p * 100, "cfo", "pat")
    # The report must agree with itself before its numbers are shown.
    if has("pbt", "tax", "pat") and abs(got["pbt"][0] - got["tax"][0] - got["pat"][0]) > max(.02 * abs(got["pat"][0]), .1):
        return None
    cols = [f"FY{now:02d}", f"FY{now - 1:02d}"] if now else ["This year", "Last year"]
    show = {k: got[k] for k in NAMES if k in got and not (k == "one_off" and not any(abs(x) > .05 for x in got[k]))}
    calc = []
    for k, (a, b) in show.items():
        u = KIND_OF.get(k, " crore")
        f = lambda x: f"₹{x:,.2f}" if u == "₹" else f"₹{x:,.2f} crore" if u == " crore" else f"{x:.1f} days" if u == "days" else f"{x:.2f}{u}"
        gap = f", change {a - b:+.2f} percentage points" if u == "%" else f", change {(a / b - 1) * 100:+.1f}%" if b > 0 and a >= 0 and u in (" crore", "₹") else ""
        calc.append((f"{NAMES[k]} ({where['basis']}): {cols[0]} {f(a)}, {cols[1]} {f(b)}{gap}", page[k]))
    return dict(rows=show, pages=page, cols=cols, basis=where["basis"], calc=calc, sheets=[n for k, n in where.items() if k != "basis" and n])


def from_halves(halves):
    """The three statements of a report that shows two printed pages on one PDF page. halves: {(page, 0 or 1): text}
    -> (statements with the PDF's own page numbers, [(page, text of that half)]), or (None, None)"""
    texts = {2 * n + side: t for (n, side), t in halves.items()}
    where = choose_pages(texts)[1]
    st = statements(texts, where)
    if not st:
        return None, None
    sheets = [(n // 2, texts[n]) for n in sorted(set(st["sheets"]))]
    st.update(pages={k: n // 2 for k, n in st["pages"].items()}, sheets=sorted({n for n, _ in sheets}), calc=[(line, n // 2) for line, n in st["calc"]])
    return st, sheets


AMOUNT = re.compile(r"\(?-?\d[\d,]*(?:\.\d+)?\)?|[-\u2013\u2014]")
IDENT = re.compile(r"[IVX]+|\d{1,2}(?:\s*\([a-z]+\))*|\([a-z]+\)")


def statement_rows(text):
    """Every row of one printed statement: (note, name, this year, last year), exactly as printed, dashes too. -> rows, is it complete?
    A name that runs over two lines is put together again. Complete = no amount between the first and the last row was left behind."""
    lines, rows, used, at, halves = text.split("\n"), [], set(), [], set()
    bare = lambda i: 0 <= i < len(lines) and "|" not in lines[i] and re.search(r"[A-Za-z]{3}", lines[i])
    for i, l in enumerate(lines):
        c = cells(l)
        if len(c) < 2 or not all(AMOUNT.fullmatch(x.strip()) for x in c[-2:]):
            continue
        front = [x.strip() for x in c[:-2]]
        note, name = [x for x in front if IDENT.fullmatch(x)], " ".join(x for x in front if not IDENT.fullmatch(x))
        if not re.search(r"[A-Za-z]{3}", name):          # the amounts stand between the two halves of the name
            if not bare(i - 1) or lines[i - 1].rstrip().endswith(":"):
                continue
            halves |= {i - 1, i + 1}
            name = lines[i - 1].strip() + (" " + lines[i + 1].strip() if bare(i + 1) and lines[i + 1].strip()[:1].islower() else "")
        if len(front) == 1 and re.fullmatch(r"\d{1,2}", c[-2].strip()) and "." in c[-1]:
            continue                                     # "Provisions | 12 | 1,048.45": 12 is a note, one amount is missing
        rows.append((" ".join(note), name, c[-2].strip(), c[-1].strip()))
        used.add(i)
        at.append(i)
    lost = [l for i, l in enumerate(lines) if at and at[0] < i < at[-1] and i not in used and re.search(r"\d,\d{2,3}\.\d\d|\b\d+\.\d\d\b", l)]
    out, last = [], None                                 # the printed headings ("Current liabilities") stand between the rows
    for i in range(max(0, at[0] - 4) if at else 0, at[-1] + 1 if at else 0):
        l = lines[i].strip()
        if i in used:
            out.append(rows[at.index(i)])
            last = None
        elif i not in halves and bare(i) and (i > at[0] or not re.search(r"\d|\b(?:particulars|as at|ended|note)\b", l, re.I)):
            if last is not None and re.match(r"[a-z\d]", l):
                out[-1] = ("", out[-1][1] + " " + l, "", "")
            else:
                out.append(("", l, "", ""))
            last = i
    return out, bool(rows) and not lost


def full_statements(doc):
    """The balance sheet, the profit and loss statement and the cash flow statement of an annual report, row by row, by code."""
    st, out = doc.get("statements") or {}, []
    for n, text in doc.get("halves") or [(n, doc["texts"][n]) for n in sorted(set(st.get("sheets", [])))]:
        head = " ".join(text.split("\n")[:12])
        rows, complete = statement_rows(text)
        title = next((t for rx, t in ((r"cash flow", "Cash flow statement"), (r"profit (?:and|&) loss", "Profit and loss statement"), (r"balance sheet", "Balance sheet")) if re.search(rx, head, re.I)), "Statement")
        years = [int(y) for y in re.findall(r"20\d\d", head) if 2000 < int(y) < 2100][-2:]
        if len(years) == 2 and years[0] < years[1]:      # printed with last year first
            rows = [(a, b, y, x) for a, b, x, y in rows]
        unit = re.search(r"(?:₹|Rs\.?|INR|rupees|in)\W{0,4}(?:H\s+)?(?:in\s+)?(lakh|crore|million)", head, re.I)
        if rows:
            out.append(dict(title=title, page=n, unit=f"₹ {unit[1].lower()}" if unit else "as printed", basis=st["basis"], columns=st["cols"], rows=[list(r) for r in rows], complete=complete))
    return out


# a calculated figure stands on two statements: these rows are its inputs
INPUTS = dict(ebitda_margin=("ebitda", "revenue"), all_margin=("ebitda_all", "revenue"), pat_margin=("pat", "revenue"), debt_equity=("debt", "equity"), receivable_days=("receivables", "revenue"),
              inventory_days=("inventory", "revenue"), cash_quality=("cfo", "pat"), free_cash=("cfo", "capex"))


def input_pages(st, key):
    return sorted({st["pages"][k] for k in (key, *INPUTS.get(key, ())) if k in st["pages"]})


def all_inputs(b):
    """A sentence or tile that shows a calculated figure links to the pages of all its inputs."""
    st = b.get("statements") or {}
    shown = [(f"{x:.2f}{KIND_OF[k]}", input_pages(st, k)) for k in INPUTS if k in (st.get("rows") or {}) and KIND_OF.get(k) in ("%", "x") for x in st["rows"][k][:1] if k != "debt_equity"]

    def walk(x):
        if isinstance(x, list):
            return [walk(v) for v in x]
        if not isinstance(x, dict):
            return x
        x = {k: walk(v) for k, v in x.items()}
        if isinstance(x.get("pages"), list):
            words = " ".join(str(v) for v in x.values() if isinstance(v, str))
            more = {n for text, need in shown if re.search(rf"(?<![\d.]){re.escape(text)}", words) for n in need}
            x["pages"] = sorted(set(x["pages"]) | more)
        return x
    return dict(b, **{k: walk(b[k]) for k in ("tiles", "takeaways", "sections", "flags", "card") if b.get(k)})


def exact_basis(doc, b):
    """Two things the model leaves vague in an annual report: a percentage from the business responsibility report, which states
    its own basis on its first pages, and the page that lists the disputes."""
    texts = doc["texts"] if isinstance(doc["texts"], dict) else dict(enumerate(doc["texts"]))
    hit = next(((n, m[1].lower()) for n, t in texts.items() for m in [re.search(r"disclosures? (?:in|under) this report (?:are|is|have been) (?:prepared|made) on an? (standalone|consolidated) basis", t, re.I)] if m), None)
    zone = range(hit[0], max([hit[0]] + [n for n, t in texts.items() if re.search(r"(?:Leadership|Essential) Indicators", t)]) + 1) if hit else ()
    sheets = (doc.get("statements") or {}).get("sheets") or [0]
    claims = next((n for n in sorted(texts) if n > max(sheets) and re.search(r"contingent liabilities", texts[n], re.I) and re.search(r"not acknowledged as debt", texts[n], re.I)), None)

    def tell(text, cited):
        there, other = " ".join(texts[n] for n in cited if n in zone), " ".join(texts[n] for n in cited if n in texts and n not in zone)
        done = []
        for part in re.split(r"(?<=[.;])\s+(?=[A-Z])", text):
            if there and not re.search(r"standalone|consolidated", part, re.I):
                part = re.sub(r"(?<![\d.])\d+(?:\.\d+)?%", lambda m: f"{m[0]} ({hit[1]})" if m[0] in there and m[0] not in other else m[0], part)
            done.append(part)
        return " ".join(done)

    def walk(x):
        if isinstance(x, list):
            return [walk(v) for v in x]
        if not isinstance(x, dict):
            return x
        x = {k: walk(v) for k, v in x.items()}
        if isinstance(x.get("pages"), list):
            for k in ("text", "note"):
                if isinstance(x.get(k), str):
                    x[k] = tell(x[k], x["pages"])
            words = " ".join(str(v) for v in x.values() if isinstance(v, str))
            if claims and re.search(r"\b(?:tax|legal)\s+(?:disputes?|litigations?)\b|\bcontingent (?:claims|liabilities)", words, re.I):
                x["pages"] = sorted(set(x["pages"]) | {claims})
        return x
    return dict(b, **{k: walk(b[k]) for k in ("tiles", "takeaways", "sections", "flags") if b.get(k)})


def leftovers(doc, used_text):
    """Nothing gets lost: table lines and number sentences that the summary did not use, straight from the PDF."""
    rows, said, have = [], [], numbers(used_text)
    have |= {round(x / 100, d) for x in have if x >= 100 for d in (1, 2)}
    skip = set((doc.get("statements") or {}).get("sheets", []))
    if doc["kind"] == "annual_report":       # show the three audited statements in full instead
        return [], []                        # see full_statements
    for n, t in doc["texts"].items():
        if n in doc["hidden"] and doc["kind"] == "rating":
            continue
        for l in t.split("\n"):
            if l.startswith(HISTORY):
                continue
            if is_table_line(l):
                if len(numbers(l) - have) >= 1:
                    rows.append((n, l))
            elif MONEY.search(l):
                said += [(n, s) for s in re.split(r"(?<!Rs\.)(?<!No\.)(?<=[.?!])\s+(?=[A-Z])", l) if MONEY.search(s) and numbers(" ".join(m[0] for m in MONEY.finditer(s))) - have and re.search(r"[a-z]{3}.*[a-z]{3}", s)]
    return rows, [(n, s) for s, n in {s: n for n, s in reversed(said)}.items()][::-1]


def same_ebitda(st):
    """EBITDA with other income, by the rule that also gives the quarterly figure: profit before tax + one-off items + finance costs + depreciation.
    It includes the share of joint ventures' profit. For saved summaries too."""
    rows = (st or {}).get("rows") or {}
    if not {"ebitda_all", "pbt", "finance", "depreciation", "revenue"} <= set(rows):
        return st
    new = [rows["pbt"][i] + (rows.get("one_off") or (0, 0))[i] + rows["finance"][i] + rows["depreciation"][i] for i in (0, 1)]
    if any(abs(new[i] - rows["ebitda_all"][i]) > .01 * abs(new[i]) for i in (0, 1)):
        return st                                    # a bigger gap has another cause: keep the first way
    fixed = dict(rows, ebitda_all=new, all_margin=[new[i] / rows["revenue"][i] * 100 for i in (0, 1)])
    if {"ebitda", "ebitda_margin", "other_income"} <= set(rows):      # without other income: the same figure, minus other income
        bare = [new[i] - rows["other_income"][i] for i in (0, 1)]
        fixed.update(ebitda=bare, ebitda_margin=[bare[i] / rows["revenue"][i] * 100 for i in (0, 1)])
    return dict(st, rows=fixed)


def one_rule(b):
    """An annual report that was summarised before the rule above: its table and its sentences show the same EBITDA. Free."""
    st = b.get("statements") if isinstance(b, dict) else None
    new = same_ebitda(st)
    if not st or new is st:
        return b
    swap = {}
    for key, show in (("ebitda", "{:,.2f}"), ("ebitda_all", "{:,.2f}"), ("ebitda_margin", "{:.2f}%"), ("all_margin", "{:.2f}%")):
        for i in (0, 1):
            if key in st["rows"]:
                swap[show.format(st["rows"][key][i])] = show.format(new["rows"][key][i])
    swap = {a: z for a, z in swap.items() if a != z}
    rx = re.compile("|".join(rf"(?<![\d.,]){re.escape(a)}" for a in sorted(swap, key=len, reverse=True))) if swap else None

    def walk(x, on):
        if isinstance(x, str):
            return rx.sub(lambda m: swap[m[0]], x) if on or "EBITDA" in x else x
        if isinstance(x, dict):
            on = on or any(isinstance(v, str) and "EBITDA" in v for v in x.values())
            return {k: walk(v, on) for k, v in x.items()}
        return [walk(v, on) for v in x] if isinstance(x, list) else x
    keep = ("statements", "read_texts", "metrics", "tables", "ebitda")
    return dict({k: v if k in keep or not rx else walk(v, False) for k, v in b.items()}, statements=new)


def statement_metrics(b):
    """The audited yearly figures, copied by code from an annual report, for the table of numbers. In crore, EPS in rupees."""
    st, out = same_ebitda(b.get("statements")) or {}, []
    if not st or not str(st["cols"][0]).startswith("FY"):
        return out
    for key, name in (("revenue", "revenue"), ("ebitda_all", "ebitda"), ("pbt", "pbt"), ("pat", "pat"), ("eps", "eps"), ("debt", "debt"), ("capex", "capex")):
        if key in st["rows"]:
            now, old = st["rows"][key]
            m = dict(metric=name, basis=st["basis"], period=st["cols"][0], value=round(now, 4), unit="INR" if key == "eps" else "INR crore", prior=round(old, 4), yoy_pct=None, src=[], pages=[st["pages"][key]])
            if key == "ebitda_all":                      # not printed as such: shown with the revenue line of the same page
                bare = st["rows"]["ebitda"]
                m.update(seen=round(st["rows"]["revenue"][0], 4), conflict=f"Worked out from the audited statement. It includes other income. Without it: {bare[0]:,.2f} crore against {bare[1]:,.2f}")
            if key == "debt":
                m.update(seen=round(st["rows"].get("equity", [now])[0], 4), conflict="Borrowings only, long and short term added, without leases and supplier's credit")
            out.append(m)
    return out
