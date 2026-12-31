"""Small helpers that every other file uses: labels, reading numbers and dates out of a sentence.

In:  a text
Out: numbers, dates, plain words
"""
import re
from calendar import monthrange
from datetime import date, timedelta

SENTIMENT = ("Positive", "Neutral", "Cautious", "Negative")
NEW = {"product": "Product", "plant": "Plant and capacity", "market": "New market", "customer": "Customer or order", "people": "Management",
       "owner": "Promoter or shareholder", "deal": "Deal or partner", "money": "Funding", "target": "Target or guidance", "strategy": "Strategy", "other": "Other"}
STAGE = {"done": "Done", "underway": "Under way", "planned": "Planned", "exploring": "Only being considered"}
AREAS = {"growth": "Revenue and growth", "margins": "Margins and profit", "orders": "Orders and customers",
         "projects": "Projects and capacity", "capital": "Capex, debt and cash", "other": "Other"}
CORE = {"revenue": "Revenue", "total_income": "Total income", "gross_margin": "Gross margin",
        "ebitda": "EBITDA", "ebitda_margin": "EBITDA margin", "pbt": "Profit before tax",
        "pat": "Profit after tax", "pat_margin": "PAT margin", "eps": "EPS",
        "order_book": "Order book", "debt": "Debt", "capex": "Capex"}


def period_index(label):
    """'Q2 FY27', 'H1 FY27' or 'FY 2026-27' -> one number per quarter, so periods can be compared."""
    m = re.search(r"(?:(Q[1-4]|H[12]|9M)\W*)?(?:&\W*H[12]\W*)?FY\W*(?:20)?(\d\d)(?:\s*[-/]\s*(\d\d)\b)?", str(label or ""), re.I)
    if not m:
        return None
    part = {"Q1": 1, "Q2": 2, "Q3": 3, "Q4": 4, "H1": 2, "9M": 3, "H2": 4}.get((m[1] or "").upper(), 4)
    return int(m[3] or m[2]) * 4 + part


MONEY = re.compile(r"(?:₹|\bRs\.?|\bINR)\s*\d[\d,.]*|\d[\d,.]*\s*(?:%|per ?cent\b|percent|crores?\b|cr\b|lakhs?\b|million|mn\b|bps|basis points|units)", re.I)
KINDS = {"call": "Earnings call", "presentation": "Investor presentation", "annual_report": "Annual report",
         "rating": "Credit rating", "results": "Financial results", "order": "Order notice", "other": "Other document"}


def plain(text):
    return re.sub(r"\{[+\-−–]|[+\-−–]\}", "", str(text or ""))


def numbers(text):
    text = re.sub(r"\b(?:[QH][1-4]|9M)\b|\bFY\W{0,2}\d{2,4}(?:\s*[-/]\s*\d\d\b)?", " ", str(text), flags=re.I)
    return {float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}


def squash(text):
    return re.sub(r"[\W_]", "", str(text).casefold())


def company_name(x):
    """The name without its legal ending. "India" and "Private" stay: with and without them can be two different companies."""
    x = re.sub(r"\b(?:the|company|co|limited|ltd)\b", "", str(x or "").casefold())
    return re.sub(r"^the(?=[a-z]{6})|(?:company)?(?:limited|ltd)$|(?<=[a-z]{4})company$", "", re.sub(r"[^a-z0-9]", "", x))


def same_company(a, b):
    """"Tata Power" and "The Tata Power Company Limited" are one company. "Tata Power Renewable Energy" is another one. A missing name is nobody."""
    a, b = company_name(a), company_name(b)
    return bool(a) and a == b


def number(v):
    if v is None or isinstance(v, bool) or v == "":
        return None
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return None


def listed(data, key):
    return [x for x in data.get(key) or [] if isinstance(x, dict)] if isinstance(data.get(key), list) else []


def growth(m):
    """Year-on-year change: percentage points for margins, percent for amounts."""
    if m.get("unit") == "%":
        return None if m.get("prior") is None else m["value"] - m["prior"]
    if m.get("prior") and m["prior"] > 0:        # the two amounts decide; a different spoken rate is shown next to it
        return (m["value"] / m["prior"] - 1) * 100
    return m.get("yoy_pct")


