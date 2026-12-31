"""The number engine: exact company figures, comparisons and arithmetic. It never calls a model.

Figures come in already checked: copied from a PDF, matched to the page by code, and read again by a second model call.
This file finds the figure that answers the question, calculates, and always shows how.

It only takes questions that are purely about company-wide figures. If any word is left over ("solar revenue", "why did
profit fall", "profit before one-offs"), understand() returns None and the question goes to LangGraph in the user's own
words. So nothing is ever dropped from a question silently.
"""
import re
from decimal import Decimal

from shared.text_tools import one_figure

NAMES = {"revenue": "Revenue", "total_income": "Total income", "gross_margin": "Gross margin", "ebitda": "EBITDA", "ebitda_margin": "EBITDA margin",
         "pbt": "Profit before tax", "pat": "Profit after tax", "pat_margin": "PAT margin", "eps": "EPS", "net_sales": "Net sales", "order_book": "Order book", "debt": "Debt", "capex": "Capex"}
KEY = ["revenue", "ebitda", "ebitda_margin", "pbt", "pat"]
ADDS_UP = {"revenue", "net_sales", "total_income", "ebitda", "pbt", "pat", "capex"}      # quarters of these add up to a half year or a year
METRICS = [                                          # the most specific name first
    ("ebitda_margin", r"\b(?:ebitda|ebidta|operating)[ -]margins?\b"), ("pat_margin", r"\b(?:pat|net|net profit|profit)[ -]margins?\b"), ("gross_margin", r"\bgross[ -]margins?\b"),
    ("ebitda_margin", r"\bmargins?\b"), ("pbt", r"\bpbt\b|\bprofits? before tax(?:es)?\b"), ("pat", r"\bpat\b|\bprofits? after tax(?:es)?\b|\bnet profits?\b|\bbottom ?-?line\b"),
    ("ebitda", r"\bebitda\b|\bebidta\b"), ("total_income", r"\btotal income\b"), ("net_sales", r"\bnet sales\b"), ("revenue", r"\brevenues? from operations?\b|\brevenues?\b|\bsales\b|\btop ?-?line\b|\bturnover\b"),
    ("eps", r"\b(?:basic )?eps\b|\b(?:basic )?earnings? per share\b"), ("order_book", r"\border ?-?book\b|\border backlog\b"), ("capex", r"\bcapex\b|\bcapital (?:expenditure|spending)\b"),
    ("debt", r"\bdebt\b|\bborrowings?\b"), ("pat", r"\bprofits?\b")]
EARNED = r"\bhow much (?:money )?(?:did|do|does|has|have|had) (?P<who>(?:\w+ ){0,5}?)(?:make|made|earn|earned)\b|\bhow much (?:money )?(?:was|were) (?:made|earned)\b|\bearnings\b(?! per| call)"
HEADLINE = r"\b(?:key|main|headline|financial|important)\s+(?:numbers|figures|results|metrics|performance)\b|\bfinancials\b|\bresults\b|\bnumbers\b"
GROWTH = r"\b(?:grow|grew|grown|growing|growth|change|changed|changes|increase|increased|rise|rose|risen|fall|fell|fallen|decline|declined|decrease|decreased|drop|dropped|up|down|higher|lower|compare|compared|comparison|versus|vs|against|difference)\b"
FILLER = set("""a an the of in for and or to by at on from with than is are was were be been did does do has have had it its their this that these those what whats which how much many
tell me show give please can could you i we us want know get find let see also too now then again just only exact exactly actual actually reported report reporting value amount figure figures
percent percentage pct rate crore crores cr rupees inr rs terms total overall company companys whole basis consolidated standalone both each every all quarter quarters quarterly half year years annual
call calls concall concalls pdf document documents table tabular format calculate calculated between over time trend end during per as so about there they them management said say make made earn earned post posted
compare compared comparison versus vs against difference same corresponding period periods last previous prior current latest recent""".split())
OWN_LABEL = re.compile(r"\b(?:sales|turnover|total revenues?|revenues? from operations?|reported)\b", re.I)      # may be a row of its own in the PDF
_SPECIAL = r"adjusted|underlying|normali[sz]ed|comparable|recurring|core|cash"
SPECIAL = {"ebitda": (_SPECIAL + r"|operational|operating|op\.?|pro ?forma", r"ebitda|ebidta"), "pat": (_SPECIAL, r"pat|profits? after tax|net profits?|profits?"),
           "revenue": (r"adjusted|underlying|comparable|core|organic", r"revenues?|sales|turnover"), "eps": (r"adjusted|cash|diluted|basic", r"eps|earnings? per share")}
QUOTE = re.compile(r"\b(?:say|says|said|state|states|stated|mention\w*|quote\w*)\b|\b(?:in|on|during) the (?:call|concall|transcript)\b", re.I)      # asks what was spoken, not what is true
ORDER = {"Q1": 1, "Q2": 2, "H1": 2, "Q3": 3, "9M": 3, "Q4": 4, "H2": 4, "FY": 4}
COUNT = {"two": 2, "2": 2, "both": 2, "three": 3, "3": 3, "four": 4, "4": 4, "five": 5, "5": 5}


def period(label):
    m = re.search(r"(?:\b(Q[1-4]|H[12]|9M)\W*)?(?:&\W*H[12]\W*)?FY\W*(?:20)?(\d\d)(?:\s*[-/]\s*(?:20)?(\d\d)\b)?", str(label or ""), re.I)
    return ((m[1] or "FY").upper(), int(m[3] or m[2])) if m else None


def label(p):
    return f"FY{p[1]:02d}" if p[0] == "FY" else f"{p[0]} FY{p[1]:02d}"


def order(p):
    return p[1] * 4 + ORDER[p[0]], p[0] in ("H1", "9M", "H2", "FY")


