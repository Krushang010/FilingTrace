"""The summary of any other PDF: results, presentation, annual report, rating, order notice.

In:  one PDF that was read
Out: a checked summary
"""
import json
import re

from reading.annual_report import exact_basis, full_statements, leftovers
from reading.pdf_text import as_text, cell_value
from reading.scanned_results import read_pictures
from shared.checks import Checker, second_opinion
from shared.text_tools import HISTORY, KINDS, MONEY, listed, period_index, plain, settled, signed, squash
from summaries.call_summary import add_margins, new_claim, new_things, result_quality
from summaries.prompts import DOC_RULES, FOCUS

METRIC_NAMES = dict(revenue=r"(?:net )?(?:income|revenue|sales).{0,6}from operations?|net sales|revenue$", ebitda=r"(?:op\.? ?|operating )?eb[i]?[it]?[td]*da$|ebidta$|ebitda", pbt=r"(?:profit|pbt).{0,4}before tax|pbt$|profit from ordinary", pat=r"(?:net )?profit.{0,20}after tax|pat$|profit for the")
NEEDED = {   # what an investor expects: (how it looks in the document, how it looks in the summary)
    "Contingent liabilities": (r"contingent liabilit", r"contingent|claims against"), "Capital commitments": (r"capital commitments?\b.{0,200}\d", r"commit"),
    "Related party transactions": (r"related party disclosures", r"related part"), "Dividend": (r"dividend of rs|recommend\w* .{0,40}dividend", r"dividend"),
    "Upgrade trigger": (r"(?:could|may) upgrade", r"upgrade"), "Downgrade trigger": (r"(?:could|may) downgrade", r"downgrade"),
    "Net debt position": (r"net (?:negative )?debt position|net[- ]debt[- ]free|net cash (?:position|surplus)", r"net (?:negative )?debt|net[- ]cash|net[- ]debt[- ]free|negative net debt"),
    "Liquidity": (r"liquidity position", r"liquidity|liquid investments"), "Auditor's opinion": (r"key audit matters", r"auditor"),
    "Related party answer": (r"related party\s+transactions\? if yes", r"related[- ]party|promoter"), "Delivery time": (r"time period by which", r"week|month|year|\d{4}")}


def in_order(small, big):
    it = iter(big)
    return all(x in it for x in small)


GRADE = re.compile(r"(?<![A-Za-z0-9])(?:A{1,3}|B{1,3}|C{1,3}|D|[APF][1-4])[+-]?(?![A-Za-z0-9])")


def grades(text):
    """The credit grades in a text: '[ICRA]AA (Stable)/[ICRA]A1+' -> {'AA', 'A1+'}"""
    return set(GRADE.findall(re.sub(r"\[?(?:ICRA|CRISIL|CARE|IND|ACUITE|BWR|IVR)\]?\s*", " ", text, flags=re.I)))


CHANGE = re.compile(r"\bchange\b|\bgrowth\b|\bvariance\b|\bvar\b|\by-?o-?y\b|\bq-?o-?q\b|\bchg\b|[+-]/[+-]|\u0394", re.I)
TIMES = re.compile(r"\btimes\b|(?:debtors?|receivables?|inventory|assets?|capital|payables?|creditors?)\W+(?:\w+\W+)?turnover\b|\bcoverage\b|\bratio\b|debt[ /-]*(?:to[ -])?equity|\bdebt */", re.I)


def row_unit(t, r):
    """The unit of the amounts in one row. "Bank loan; interest 7.25%" is still money: the % belongs to the interest, not to the amount.
    A column that shows a change never decides."""
    label = r["label"]
    amounts = [v for c, v in zip(t["columns"], r["values"]) if not CHANGE.search(c) and re.search(r"\d", v)] or [v for v in r["values"] if re.search(r"\d", v)]
    size = [abs(x) for v in amounts for x in [cell_value(v)] if x is not None]
    if amounts and all("%" in v for v in amounts):
        return "%"
    if re.search(r"\beps\b|per share|per equity share|\bdays\b|\bbasic\b|\bdiluted\b|face value|\((?:in )?(?:Rs\.?|₹|INR)\)", label, re.I):
        return ""
    named = re.search(r"\b(lakh|crore|million)s?\b", label, re.I)
    if named:
        return "INR " + named[1].lower()
    said = "%" in re.sub(r"\d[\d.,]*\s*%", "", label)      # "Material cost % of sales", but not "interest 7.25%"
    if (said or t["unit"] == "%") and not any(x > 1000 for x in size):
        return "x" if TIMES.search(label) and not said and not any("%" in v for v in amounts) else "%"
    if t["unit"] in ("", "mixed", "x", "times") and TIMES.search(label) and size and max(size) < 1000:
        return "x"
    if any("%" in v for v in amounts):
        return "%"
    if t["unit"] == "%":
        return ""
    return t["unit"] if t["unit"] != "mixed" else ""