def one_figure(values):
    """Several prints of one figure -> the most exact one, or None if they contradict each other. 46.7 and 46.72 are one figure, rounded. 46.7 and 46.8 are
    two. The order does not matter. Every part of the app that compares last year's figures asks here."""
    places = lambda x: len(f"{x:.6f}".rstrip("0").split(".")[1])
    given = sorted({x for x in values if x is not None}, key=lambda x: (places(x), x))
    return given[-1] if given and all(abs(float(given[-1]) - float(x)) <= .5 * 10 ** -places(x) + 1e-9 for x in given[:-1] if places(x) < places(given[-1])) and sum(places(x) == places(given[-1]) for x in given) == 1 else None


def settled(metrics):
    """The same figures, but without a last year's figure that the document gives in two different ways: 100 on one page, 110 on another. Then there is
    no growth, whichever came first, and no calculated margin of last year either. 46.7 and 46.72 are one figure, rounded: the longer one counts."""
    out, torn = [], set()
    for m in metrics:
        given = {x for x in m.get("priors") or [] if x is not None}
        if len(given) > 1 and one_figure(given) is not None:      # only rounded: a warning from before would be wrong now
            m = dict(m, prior=one_figure(given), conflict=re.sub(r"(?:\. )?Last year's figure is given as [\d.,e+-]+(?: and [\d.,e+-]+)*(?:, so no growth is shown)?$", "", m.get("conflict") or ""))
        elif len(given) > 1:
            fair = dict(m["fair"], note=m["fair"].get("note", "").split(" In the call it is")[0]) if m.get("fair") else None
            m = dict(m, prior=None, yoy_pct=None, conflict=re.sub(r", its own figures give -?[\d.]+%", "", m.get("conflict") or ""), **(dict(fair=fair) if fair else {}))
            torn.add((m["metric"], m["basis"], m["period"]))
        out.append(m)
    return [dict(m, prior=None) if m.get("calculated") and m["metric"] == "ebitda_margin" and {(k, m["basis"], m["period"]) for k in ("ebitda", "revenue")} & torn else m for m in out]


MONTHS = "january february march april may june july august september october november december".split()


def spoken_date(text):
    """'28 July 2026' or 'July 28, 2026' -> date"""
    n = re.search(r"\b(20\d\d)-(\d\d)-(\d\d)\b|\b(\d{1,2})[-/.](\d{1,2})[-/.](20\d\d)\b", str(text or ""))
    if n:                                            # 2026-07-28, 28/07/2026
        y, m, d = map(int, (n[1], n[2], n[3]) if n[1] else (n[6], n[5], n[4]))
        return date(y, m, d) if 1 <= m <= 12 and 1 <= d <= monthrange(y, m)[1] else None
    m = re.search(r"(?:(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?)?([A-Za-z]{3,9})[.,]?\s*(?:(\d{1,2})(?:st|nd|rd|th)?,?\s+)?(20\d\d)", str(text or ""))
    month = next((n for n, x in enumerate(MONTHS, 1) if m and x.startswith(m[2].lower())), None)
    day = int(m[1] or m[3] or 0) if month else 0
    try:
        return date(int(m[4]), month, day) if day else None
    except ValueError:
        return None


def month_end(year, month):
    year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    return date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)


def signed(text):
    """Numbers in reading order with their sign: '(130) | 31 | -5.2%' -> [-130, 31, -5.2]. A grade such as A1+ is not a number."""
    out, text = [], re.sub(r"(?<![A-Za-z0-9])(\[[A-Z]+\]\s*)?[APF][1-4]\+?(?![A-Za-z0-9.])", " ", text)
    for m in re.finditer(r"(\()?((?<![\w.])[-−])?(\d[\d,]*(?:\.\d+)?)\s?%?(\))?", text):
        v = float(m[3].replace(",", ""))
        out.append(-v if m[2] or m[1] and m[4] else v)
    return out


HISTORY = "Rating history, read by code. "
SPLIT = "<!--details-->"