def before(p):
    """The quarter before this one."""
    n = int(p[0][1])
    return (f"Q{n - 1}", p[1]) if n > 1 else ("Q4", p[1] - 1)


def tidy(question):
    q = " ".join(str(question).casefold().replace("’", "'").replace("&", " and ").split())
    nth = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4}
    q = re.sub(r"\b(first|1st|second|2nd|third|3rd|fourth|4th)\s+(quarter|qtr|half)\b", lambda m: ("h" if m[2] == "half" else "q") + str(nth[m[1]]), q)
    q = re.sub(r"\b(?:nine|9)[ -]months?\b", "9m", q)
    q = re.sub(r"\bhalf[ -]?year(?:ly)?\b", "h1", q)
    q = re.sub(r"\bqoq\b|\bq-o-q\b|\bquarter[ -](?:on|over)[ -]quarter\b|\bsequential(?:ly)?\b", " previous quarter growth ", q)
    q = re.sub(r"\byoy\b|\by-o-y\b|\byear[ -](?:on|over)[ -]year\b", " a year ago growth ", q)
    return re.sub(r"'s\b", "", q)


def take_periods(q):
    """Finds every period in the question and removes it. Returns the rest of the text and what was found."""
    found, spots = dict(periods=[], prev=False, last_year=False, each=None), []

    def keep(kind, year):
        def swap(m):
            spots.append((m.start(), kind(m), year(m)))
            return " " * len(m[0])                   # same length, so the order of the periods is kept
        return swap
    yy = lambda a, b=None: int(b or a)
    q = re.sub(r"\bfy\W{0,2}(?:20)?(\d\d)\s*(q[1-4]|h[12]|9m)\b", keep(lambda m: m[2].upper(), lambda m: yy(m[1])), q)
    q = re.sub(r"\b(q[1-4]|h[12]|9m)\s*(?:of\s+)?(?:fy\W{0,2}(?:20)?(\d\d)(?:\s*[-/]\s*(?:20)?(\d\d)\b)?|20(\d\d)\b|'(\d\d)\b)", keep(lambda m: m[1].upper(), lambda m: yy(m[2] or m[4] or m[5], m[3])), q)
    q = re.sub(r"\b(q[1-4]|h[12]|9m)\b", keep(lambda m: m[1].upper(), lambda m: None), q)
    q = re.sub(r"\bfy\W{0,2}(?:20)?(\d\d)(?:\s*[-/]\s*(?:20)?(\d\d)\b)?", keep(lambda m: "FY", lambda m: yy(m[1], m[2])), q)
    q = re.sub(r"\b(?:full|whole|entire|complete)[ -]year\b", keep(lambda m: "FY", lambda m: None), q)

    def flag(name, rx):
        nonlocal q
        hit = re.search(rx, q)
        q = re.sub(rx, " ", q)
        return hit
    if flag("last_year", r"\b(?:the )?(?:same|corresponding) (?:quarter|period|half|h1|time)(?: of| in)?(?: the)?(?: (?:last|previous|prior) (?:financial |fiscal )?year)?\b|\b(?:a |one )?year (?:ago|earlier|back|before)\b"):
        found["last_year"] = True
    plain_last_year = flag("last_year", r"\b(?:the )?(?:last|previous|prior) (?:financial |fiscal )?year\b")
    many = flag("each", r"\b(?:the )?(?:last|past|previous|recent|all|both|these|each|every)?\s*(?:the )?(two|three|four|five|2|3|4|5|both|few|all)?\s*(?:quarters|calls|concalls|transcripts)\b|\bover time\b|\btrend\b|\b(?:each|every|both) (?:quarter|call)s?\b|\bquarter by quarter\b")
    if many:
        found["each"] = COUNT.get(many[1] or "", 2 if "both" in many[0] else 0)
    if flag("prev", r"\b(?:the )?(?:last|previous|prior|preceding|earlier) (?:quarter|qtr|call|concall)\b"):
        found["prev"] = True
    if flag("this", r"\b(?:this|the|current|latest|most recent|recent) (?:quarter|qtr|call|concall)\b"):
        spots.append((len(q), "THIS", None))
    if plain_last_year:
        if spots or found["prev"] or found["each"] is not None or re.search(GROWTH, q):
            found["last_year"] = True
        else:
            spots.append((0, "FY", None))            # "what was revenue last year?" means the last full year
    spots.sort(key=lambda s: s[0])
    years = [y for _, _, y in spots]
    for n, (_, kind, year) in enumerate(spots):      # "Q1 and Q2 FY27": the year belongs to both
        if kind != "THIS" and year is None:
            year = next((y for y in years[n + 1:] if y), None) or next((y for y in reversed(years[:n]) if y), None)
        found["periods"].append((kind, year))
    return q, found


def without_company(q, company):
    words = re.findall(r"[a-z0-9]+", str(company or "").casefold())
    words = words[1:] if words[:1] == ["the"] else words
    for n in range(len(words), 0, -1):               # "tata power company limited", then "tata power", then "tata"
        q = re.sub(r"\b(?:the )?" + r"\W+".join(map(re.escape, words[:n])) + r"\b", " ", q)
    return q


def leftover(q, more=()):
    """The words that carry a meaning this engine does not handle."""
    return [w for w in re.findall(r"[a-z0-9][a-z0-9.+/-]*", q) if w.strip(".-/") not in FILLER and w.strip(".-/") not in more]


# Hindi words in Latin letters. Each one is translated, never ignored: "solar ka munafa" still has the word solar in it
HINDI = {r"kitn[aie]": "how much", r"badh[aei]+": "grow", r"(?:gir[ai]|ghat[ai])": "fall", r"munaf[ae]": "profit", r"bikri": "revenue", r"pichl[aei]": "last", r"timahi": "quarter", r"saal": "year",
         r"(?:ka|ki|ke|ko)": "of", r"(?:mein|mei|main)": "in", r"kya": "what", r"(?:hai|hain|hua|hui|hue|tha|thi|raha|rahi)": "is", r"aur": "and", r"bata(?:o|iye)": "tell", r"karo|kijiye": "please"}