def history_cells(passages):
    """{instrument: {27: 'text of the FY27 column'}}, from the lines that history_lines wrote."""
    out = {}
    for p in passages.values():
        for l in p["text"].split("\n"):
            if l.startswith(HISTORY):
                name, *rest = l[len(HISTORY):].split(" | ")
                out[name] = {int(m[1]): m[2] for x in rest for m in [re.match(r"FY(\d\d): (.*)", x)] if m}
    return out


def history_row(c, row, values, years, src):
    """A grade must stand in the column of its own year. Position on the page decides, not the order of the words."""
    words = lambda t: {w[:6] for w in re.findall(r"[a-z]{4,}", t.lower())} - {"long", "short", "term"}
    known = history_cells(c.p)
    near = [k for k in known if words(k) and words(k) <= words(row["label"]) | words(k) and len(words(k) & words(row["label"])) >= max(1, len(words(k)) - 1)]
    for k in sorted(near, key=lambda k: -len(words(k) & words(row["label"]))):
        if all(not y or not known[k].get(int(y[1])) and squash(v) in ("", "na") or int(y[1]) in known[k] and grades(v) == grades(known[k][int(y[1])])
               and bool(re.search("withdrawn", v, re.I)) == bool(re.search("withdrawn", known[k][int(y[1])], re.I)) for y, v in zip(years, values)):
            at = next(i for i, p in c.p.items() if HISTORY + k + " |" in p["text"])
            return keep_row(c, row, values, [at])
    return c.reject(f"{row['label']}: {', '.join(values)}", "a rating is not in the column of that year, or the year could not be checked")


def history_claim_ok(text, passages):
    """'Commercial paper was withdrawn in FY25': the year in the sentence must be the year of that column."""
    known = history_cells(passages)
    for s in re.split(r"(?<=[.;])\s", text) if known else ():
        if re.search(r"withdrawn|withdrew|withdrawal", s, re.I):
            real = {y for cells in known.values() for y, t in cells.items() if re.search("withdrawn", t, re.I)}
            near = {int(y) for m in re.finditer(r"with(?:drawn|drew|drawal)[^,;]{0,40}", s, re.I) for y in re.findall(r"FY\W?(?:20)?(\d\d)", m[0])}
            if real and near - real:
                return False
    return True


def row_ok(c, row, columns):
    """Every number of a table row must sit on one printed line, in the same order and with the same sign."""
    values, label = row.get("values"), str(row.get("label") or "")
    src = [i for i in row.get("src") or [] if type(i) is int and i in c.p] if isinstance(row.get("src"), list) else []
    if not label or not isinstance(values, list) or len(values) != len(columns) or not src:
        return c.reject(label, "incomplete table row")
    values = [str(v if v is not None else "-") for v in values]
    years = [re.fullmatch(r"(?:Current\W*)?FY\W*(?:20)?(\d\d)\W*", str(x).strip(), re.I) for x in columns]
    if any(years) and any(grades(v) or re.search(r"withdrawn", v, re.I) for v in values):
        return history_row(c, row, values, years, src)
    need, wanted = [x for v in values for x in signed(v)], {g for v in values for g in grades(v)}
    if not need:
        return c.reject(label, "no number in the row") if not all(squash(v) in squash(" ".join(c.p[i]["text"] for i in src)) for v in values) else keep_row(c, row, values, src)
    for i in src + [n for x in src for n in (x - 1, x + 1) if n in c.p and c.p[n]["page"] == c.p[x]["page"]]:
        lines = c.p[i]["text"].split("\n")
        for n in range(len(lines)):
            for size in (1, 2, 3):
                window = " | ".join(lines[n:n + size])
                if in_order(signed(" | ".join(values)), signed(window)) and wanted <= grades(" | ".join(lines[max(0, n - 1):n + size + 1])):
                    return keep_row(c, row, values, [i])
    return c.reject(f"{label}: {', '.join(values)}", "numbers not found together on one line")


def turned(c, t):
    """The model may show a printed row as a column. Then each column must be one printed line, in order."""
    rows, cols = listed(t, "rows"), t["columns"]
    if len(rows) < 3 or not all(isinstance(r.get("values"), list) and len(r["values"]) == len(cols) and r.get("label") for r in rows):
        return False
    src = [i for i in dict.fromkeys(i for r in rows for i in (r.get("src") if isinstance(r.get("src"), list) else [])) if type(i) is int and i in c.p]
    lines = [(i, signed(l)) for i in src for l in c.p[i]["text"].split("\n")]
    if any(cell_value(v) is None for r in rows for v in r["values"]):
        return False
    for k in range(len(cols)):
        need = [x for r in rows for x in signed(str(r["values"][k]))]
        if len(need) < 3 or not any(in_order(need, l) for _, l in lines):
            return False
    for r in rows:
        keep_row(c, r, [str(v) for v in r["values"]], [i for i in r["src"] if i in src] or src)
    return True


def in_crore(x):
    """Readers think in crore: 'Rs. 10,786.70 lakh' -> 'Rs. 107.87 crore'. Small amounts stay as printed."""
    if isinstance(x, dict):
        return {k: v if k in ("src", "pages", "rows", "columns") else in_crore(v) for k, v in x.items()}
    if isinstance(x, list):
        return [in_crore(v) for v in x]

    def change(m):
        v = float(m[2].replace(",", ""))
        return f"{m[1]}{v / 100:,.2f} crore" if v >= 100 else m[0]
    return re.sub(r"((?:₹|\bRs\.?|\bINR)\s*)(\d[\d,]*(?:\.\d+)?)\s*lakhs?\b", change, x, flags=re.I) if isinstance(x, str) else x


def keep_row(c, row, values, src):
    row.update(values=values, src=src, pages=sorted({c.p[i]["page"] for i in src}))
    return True


MONEY_UNIT = (("INR billion", 1, r"b(?:n|ns|illions?)"), ("INR crore", 1, r"crores?|crs?"), ("INR lakh", .01, r"lakhs?|lacs?"), ("INR million", .1, r"m(?:n|ns|illions?)"))
WHEN = re.compile(r"(?:Q[1-4]|H[12]|9M)?\W{0,2}FY\W{0,2}(?:20)?\d\d", re.I)


def money_unit(text):
    """"P&L (₹ bn)" -> "INR billion". Empty when the text names no unit, or more than one."""
    found = [name for name, _, rx in MONEY_UNIT if re.search(rf"(?:₹|\bRs\b\.?|\bINR\b)\s*(?:in\s+)?(?:{rx})\b", text, re.I)]
    return found[0] if len(found) == 1 else ""