IS_HINDI = re.compile(r"\b(?:kitn[aie]|badh[aei]+|munaf[ae]|pichl[aei]|timahi|kya|hai|hain|hua|hui|tha|thi|batao|bataiye)\b", re.I)


def translated(question):
    if IS_HINDI.search(question):
        for rx, word in HINDI.items():
            question = re.sub(rf"\b(?:{rx})\b", word, question, flags=re.I)
    return question


def understand(question, company="", frame=None):
    """What exactly is asked, or None if this is not purely a question about company figures."""
    question = translated(question)
    q = without_company(tidy(question), company)
    basis = next((b for b in ("consolidated", "standalone") if b in q), None)
    metrics, other_name = [], ""
    for name, rx in METRICS:
        if re.search(rx, q):
            metrics.append((re.search(rx, q).start(), name))
            if name == "revenue" and "revenue" not in q:
                other_name = re.search(rx, q)[0]
            q = re.sub(rx, lambda m: " " * len(m[0]), q)
    metrics = list(dict.fromkeys(n for _, n in sorted(metrics)))
    if not metrics and re.search(EARNED, " ".join(q.split())):      # "how much money did they make?" means profit after tax. Say so in the answer
        metrics, other_name, q = ["pat"], "money made", re.sub(EARNED, lambda m: f" {m['who'] or ''} ", " ".join(q.split()))      # who made it stays: "the Mundra plant" is not the company
    q, when = take_periods(q)
    growth = bool(re.search(GROWTH, q))
    q = re.sub(GROWTH, " ", q)
    headline = not metrics and bool(re.search(HEADLINE, q))
    if headline:
        metrics, q = list(KEY), re.sub(HEADLINE, " ", q)
    if leftover(q):
        return None
    asked = bool(when["periods"] or when["prev"] or when["last_year"] or when["each"] is not None)
    if not metrics:
        if not frame or not (asked or growth or basis):       # "what about Q1?", "what about standalone?" and "how much did it grow?" only make sense after a number question
            return None
        metrics = list(frame["metrics"])
        headline = bool(frame.get("headline"))
    if not asked and frame and re.match(r"\W*(?:and|what about|how about|how much|what was it|did it)\b", tidy(question)) or (
            asked and frame and not when["periods"] and when["each"] is None and re.match(r"\W*(?:and|what about|how about)\b", tidy(question))):      # "And in the same quarter last year?"
        when = dict(when, periods=[tuple(p) for p in frame["periods"]])
    if not basis and frame and not re.search(r"\bwhat (?:was|is|were|are)\b", tidy(question)):      # a follow-up keeps talking about the same accounts
        basis = frame.get("basis")
    # "And in the same quarter last year?" after a figure asks for that older figure. "Compare it with last year" asks for both
    back = bool(frame) and when["last_year"] and not growth and bool(re.match(r"\W*(?:and|what about|how about)\b", tidy(question)))
    when = dict(when, last_year=when["last_year"] and not back)
    return dict(metrics=metrics, basis=basis, back=back, growth=growth or when["last_year"], headline=headline, other_name=other_name, quote=bool(QUOTE.search(question)), **when)


def resolve(r, active, quarters):
    """The periods that are meant, oldest first. active = the quarter being discussed, quarters = every call in the chat."""
    have = sorted({q for q in quarters if q and q[0][0] == "Q"}, key=order)
    newest = max(have + [active] if active else have, key=order, default=None)
    if not newest:
        return []
    active = active or newest
    out = []
    for kind, year in r["periods"]:
        if kind == "THIS":
            out.append(active)
        elif year:
            out.append((kind, year))
        else:                                        # no year given: the most recent one that has already ended
            out.append((kind, next(y for y in range(newest[1], 0, -1) if order((kind, y))[0] <= order(newest)[0])))
    if r["each"] is not None and len(set(out)) < 2:
        out += have[-r["each"]:] if r["each"] else have
    if not out:
        out = [active]
    if r["prev"] and len(set(out)) == 1 and out[0][0][0] == "Q":
        out = [before(out[0])] + (out if r["growth"] or r["periods"] else [])
    if r.get("back"):
        out = [(kind, year - 1) for kind, year in out]
    return sorted(set(out), key=order)


def exact(v):
    """Decimal, as the project rules ask: 38784 - 19886 must never become 18897.999999."""
    return None if v is None else Decimal(str(round(v, 6)))


def same(a, b):
    return abs(a - b) <= max(abs(b) / 200, Decimal("0.011"))


def at_page(f):
    return f" (p. {f['page']})" if f.get("page") else ""


def two_figures(facts):
    """"₹100 crore in the call but ₹110 crore in the presentation", or None if they all give the same figure for last year, exact or rounded."""
    facts = sorted((x for x in facts if x["prior"] is not None), key=lambda x: (x["prior"], x["source"]))
    if not facts or one_figure(x["prior"] for x in facts) is not None:
        return None
    return " but ".join(f"{show(x['prior'], x['unit'])} in the {x['source']}" for x in (facts[0], facts[-1]))


def slip(a, b):
    """The same digits, but 10 or 100 times apart: "19.5 billion" said for a printed 195.1 billion."""
    if a["unit"] != b["unit"] or a["unit"] == "%" or not a["value"] or not b["value"]:
        return False
    big, small_ = sorted((abs(a["value"]), abs(b["value"])), reverse=True)
    return any(abs(big / small_ / n - 1) <= Decimal("0.006") for n in (10, 100))