def printed_metrics(pages):
    """Revenue, EBITDA and profit from the tables of a presentation, read by code only: no model, no cost. pages: [(page, text)]
    It takes one simple shape and nothing else: a line of periods, then a name, then exactly one amount per column."""
    margins = dict(ebitda_margin=r"ebitda (?:margin|%)", pat_margin=r"(?:pat|net profit) (?:margin|%)")      # the company's own rate comes before one that code works out
    out, amount = [], re.compile(r"\(?-?\d[\d,]*(?:\.\d+)?\)?%?|\(\d[\d,.]*%\)|[-\u2013]")
    for page, text in pages:
        unit, both = money_unit(text), [b for b in ("standalone", "consolidated") if re.search(b, text, re.I)]
        if not unit:
            continue
        cells = [c.strip() for l in text.split("\n") for c in l.split(" | ") if c.strip()]
        n = 0
        while n < len(cells):
            cols = []
            while n < len(cells) and (WHEN.fullmatch(cells[n]) or cols and re.fullmatch(r"qoq|yoy|q-o-q|y-o-y|change|growth", cells[n], re.I)):
                cols.append(cells[n])
                n += 1
            if len([c for c in cols if WHEN.fullmatch(c)]) < 2:
                n += not cols
                continue
            name = []
            while n < len(cells) and not WHEN.fullmatch(cells[n]):
                if not amount.fullmatch(cells[n]):
                    name.append(cells[n])
                    n += 1
                    continue
                row = []
                while n < len(cells) and amount.fullmatch(cells[n]):
                    row.append(cells[n])
                    n += 1
                label, name = " ".join(name), []
                rate = next((k for k, rx in margins.items() if re.fullmatch(rf"(?:{rx})\W*(?:\(\W*(?:in )?%\W*\))?\W*", label, re.I)), None)
                named = [c for c in cols if WHEN.fullmatch(c)]
                if rate and len(row) in (len(cols), len(named)):      # the change column of a margin is often printed as "290 bps", or not at all
                    share = {(c[:1].upper(), period_index(c)): cell_value(v) for c, v in zip(cols if len(row) == len(cols) else named, row) if WHEN.fullmatch(c) and "%" in v}
                    for (kind, when), v in share.items():
                        c = next(c for c in named if (c[:1].upper(), period_index(c)) == (kind, when))
                        out.append(dict(metric=rate, basis=both[0] if len(both) == 1 else "unspecified", period=c, value=v, unit="%", prior=share.get((kind, when - 4)), yoy_pct=None, src=[], pages=[page]))
                    continue
                key = next((k for k, rx in METRIC_NAMES.items() if re.fullmatch(rf"(?:{rx})\W*(?:\((?:pat|pbt)\))?", label, re.I)), None)
                key = key or ("pat" if re.fullmatch(r"consolidated (?:net )?profit", label, re.I) else None)      # how HDFC Bank names it
                if not key or len(row) != len(cols):
                    continue
                at = {(c[:1].upper(), period_index(c)): cell_value(v) for c, v in zip(cols, row) if WHEN.fullmatch(c) and "%" not in v}
                for n_col, (c, v) in enumerate(zip(cols, row)):
                    after = next(((x, y) for x, y in zip(cols[n_col + 1:], row[n_col + 1:]) if not WHEN.fullmatch(x)), ("", ""))      # Q2 FY27 | Q2 FY26 | YoY: the growth as the company prints it
                    pair = [period_index(x) for x in cols[n_col + 1:n_col + 2] if WHEN.fullmatch(x)] == [(period_index(c) or 0) - 4]
                    told = cell_value(after[1]) if pair and re.fullmatch(r"yoy|y-o-y|change|growth", after[0], re.I) and "%" in after[1] else None
                    if WHEN.fullmatch(c) and at.get((c[:1].upper(), period_index(c))):
                        out.append(dict(metric=key, basis=both[0] if len(both) == 1 else "unspecified", period=c, value=at[c[:1].upper(), period_index(c)], unit=unit, prior=at.get((c[:1].upper(), period_index(c) - 4)), yoy_pct=told, src=[], pages=[page]))
    return out


def table_metrics(tables):
    """Turn checked results rows into metrics, so the same quality rule works on a presentation.
    Net sales and revenue from operations are two different lines. If both are printed, each keeps its own name."""
    out, sales = [], re.compile(r"\W*(?:net )?sales\b(?!.{0,6}from operation)", re.I)
    full = {(t["basis"], c) for t in tables for r in t["rows"] for c, x in zip(t["columns"], r["values"])
            if "%" not in r["label"] and not sales.match(r["label"]) and re.match(METRIC_NAMES["revenue"], r["label"].strip(), re.I) and cell_value(x)}
    for t in tables:
        when = [period_index(x) for x in t["columns"]]
        for r in t["rows"]:
            kind = row_unit(t, r)
            kind = "INR billion" if re.fullmatch(r"(?:INR|Rs\.?|₹)\s*b(?:n|illion)", kind, re.I) else kind      # banks report in billions
            size = {"INR lakh": .01, "INR crore": 1, "INR million": .1, "INR billion": 1}.get(kind)
            if not size:
                continue
            name = next((k for k, rx in METRIC_NAMES.items() if re.match(rx, r["label"].strip(), re.I)), None)
            if name in ("pat", "pbt") and re.search(r"\bexcl|\bexcluding\b", r["label"], re.I):
                continue                             # "Profit after tax (excl. treasury gains)" is another figure
            if name == "pbt" and re.search(r"before (?:(?!after).){0,40}?(?:share (?:of|in)\b|exceptional)", r["label"], re.I):
                continue                             # a subtotal: the final profit before tax stands further down
            v = [None if "%" in x else cell_value(x) for x in r["values"]]
            for i, p in enumerate(when) if name and "%" not in r["label"] else ():
                if name in ("revenue", "net_sales"):
                    name = "net_sales" if sales.match(r["label"]) and (t["basis"], t["columns"][i]) in full else "revenue"
                if p and v[i]:
                    j = next((j for j, q in enumerate(when) if q == p - 4 and t["columns"][j][:1] == t["columns"][i][:1]), None)
                    m = dict(metric=name, basis=t["basis"], period=t["columns"][i], value=v[i] * size, unit="INR billion" if kind == "INR billion" else "INR crore", prior=None if j is None or not v[j] else v[j] * size, yoy_pct=None, src=r["src"], pages=r["pages"])
                    first = next((x for x in out if (x["metric"], x["period"], x["basis"]) == (name, m["period"], m["basis"])), None)
                    if not first:
                        out.append(m)
                    elif first["value"] == m["value"] and m["prior"] is not None:      # another table repeats it: does it give the same figure for last year?
                        given = {x for x in (*first.get("priors", ()), first["prior"], m["prior"]) if x is not None}
                        first.update(priors=sorted(given), conflict="Last year's figure is given as " + " and ".join(f"{x:g}" for x in sorted(given)) + ", so no growth is shown") if len(given) > 1 else first.update(prior=m["prior"])
    out = settled(out)
    add_margins(out)
    return out


def real_value(tile, tables):
    """A box that says "Total debt/OPBDITA: Above 1.0x" shows ICRA's limit as if it were the company's figure. Show the figure."""
    if not re.match(r"\W*(?:above|below|over|under|more than|less than|greater than|exceed\w*|[<>])", str(tile.get("value")), re.I):
        return tile
    same = lambda t: re.sub(r"opbdit\b", "opbdita", re.sub(r"\(.*?\)|\s", "", str(t).lower()))
    for t in tables:
        for r in t["rows"]:
            if same(r["label"]) == same(tile["label"]) and re.search(r"\d", r["values"][-1]):
                return dict(tile, value=r["values"][-1] + ("" if "%" in r["values"][-1] else "x"), tone="", note=f"{t['columns'][-1]}. {tile['label']}: {tile['value'][0].lower() + tile['value'][1:]} for long is a limit in this report.",
                            src=sorted({*r["src"], *tile["src"]}), pages=sorted({*r["pages"], *tile["pages"]}))
    return None


def total_gap(t):
    """Do the rows add up to the printed total? If not, a row is missing, and the reader must know."""
    total = next((r for r in t["rows"] if re.match(r"\W*(?:grand )?total\W*$", r["label"], re.I)), None)
    parts, out = [r for r in t["rows"] if r is not total], []
    if not total or not parts:
        return ""
    for n, name in enumerate(t["columns"]):
        want, have = cell_value(total["values"][n]), [cell_value(r["values"][n]) for r in parts]
        if want and re.search(r"\d", total["values"][n]) and None not in have and abs(sum(have) - want) > max(.02 * len(have), .001 * abs(want)):
            out.append(f"{name}: the rows shown add up to {sum(have):,.2f}, the printed total is {want:,.2f}")
    return "Not complete. " + ". ".join(out) + ". At least one row is missing here, so check the PDF." if out else ""