GREW = re.compile(r"\b(?:grow|grew|grown|growth|up|down|increas|decreas|declin|ris|rose|fell|fall|drop|higher|lower|jump|improv)\w*", re.I)
SPAN = re.compile(r"\b(?:h[12]|half|nine months?|9m|full[- ]year|annual|cagr)\b", re.I)


def other_rates(metric, value, stated, prior, passages, pages):
    """Every other growth rate that management gives right after this figure: "EBITDA was 91.49, up 5.17%". By code: [(rate, page)]
    The app cuts a speech into pieces, so the rate can stand in the next piece of the same speaker."""
    rx, out = next((r for m, r in METRICS if m == metric), None), []
    known = [x for x in (stated, (value / prior - 1) * 100 if prior and prior > 0 else None) if x is not None]
    if not rx or not known:
        return out
    order_ = list(passages.values())
    for n, p in enumerate(order_):
        if p["page"] not in pages or p["side"] != "MGMT":
            continue
        text, after = p["text"], order_[n + 1] if n + 1 < len(order_) else None
        if after and after["side"] == "MGMT" and after.get("speaker") == p.get("speaker"):
            text += " " + after["text"]
        found = [(m.start(), m.end(), name) for name, r in METRICS for m in re.finditer(r, text, re.I)]
        starts = sorted((a, name) for a, b, name in found if not any((c, d) != (a, b) and c <= a and b <= d for c, d, _ in found))      # "EBITDA margin" is not EBITDA
        for at, name in starts:
            if name != metric or at >= len(p["text"]):
                continue
            stop = min([s for s, other in starts if s > at and other != metric] + [at + 320])
            again = [s for s, other in starts if at < s < stop and other == metric]
            for s, end in zip(again, again[1:] + [stop]):      # "EBITDA up 11% to 16,090 (year) ... EBITDA up 10% to 4,216 (quarter)": two figures
                here = [float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*(?:\.\d+)?", text[s:end]) if x.strip(",")]
                if re.search(r"(?:Rs\.?|INR|₹)\s*\d|\d\s*crore", text[s:end], re.I) and not any(same(exact(abs(value)), exact(x)) for x in here):
                    stop = s
                    break
            part, crossed = text[at:stop], False
            amounts = [m for m in re.finditer(r"\d[\d,]*(?:\.\d+)?", part) if m[0].strip(",") and same(exact(abs(value)), exact(float(m[0].replace(",", ""))))]
            if not amounts:
                continue
            owner = max([s for s in again if s < at + amounts[0].start()], default=at) - at      # the mention that carries this amount
            for m in re.finditer(r"(-?\d+(?:\.\d+)?)\s*(?:%|per ?cent)", part, re.I):
                if m.start() < owner:
                    continue
                rate, near = float(m[1]), part[max(0, m.start() - 90):m.end() + 45]
                if at + m.start() >= len(p["text"]):      # in the next piece only the first rate can still belong to this figure
                    if crossed:
                        break
                    crossed = True
                between = part[min(m.start(), amounts[0].start()):max(m.start(), amounts[0].start())]
                if re.search(r"\bmargins?\b|\b(?:of|to) (?:total |net )?(?:sales|revenue)|basis points|\bbps\b", near, re.I) or SPAN.search(near) or not GREW.search(near):
                    continue
                if len(re.findall(r"(?<!Rs)(?<!No)\.\s+[A-Z]", between)) > 1:      # two sentences away: about something else
                    continue
                if all(abs(abs(rate) - abs(k)) >= .15 for k in known) and all(abs(rate - r) >= .01 for r, _ in out):
                    out.append((rate, p["page"] if at + m.start() < len(p["text"]) else after["page"]))
    return out


def rate_notes(metric, when, value, rates, others, basis="", ebitda=()):
    """Two rates for one figure are not always a contradiction: one can be against last year, the other against the quarter before.
    others: [(metric, period, value, basis)] of the same company. The amounts decide; what they cannot explain stays a conflict."""
    out, known = [], lambda b: b in ("consolidated", "standalone")
    for rate, page in rates:
        ago = before(when) if when[0][0] == "Q" else None
        fits = [(v, b) for m, p, v, b in others if m == metric and p == ago and v > 0 and abs((value / v - 1) * 100 - rate) <= .06 + .5 * (rate == int(rate))]
        old = next((x for x in fits if x[1] == basis), fits[0] if fits else None)
        if not old:
            out.append(f"Page {page} also says {rate:g}%, and it is not clear what that is compared with")
        elif known(basis) and known(old[1]) and basis != old[1]:
            same_ = next((a for b, w, a, *_ in ebitda if metric == "ebitda" and b == basis and w == ago), None) or next((v for m, p, v, b in others if m == metric and p == ago and b == basis), None)
            out.append(f"Page {page} also says {rate:g}%. That matches the change from {label(ago)} ({old[0]:g}), not from last year, and it mixes two bases: {value:g} is {basis}, {old[0]:g} is {old[1]}" + (f". Like for like ({basis}): {value:,.2f} against {same_:,.2f} in {label(ago)}, {(value / same_ - 1) * 100:+.1f}%" if same_ else ""))
        else:
            out.append(f"Page {page} also says {rate:g}%. That matches the change from {label(ago)} ({old[0]:g}), not from last year. The match is calculated, the PDF does not say it")
    return out


def match_basis(rows, ebitda):
    """A call often does not say "consolidated" or "standalone". The results PDF does. Find the call's own figures there, by code.
    rows: dicts with metric, period, basis, value, prior, sheet (True = from a results PDF). ebitda: [(basis, period, with other income, without, evidence ids)]"""
    pct = lambda now, old: f", {(now / old - 1) * 100:+.1f}%" if old and old > 0 else ""
    for f in rows:
        f.setdefault("found", "")
        if f["sheet"] or f.get("looked_up") or f["basis"] not in ("unspecified", "not stated"):
            continue
        f["looked_up"] = True
        v, p, notes = float(f["value"]), None if f["prior"] in (None, "") else float(f["prior"]), []
        near = lambda a, b: a is not None and b is not None and abs(a - b) < (.51 if b == int(b) and abs(b) >= 100 else .0051)
        if f["metric"] == "ebitda":
            year = (f["period"][0], f["period"][1] - 1)
            now, old = {b: (a, o, ids) for b, w, a, o, ids in ebitda if w == f["period"]}, {b: (a, o, ids) for b, w, a, o, ids in ebitda if w == year}
            hit, before_ = [b for b, x in now.items() if near(x[0], v)], [b for b, x in old.items() if near(x[0], p)]
            if hit:
                b = hit[0]
                line = f"This EBITDA includes other income. Without it, EBITDA is {now[b][1]:,.2f} crore"
                notes.append(line + (f" against {old[b][1]:,.2f} a year earlier{pct(now[b][1], old[b][1])}" if b in old else "") + f" ({b}, calculated from the results PDF)")
        else:
            sheet = {x["basis"]: x for x in rows if x["sheet"] and x["metric"] == f["metric"] and x["period"] == f["period"]}
            now, old = {b: float(x["value"]) for b, x in sheet.items()}, {b: float(x["prior"]) for b, x in sheet.items() if x["prior"] not in (None, "")}
            hit, before_ = [b for b, a in now.items() if near(a, v)], [b for b, a in old.items() if near(a, p)]
            if now and not hit:
                notes.append("The results PDF prints " + " and ".join(f"{a:,.2f} ({b})" for b, a in sorted(now.items())) + f". The {v:,.2f} said in the call is neither")
        if len(hit) == 1:
            f["basis"], f["found"] = hit[0], "results PDF"
            proof = list(now[hit[0]][2]) if f["metric"] == "ebitda" else list(sheet[hit[0]].get("ids") or [])
            if "ids" in f:                           # the answer uses the results PDF too, so it must show it
                f["ids"] = join(f["ids"], proof)
            if p is not None and before_ and hit[0] not in before_:
                notes.append(f"The call compares two bases: {v:g} is {hit[0]}, but last year's {p:g} is {before_[0]}" + ((f". Like for like ({hit[0]}): {a:,.2f} against {b:,.2f}{pct(a, b)}" for a, b in [(now[hit[0]][0], old[hit[0]][0]) if f["metric"] == "ebitda" else (now[hit[0]], old[hit[0]])]).__next__() if hit[0] in old else ""))
                f["prior"], f["stated"] = None, None      # a growth rate between two bases must not be used
                if f["metric"] == "ebitda" and hit[0] in old and "ids" in f:
                    f["prior"], f["prior_ids"] = old[hit[0]][0], proof
        f["conflict"] = ". ".join([f["conflict"]] * bool(f["conflict"]) + notes)
    return rows


def own_name(metric, value, text):
    """"Adjusted EBITDA was INR 77 crore": the word in front belongs to the figure, so it must be shown with it."""
    words, name = SPECIAL.get(metric.replace("ebitda_margin", "ebitda").replace("pat_margin", "pat"), (None, None))
    want = {round(abs(value) * f, 4) for f in (1, 100, 10)}
    for m in re.finditer(r"\d[\d,]*(?:\.\d+)?", text) if name else ():
        if round(float(m[0].replace(",", "")), 4) not in want:
            continue
        said = re.split(r"(?<![Oo]p\.)(?<!OP\.)(?<!Rs\.)(?<=[.?!])\s+(?=[A-Z])", " ".join(text[max(0, m.start() - 200):m.start()].split()))[-1]
        near = list(re.finditer(rf"\b(?:({words})\s+)?(?:(?:consolidated|standalone|net|reported|total)\s+)*(?:{name})\b", said, re.I))
        if near:
            word = (near[-1][1] or "").lower().rstrip(".")
            return "operating" if word == "op" else word
    return ""


class Table:
    """Every verified figure of one company, from every PDF in the chat.
    fact: metric, basis, period, value, unit, prior, stated, source, quarter, ids, prior_ids, special ("adjusted" or "")"""

    def __init__(self, facts):
        self.facts = [dict(f, value=exact(f["value"]), prior=exact(f["prior"]), stated=exact(f["stated"]), special=f.get("special") or "") for f in facts]

    def bases(self, metric, periods):
        near = {p for q in periods for p in (q, (q[0], q[1] + 1), ("H1", q[1]), ("9M", q[1]), ("FY", q[1]), ("Q1", q[1]), ("Q2", q[1]))}
        kinds = [metric] if not metric.endswith("_margin") else [metric, "revenue"]
        return {f["basis"] for f in self.facts if f["metric"] in kinds and f["period"] in near}

    def printed(self, metric, when, basis):
        """A figure as printed or spoken: first from the PDF of that very period, else from the newest PDF that repeats it."""
        rows = [f for f in self.facts if f["metric"] == metric and f["period"] == when and f["basis"] == basis]
        rows = [f for f in rows if not f["special"]] or rows      # plain EBITDA before adjusted EBITDA
        rank = lambda f: (f["quarter"] is not None and order(f["quarter"])[0] == order(when)[0], bool(f.get("filed")), order(f["quarter"])[0] if f["quarter"] else 0)
        rows.sort(key=rank, reverse=True)
        if rows:
            f = next((x for x in rows if not x.get("spoken") and slip(rows[0], x)), rows[0]) if rows[0].get("spoken") else rows[0]
            rows = [f] + [x for x in rows if x is not f]
            clash = [x for x in rows[1:] if x["unit"] == f["unit"] and x["special"] == f["special"] and not same(x["value"], f["value"])]
            peers = [x for x in rows if rank(x) == rank(f) and x["unit"] == f["unit"] and x["special"] == f["special"] and x["prior"] is not None and same(x["value"], f["value"])]
            two = two_figures(peers) if f["prior"] is not None else None
            if peers and not two and f["prior"] is not None:      # the same figure, rounded in one of them: the longer one, whichever was uploaded first
                exact_one = one_figure(x["prior"] for x in peers)
                best = min((x for x in peers if x["prior"] == exact_one), key=lambda x: x["source"])
                f = dict(f, prior=exact_one, prior_ids=f["prior_ids"] if f["prior"] == exact_one else best["prior_ids"])
            if two:                                  # two PDFs of equal weight give last year in two ways: no growth, whichever was uploaded first
                said = f"Last year's {NAMES[metric][0].lower() + NAMES[metric][1:] if metric in ('revenue', 'net_sales', 'total_income', 'pat', 'pbt') else NAMES[metric]} is {two}, so no growth is shown"
                f = dict(f, prior=None, prior_ids=[], stated=None, conflict=". ".join(x for x in (f.get("conflict"), said) if x))
            return dict(value=f["value"], unit=f["unit"], special=f["special"], ids=list(f["ids"]), prior=f["prior"], prior_ids=list(f["prior_ids"]), stated=f["stated"], source=f["source"], how="",
                        note=f"{NAMES[metric]} for {label(when)} is {show(f['value'], f['unit'])} in the {f['source']} but {show(clash[0]['value'], clash[0]['unit'])} in the {clash[0]['source']}." if clash else f"{NAMES[metric]}, {label(when)}: {f['conflict']}." if f.get("conflict") else "")
        later = [f for f in self.facts if f["metric"] == metric and f["period"] == (when[0], when[1] + 1) and f["basis"] == basis and f["prior"] is not None]
        later = [f for f in later if not f["special"]] or later
        if later:
            rank = lambda f: (order(f["quarter"])[0] if f["quarter"] else 0, bool(f.get("filed")))
            peers = [x for x in later if rank(x) == max(map(rank, later))]
            two = two_figures(peers)
            f = min((x for x in peers if two or x["prior"] == one_figure(y["prior"] for y in peers)), key=lambda x: (x["prior"], x["source"]))
            if two:
                return dict(value=f["prior"], unit=f["unit"], special=f["special"], ids=list(f["prior_ids"]), prior=None, prior_ids=[], stated=None, source=f["source"], how="", torn=True, note=f"The {label(when)} figure is last year's number, and it is {two}. Please check the pages.")
            return dict(value=f["prior"], unit=f["unit"], special=f["special"], ids=list(f["prior_ids"]), prior=None, prior_ids=[], stated=None, source=f["source"], how="", note=f"The {label(when)} figure is last year's number as given in the {f['source']}.")
        return None

    def find(self, metric, when, basis):
        """Printed, or calculated from two printed figures."""
        f = self.printed(metric, when, basis)
        if f:
            if f["prior"] is None and f["stated"] is None and when[1]:
                old = self.printed(metric, (when[0], when[1] - 1), basis)
                if old and not old.get("torn") and old["unit"] == f["unit"] and old["special"] == f["special"]:
                    f.update(prior=old["value"], prior_ids=old["ids"])
            return f
        if metric in ("ebitda_margin", "pat_margin"):
            top, sales = (self.printed(m, when, basis) or self.parts(m, when, basis) for m in (metric.split("_")[0], "revenue"))
            inside = lambda f: f" ({f['how']})" if f["how"] else ""
            if top and sales and top["unit"] == sales["unit"] and sales["value"] > 0:
                now, prior = top["value"] / sales["value"] * 100, None
                if None not in (top["prior"], sales["prior"]) and sales["prior"] > 0:
                    prior = top["prior"] / sales["prior"] * 100
                elif None not in (rate(top), rate(sales)) and min(rate(top), rate(sales)) > -100:      # from the two growth rates, as in the summary
                    prior = now * (1 + rate(sales) / 100) / (1 + rate(top) / 100)
                return dict(value=now, unit="%", special=top["special"], ids=join(top["ids"], sales["ids"]), stated=None, source="", note="", prior=prior, prior_ids=join(top["prior_ids"], sales["prior_ids"]),
                            how=f"{named(metric.split('_')[0], top['special'])} {show(top['value'], top['unit'])}{inside(top)} ÷ revenue {show(sales['value'], sales['unit'])}{inside(sales)}")
            return None
        return self.parts(metric, when, basis)

    def parts(self, metric, when, basis):
        """Q1 = H1 minus Q2, and so on. Only for amounts that add up, and only from printed figures."""
        kind, y = when
        ways = {"Q1": [("H1", "Q2", -1)], "Q2": [("H1", "Q1", -1)], "Q3": [("9M", "H1", -1)], "Q4": [("FY", "9M", -1)], "H1": [("Q1", "Q2", 1)], "H2": [("FY", "H1", -1)], "9M": [("H1", "Q3", 1)], "FY": [("9M", "Q4", 1), ("H1", "H2", 1)]}[kind]
        for a, b, sign in ways if metric in ADDS_UP else ():
            one, two = self.printed(metric, (a, y), basis), self.printed(metric, (b, y), basis)
            if not one or not two or one["unit"] != two["unit"] or one["special"] != two["special"] or not one["unit"].startswith("INR"):
                continue
            value = one["value"] + sign * two["value"]
            if sign < 0 and one["value"] <= two["value"] and metric in ("revenue", "total_income", "capex"):
                continue                             # a part cannot be bigger than the whole
            known = None not in (one["prior"], two["prior"])
            away = one["source"] != two["source"]
            say = lambda f, k: f"{label((k, y))} {show(f['value'], f['unit'])}" + (f" ({f['source']})" if away else "")
            return dict(value=value, unit=one["unit"], special=one["special"], ids=join(one["ids"], two["ids"]), prior=one["prior"] + sign * two["prior"] if known else None, prior_ids=join(one["prior_ids"], two["prior_ids"]) if known else [],
                        stated=None, source="", note="", how=f"{say(one, a)} {'minus' if sign < 0 else 'plus'} {say(two, b)}")
        return None


def small(metric):
    return NAMES[metric] if NAMES[metric][:2].isupper() else NAMES[metric].lower()      # "EBITDA margin", "profit after tax"


def named(metric, special=""):
    return f"{special.capitalize()} {small(metric)}" if special else NAMES[metric]


def join(*lists):
    return list(dict.fromkeys(x for xs in lists for x in xs))


def rupees(v):
    """Indian commas: 1652 -> 1,652 and 123456 -> 1,23,456."""
    whole, _, part = f"{abs(v):.2f}".partition(".")
    head, tail = whole[:-3], whole[-3:]
    head = re.sub(r"(?<=\d)(?=(?:\d\d)+$)", ",", head)
    return (head + "," if head else "") + tail + ("" if part == "00" else "." + part)


def show(v, unit):
    if unit == "%":
        return f"{v:.1f}%"
    if v < 0:
        return "-" + show(-v, unit)
    return f"₹{rupees(v)}{' ' + unit[4:] if unit.startswith('INR ') else ''}" if unit.startswith("INR") else f"{rupees(v)} {unit}".strip()


def change(now, then, unit):
    if now is None or then is None or unit != "%" and (then <= 0 or now < 0):
        return None                                  # a percentage from or to a loss means nothing
    return now - then if unit == "%" else (now / then - 1) * 100


def rate(f):
    x = change(f["value"], f["prior"], f["unit"])
    return f["stated"] if x is None else x


def moved(x, unit):
    if abs(x) < .05:
        return "unchanged"
    word = "up" if x > 0 else "down"
    return f"{word} {abs(x):.1f} percentage points" if unit == "%" else f"{word} {abs(x):.1f}%"


def looks_off(a, b, x, unit):
    """22.5% to 21.3% is 1.1 points before rounding. Say so, or a reader who subtracts thinks it is a mistake."""
    return unit == "%" and None not in (a, b, x) and abs(abs(round(float(b), 1) - round(float(a), 1)) - abs(round(float(x), 1))) > .05


ROUNDED = "The change is worked out before rounding, so it can differ by 0.1 from the rounded figures."


def answer(r, facts, active, quarters):
    """dict(claims, table, missing, notes, complete), or None when nothing that was asked is in the table of figures."""
    book, periods = Table(facts), resolve(r, active, quarters)
    said = [(x, f) for x in book.facts for f in book.facts if r.get("quote") and x.get("spoken") and not f.get("spoken") and (x["metric"], x["period"]) == (f["metric"], f["period"]) and slip(x, f)]
    if said:                                         # "what did they say in the call?": the spoken figure, with a warning next to it
        gone = {(x["metric"], x["period"]) for x, _ in said}
        book.facts = [f for f in book.facts if f.get("spoken") or (f["metric"], f["period"]) not in gone]
    claims, rows, missing, notes = [], [], [], [f"You asked about {r['other_name']}. This is {'the revenue figure' if r['metrics'] != ['pat'] else 'the profit after tax'}."] if r.get("other_name") else []
    notes += [f"This is what the {x['source']}{at_page(x)} says. The {f['source']} prints {show(f['value'], f['unit'])}{'' if f['basis'] == 'unspecified' else ' (' + f['basis'] + ')'}, so the two sources do not agree. The PDFs do not explain the difference." for x, f in said]
    for metric in r["metrics"]:
        bases = {r["basis"]} if r["basis"] else book.bases(metric, periods)
        known = sorted(b for b in bases if b != "unspecified")
        lines = []
        for basis in known or ["unspecified"]:
            cells = []
            for p in periods:
                f = book.find(metric, p, basis)
                if not f and basis != "unspecified" and not r["basis"]:
                    f = book.find(metric, p, "unspecified")
                    if f:
                        f["loose"] = True
                        f["note"] = f["note"] or f"The {f['source'] or 'source'} does not say whether {small(metric)} for {label(p)} is consolidated or standalone."
                cells.append(f)
            if any(cells):
                lines.append((basis, cells))
        if not lines:
            missing += [(metric, p) for p in periods]
            continue
        for basis, cells in lines:
            kinds = {f["special"] for f in cells if f}
            special = kinds.pop() if len(kinds) == 1 else ""
            loose = {bool(f.get("loose")) for f in cells if f}
            name = named(metric, special) + (f" ({basis})" if basis != "unspecified" and True not in loose else "")
            if len(loose) > 1:                       # standalone next to "not stated": show both, never calculate between them
                notes.append(f"No change is calculated: {', '.join(label(p) for p, f in zip(periods, cells) if f and not f.get('loose'))} is {basis}, for the other period the PDF does not say.")
            if special:
                notes.append(f"You asked about {small(metric)}. The company gives {special} {small(metric)}, so that is what you see.")
            elif kinds:                              # never compare unlike figures
                notes += [f"{label(p)} is {f['special']} {small(metric)}, so it cannot be compared with the other figures." for p, f in zip(periods, cells) if f and f["special"]]
            loss = lambda f: " (a loss)" if f["value"] < 0 and f["unit"] != "%" else ""
            missing += [(metric, p) for p, f in zip(periods, cells) if not f]
            got = [(p, f) for p, f in zip(periods, cells) if f]
            notes += [f["note"] for _, f in got if f["note"]]
            for p, f in got:                         # a call that is wrong by a factor of ten is named, never shown as the answer
                notes += [f"The two sources do not agree: the {x['source']}{at_page(x)} says {show(x['value'], x['unit'])}, the {f['source']} prints {show(f['value'], f['unit'])}. You see the printed figure. The PDFs do not explain the difference."
                          for x in book.facts if x.get("spoken") and x["metric"] == metric and x["period"] == p and not f["how"] and slip(x, f)]
            hows = [(p, f["how"]) for p, f in got if f["how"]]
            if len(periods) == 1:
                p, f = got[0]
                x = change(f["value"], f["prior"], f["unit"])
                text = f"{name} in {label(p)}: {show(f['value'], f['unit'])}{loss(f)}"
                if x is not None:
                    text += f", {moved(x, f['unit'])} from {show(f['prior'], f['unit'])} a year earlier".replace("unchanged from", "about the same as")
                    told = f["stated"] if f["stated"] is not None else next((y["stated"] for y in book.facts if y["stated"] is not None and all(y.get(k) == f.get(k) for k in ("metric", "period", "basis", "value", "unit", "special"))), None)      # the summary has the figure, the page also prints its growth
                    if told is not None and abs(told - x) >= .05 and f["unit"] != "%":
                        text += f" (calculated; the company says {float(told):g}%)"
                elif f["stated"] is not None:
                    text += f", {'up' if f['stated'] >= 0 else 'down'} {float(abs(f['stated'])):g}% on last year as stated by the company"
                elif f["prior"] is not None:
                    text += f", against {show(f['prior'], f['unit'])} a year earlier"
                elif r["growth"]:
                    missing.append((metric, (p[0], p[1] - 1)))
                text += "."
                ids = join(f["ids"], f["prior_ids"])
                notes += [ROUNDED] if looks_off(f["prior"], f["value"], x, f["unit"]) else []
                x = x if x is not None else f["stated"]
            else:
                text = f"{name}: " + ", ".join(f"{show(f['value'], f['unit'])}{loss(f)} in {label(p)}" for p, f in got) + "."
                (p0, a), (p1, b) = got[0], got[-1]
                x = change(b["value"], a["value"], b["unit"]) if len(got) > 1 and a["unit"] == b["unit"] and (p0[0][0] == p1[0][0]) and a["special"] == b["special"] and bool(a.get("loose")) == bool(b.get("loose")) else None
                if x is not None:
                    text += f" From {label(p0)} to {label(p1)}: {moved(x, b['unit'])}."
                    notes += [ROUNDED] if looks_off(a["value"], b["value"], x, b["unit"]) else []
                elif len(got) == 1 and b["stated"] is not None and (p1[0], p1[1] - 1) in periods:      # last year's amount is not given, its growth is
                    x = b["stated"]
                    text += f" That is {moved(x, 'INR')} on last year, as stated by the company."
                ids = join(*(f["ids"] for _, f in got))
            for p, how in hows:
                text += f" {label(p) if len(periods) > 1 else 'This'} is calculated: {how}."
            if any(c["claim"] == text for c in claims):      # the same figure, found once for each basis
                continue
            claims.append(dict(claim=text, ids=ids, metric=metric))
            rows.append(dict(name=name, metric=metric, how=[f"{name}, {label(p)}: {how}" for p, how in hows], unit=next(f["unit"] for _, f in got), change=None if x is None else round(float(x), 4), cells=[dict(text=show(f["value"], f["unit"]), ids=f["ids"], calculated=bool(f["how"])) if f else None for f in cells],
                             prior=dict(text=show(got[0][1]["prior"], got[0][1]["unit"]), ids=got[0][1]["prior_ids"]) if len(periods) == 1 and got[0][1]["prior"] is not None else None))
    if not claims:
        return None
    if r["headline"]:                                # "the key numbers": what the company did not give is not a gap in the answer
        missing = [] if len(claims) > 1 else missing
    missing = [f"{NAMES[m]} for {label(p)} is not among the verified figures of the PDFs in this chat." for m, p in dict.fromkeys(missing)]
    return dict(claims=claims, missing=missing, notes=list(dict.fromkeys(notes)), complete=not missing, periods=periods,
                table=dict(columns=[label(p) for p in periods] + (["Last year", "Change"] if len(periods) == 1 else ["Change"]), one=len(periods) == 1, rows=rows),
                frame=dict(metrics=r["metrics"], periods=[list(p) for p in periods], basis=r["basis"], headline=r["headline"]))


PART = re.compile(r"((?:Q[1-4]|H[12]|9M)?FY\d\d) — (?:(-?[\d,]+(?:\.\d+)?) (INR crore|INR million|INR lakh|INR thousand|INR/share|%)|not verified)")


def readable(claims):
    """"Operational Ebitda: Q1FY27 — 38.72 INR crore; Q2FY27 — 131.99 INR crore" becomes a sentence. Same figures, by code."""
    out = []
    for c in claims:
        name, _, rest = c["claim"].partition(": ")
        parts = [PART.fullmatch(x) for x in rest.split("; ")]
        if not all(parts):
            return claims
        got = [(period(m[1]), exact(float(m[2].replace(",", ""))), m[3]) for m in parts if m[2]]
        name = re.sub(r"\b(ebitda|ebidta|pat|pbt|eps)\b", lambda m: m[1].upper(), name.lower())
        text = f"{name[0].upper()}{name[1:]}: " + ", ".join(f"{show(v, u)} in {label(p)}" for p, v, u in got) + "."
        x = change(got[1][1], got[0][1], got[0][2]) if len(got) == 2 and got[0][0][0][0] == got[1][0][0][0] else None
        out.append(dict(c, claim=text + (f" From {label(got[0][0])} to {label(got[1][0])}: {moved(x, got[0][2])}." if x is not None else "")))
    return out