def analyse_doc(doc, model):
    if doc["kind"] == "results" and doc.get("scans"):
        doc = read_pictures(doc, model)
    prompt = DOC_RULES % FOCUS[doc["kind"]]
    if doc["kind"] == "order":                       # three pages do not need five takeaways
        prompt = prompt.replace("exactly 5\n", "2 or 3\n").replace("3 to 6 themes, 2 to 5 bullets each", "1 or 2 themes, 2 to 4 bullets each")
    if doc.get("sheets"):
        prompt = prompt.replace("Tables needed: the full results table with every period printed, line by line; segment table; balance sheet and cash flow lines if present", "Tables needed: none. Code shows the results, balance sheet and cash flow already. A ? is a number that could not be read: never guess it")
    text = f"DOCUMENT TYPE: {KINDS[doc['kind']]}\n" + as_text(doc["passages"])
    shape = lambda d: all(isinstance(d.get(k), list) for k in ("takeaways", "tables", "sections"))
    raw, c = model.ask(prompt, text, shape, 20000), Checker(doc["passages"])
    b = dict(kind=doc["kind"], company=str(raw.get("company") or "").strip(), period=str(raw.get("period") or ""), date=str(raw.get("date") or ""),
             pages=doc["pages"], used=doc["used"], hidden=doc["hidden"], images=doc["images"], statements=doc["statements"], reader=4)      # 4 = scanned numbers and their headings were checked twice, see chat_pdfs.READ_TWICE. 2 = reads badly garbled scans and two-page annual reports
    if not b["company"] or squash(b["company"])[:8] not in squash(" ".join(doc["texts"].values())):
        raise ValueError("The company name could not be confirmed in the PDF.")
    b["card"] = [x for x in listed(raw, "card")[:3] if c.proof(x, x.get("text"))]
    b["tiles"] = [x for x in listed(raw, "tiles")[:3] if c.proof(x, f"{x.get('label')}: {x.get('value')}. {x.get('note') or ''}")]
    b["takeaways"] = [x for x in listed(raw, "takeaways")[:5] if c.proof(x, f"{x.get('lead')}: {x.get('text')}")]
    b["new"] = new_things(c, raw, False)
    b["sections"] = [dict(title=str(s.get("title") or "More"), bullets=[x for x in listed(s, "bullets")[:6] if c.proof(x, f"{x.get('lead')}: {x.get('text')}")]) for s in listed(raw, "sections")[:7]]
    b["plans"] = [x for x in listed(raw, "plans")[:10] if c.proof(x, f"{x.get('promise', '')} {x.get('timeline') or ''}")]
    b["flags"] = [x for x in listed(raw, "flags")[:6] if c.proof(x, x.get("text"))]
    b["tables"] = []
    for t in listed(raw, "tables")[:10]:
        cols = t.get("columns")
        if isinstance(cols, list) and cols:
            rows = listed(t, "rows") if turned(c, t) else [r for r in listed(t, "rows") if row_ok(c, r, cols)]
            b["tables"].append(dict(title=str(t.get("title") or "Numbers"), unit=str(t.get("unit") or ""), basis=t.get("basis") if t.get("basis") in ("standalone", "consolidated") else "unspecified",
                                    columns=[str(x) for x in cols], rows=rows))

    if doc["kind"] == "rating":
        b["period"] = ""                             # a rating belongs to its date. FY26 are only the figures in it
        for key in ("card", "flags", "takeaways"):
            b[key] = [x for x in b[key] if history_claim_ok(f"{x.get('lead') or ''}: {x['text']}", doc["passages"]) or c.reject(x["text"], "the rating history shows another year")]
        for sec in b["sections"]:
            sec["bullets"] = [x for x in sec["bullets"] if history_claim_ok(f"{x['lead']}: {x['text']}", doc["passages"]) or c.reject(x["text"], "the rating history shows another year")]
        b["tiles"] = [y for x in b["tiles"] for y in [real_value(x, b["tables"])] if y]
    for x in (b["card"] + b["tiles"] + b["takeaways"] + [y for sec in b["sections"] for y in sec["bullets"]]) if doc.get("sheets") else ():
        words = " ".join(str(x.get(k) or "") for k in ("lead", "label", "text", "value", "note"))
        full = {f"{100 * e['with'] / e['revenue']:.1f}" for e in doc["ebitda"] if e["revenue"]} | {f"{e['with']:,.2f}" for e in doc["ebitda"]}
        bare = {f"{100 * e['without'] / e['revenue']:.1f}" for e in doc["ebitda"] if e["revenue"]} | {f"{e['without']:,.2f}" for e in doc["ebitda"]}
        said = set(re.findall(r"\d[\d,]*\.\d+", words))
        if "ebitda" in words.lower() and "other income" not in words.lower() and said & (full - bare):
            key = "text" if x.get("text") else "note"
            x[key] = f"{str(x.get(key) or '').rstrip('. ')} (with other income)" + ("" if x in b["card"] else ".")
    b["scans"] = doc.get("scans") or []
    if doc.get("sheets"):                            # what the pictures really say, for questions about this PDF
        b["read_texts"], b["ebitda"] = {str(n): t for n, t in doc["texts"].items()}, doc["ebitda"]
    if doc["kind"] == "order":
        b["period"] = ""
        everything = " ".join(doc["texts"].values())
        for x in b["tiles"]:
            if re.search(r"inclusive of (?:all )?(?:taxes|gst)|including (?:taxes|gst)", everything, re.I) and MONEY.search(str(x.get("value"))) and "tax" not in f"{x['value']} {x.get('note')}".lower():
                x["note"] = f"{str(x.get('note') or '').rstrip('. ')}. Includes tax.".lstrip(". ")
    todo = [(x, plain(x["text"])) for k in ("card", "flags") for x in b[k]]
    todo += [(x, f"{x['label']}: {x['value']}. {x.get('note') or ''}") for x in b["tiles"]]
    todo += [(x, plain(f"{x['lead']}: {x['text']}")) for x in b["takeaways"] + [y for s in b["sections"] for y in s["bullets"]]]
    todo += [(x, new_claim(x)) for x in b["new"]]
    todo += [(x, f"Plan: {x['promise']} | Timeline: {x['timeline']}") for x in b["plans"]]
    todo += [(r, f"Table '{t['title']}' ({t['unit']}, {t['basis']}) row {r['label']}: " + "; ".join(f"{a} = {v}" for a, v in zip(t["columns"], r["values"]))) for t in b["tables"] for r in t["rows"]]
    for n, why in second_opinion(model, [(t, x["src"]) for x, t in todo], doc["passages"], whole_pages=True).items():
        c.reject(todo[n][1], why)
        todo[n][0]["bad"] = True
    for holder, key in [(b, k) for k in ("card", "tiles", "takeaways", "new", "plans", "flags")] + [(s, "bullets") for s in b["sections"]] + [(t, "rows") for t in b["tables"]]:
        holder[key] = [x for x in holder[key] if not x.get("bad")]
    b["sections"], b["tables"] = [s for s in b["sections"] if s["bullets"]], [t for t in b["tables"] if t["rows"]]
    if doc.get("sheets"):                            # after the second opinion: these were read twice and fit their totals
        b["tables"] = [x["table"] for x in doc["sheets"]]
        first = b["tables"][0]
        mine = [x for x in doc["ebitda"] if x["basis"] == first["basis"]]
        if mine:
            show = lambda f: [f(x) for x in mine]
            row = lambda label, values: dict(label=label, values=values, src=first["rows"][0]["src"], pages=first["rows"][0]["pages"])
            b["tables"].insert(1, dict(title=f"EBITDA ({first['basis']})", unit="INR crore", basis=first["basis"], columns=show(lambda x: x["period"]), gap="",
                proof=("" if any("ebitda" in t.lower() and any(f"{x['without']:,.2f}" in t or f"{x['without']:.2f}" in t for x in mine) for t in doc["texts"].values()) else "The filing does not print EBITDA. ") + "Code adds finance costs and depreciation back to the profit before tax and one-time items.",
                rows=[row("EBITDA without other income", show(lambda x: f"{x['without']:,.2f}")), row("Margin on revenue", show(lambda x: f"{100 * x['without'] / x['revenue']:.1f}%" if x["revenue"] else "-")),
                      row("EBITDA with other income", show(lambda x: f"{x['with']:,.2f}")), row("Margin with other income, on revenue", show(lambda x: f"{100 * x['with'] / x['revenue']:.1f}%" if x["revenue"] else "-"))]))
    for t in b["tables"]:
        t["gap"] = t.get("gap") or total_gap(t) if doc["kind"] == "rating" else t.get("gap") or ""
    b["metrics"] = [m for x in doc["sheets"] for m in x["metrics"]] if doc.get("sheets") else table_metrics(b["tables"]) if doc["kind"] in ("presentation", "results") else []
    period = b["period"] if b["period"][:1].upper() == "Q" and period_index(b["period"]) else None
    b["result"] = result_quality(b["metrics"], period) if period else None
    shown = json.dumps([b[k] for k in ("card", "tiles", "takeaways", "new", "sections", "plans", "flags", "tables")], ensure_ascii=False)
    b["sheets_full"] = full_statements(doc) if doc["kind"] == "annual_report" else []
    b["rows"], b["said"] = leftovers(doc, " ".join(plain(x) for x in re.findall(r'"((?:[^"\\]|\\.)*)"', shown)))
    look = {n: t for n, t in doc["texts"].items() if n in doc["used"]}
    for k in ("card", "tiles", "takeaways", "new", "sections", "plans", "flags"):
        b[k] = in_crore(b[k])
    if doc["kind"] == "annual_report":
        b = exact_basis(doc, b)
    b["skipped"] = [(name, next(n for n, t in look.items() if re.search(rx, t, re.I | re.S))) for name, (rx, mine) in NEEDED.items()
                    if any(re.search(rx, t, re.I | re.S) for t in look.values()) and not re.search(mine, shown, re.I)]
    b["withheld"] = c.withheld
    return b
