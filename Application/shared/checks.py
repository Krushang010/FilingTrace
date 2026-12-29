"""The fact checker: every number and claim must be on its page, else it is thrown out.

In:  a claim and its passages
Out: accepted, or rejected with the reason
"""
import json
import re

from reading.pdf_text import as_text
from shared.text_tools import CORE, MONEY, listed, number, numbers, period_index, plain, squash
from summaries.prompts import VERIFY

ALIASES = {"revenue": r"(?:total |net )?(?:revenue|sales|income)(?: from operations?)?$", "ebitda": r"(?:operating )?(?:ebitda|ebidta|ebdita)$", "pbt": r"(?:pbt|profit before tax)$",
           "pat": r"(?:pat|(?:net )?profit(?: after tax)?)$", "ebitda_margin": r"(?:ebitda|operating) margin$", "pat_margin": r"(?:pat|net profit) margin$"}


def tidy_metrics(raw):
    """Accept small differences in how the model lays out the metrics, such as full names."""
    found = raw.get("metrics")
    if isinstance(found, dict):
        found = [dict(x, metric=x.get("metric") or k) for k, v in found.items() for x in (v if isinstance(v, list) else [v]) if isinstance(x, dict)]
    out = []
    for m in listed({"metrics": found}, "metrics"):
        name = str(m.get("metric") or "").strip().lower()
        if name not in CORE:
            name = next((k for k, rx in ALIASES.items() if re.match(rx, name.replace("_", " "))), name)
        out.append(dict(m, metric=name))
    return out


CALLED = [("ebitda", r"\bebi[td]+a\b"), ("pbt", r"\bpbt\b|\bprofits? before tax"), ("pat", r"\bpat\b|\bprofits? after tax|\bnet profits?\b|\bbottom ?-?line"),
          ("revenue", r"\brevenues?\b|\bsales\b|\btop ?-?line|\bturnover\b|\bincome from operations?"), ("capex", r"\bcapex\b|\bcapital (?:expenditure|spend)")]


def other_name(metric, value, texts):
    """True if every place that prints this number calls it something else: "EBITDA was 91.49" cannot prove a PAT of 91.49."""
    if metric not in dict(CALLED):
        return False
    wrong = []
    for text in texts:
        for m in re.finditer(r"\d[\d,]*(?:\.\d+)?", text):
            if abs(float(m[0].replace(",", "")) - value) < 1e-6:
                near = text[max(0, m.start() - 170):m.end() + 70]
                names = {k for k, rx in CALLED if re.search(rx, near, re.I)}
                plain_profit = metric in ("pat", "pbt") and re.search(r"\bprofits?\b", near, re.I)
                wrong.append(bool(names) and metric not in names and not plain_profit)
    return bool(wrong) and all(wrong)


class Checker:
    def __init__(self, passages):
        self.p, self.withheld = passages, []

    def reject(self, text, why):
        self.withheld.append(f"{plain(text)} ({why})")
        return False

    def proof(self, item, text, needs_management=False):
        """Sources exist, and every number in the text is in them."""
        src = item.get("src")
        src = list(dict.fromkeys(i for i in src if type(i) is int and i in self.p)) if isinstance(src, list) else []
        if not src or not plain(text).strip():
            return self.reject(text, "no source")
        if needs_management and not any(self.p[i]["side"] in ("MGMT", "FRONT") for i in src):
            return self.reject(text, "not said by management")
        missing = numbers(plain(text)) - numbers(" ".join(self.p[i]["text"] for i in src))
        for i in [n for x in src for n in (x - 1, x + 1)] if missing else []:
            # The model was one passage off: add the neighbour, but only from the same speaker.
            if i in self.p and i not in src and any(abs(i - x) == 1 and self.p[i]["speaker"] == self.p[x]["speaker"] for x in src) \
                    and missing & numbers(self.p[i]["text"]):
                src.append(i)
                missing -= numbers(self.p[i]["text"])
        # A lakh amount may be written in crore: 10,786.70 lakh = 107.87 crore.
        have = numbers(" ".join(self.p[i]["text"] for i in src))
        missing = {n for n in missing if not (any(self.p[i]["side"] == "DOC" for i in src) and any(round(h / 100, 2) == n or round(h / 100, 1) == n for h in have if h >= 100))}
        if missing and any(self.p[i]["side"] == "DOC" for i in src):
            missing -= spelled(" ".join(self.p[i]["text"] for i in src))
        if missing:
            return self.reject(text, "number not in source")
        item["src"], item["pages"] = sorted(src), sorted({self.p[i]["page"] for i in src})
        return True

    def metric(self, m):
        value, label = number(m.get("value")), f"{m.get('metric')} {m.get('period')} {m.get('value')}"
        if m.get("metric") not in CORE or value is None or not period_index(m.get("period")):
            return self.reject(label, "incomplete metric")
        if m["metric"].endswith("_margin") != (m.get("unit") == "%"):
            return self.reject(label, "margin and amount mixed up")
        if not self.proof(m, f"{abs(value):g}" if value < 1e5 else str(abs(value)), True):
            return False
        if other_name(m["metric"], abs(value), [self.p[i]["text"] for i in m["src"]]):
            return self.reject(label, "the sentence gives this number another name")
        have = numbers(" ".join(self.p[i]["text"] for i in m["src"]))
        m["value"] = value
        m["basis"] = m.get("basis") if m.get("basis") in ("standalone", "consolidated") else "unspecified"
        for k in ("prior", "yoy_pct"):
            m[k] = number(m.get(k))
            if m[k] is not None and abs(m[k]) not in have:
                self.reject(f"{label}: {k} {m[k]:g}", "number not in source")
                m[k] = None
        return True

    def quote(self, q):
        if not isinstance(q, dict) or not self.proof(q, q.get("text", "")):
            return None
        for i in q["src"]:
            if self.p[i]["side"] == "MGMT" and len(squash(q["text"])) > 20 and squash(q["text"]) in squash(self.p[i]["text"]):
                return dict(text=plain(q["text"]), speaker=self.p[i]["speaker"], src=[i], pages=[self.p[i]["page"]])
        self.reject(q["text"], "quote is not word for word")
        return None


def second_opinion(model, claims, passages, tag=lambda i: str(i), whole_pages=False):
    """An independent call re-reads the sources. Returns {position: reason} for bad claims."""
    if not claims:
        return {}
    order = list(passages)
    where = {i: n for n, i in enumerate(order)}
    near = {order[n] for _, src in claims for i in src for n in (where[i] - 1, where[i], where[i] + 1) if 0 <= n < len(order)}
    if whole_pages:                      # a table row needs its column headings
        seen = {passages[i]["page"] for _, src in claims for i in src}
        near = {i for i, p in passages.items() if p["page"] in seen}
    items = [[n, text, [tag(i) for i in src]] for n, (text, src) in enumerate(claims, 1)]
    text = "PASSAGES\n" + as_text(passages, near) + "\n\nITEMS\n" + json.dumps(items, ensure_ascii=False)

    def valid(d):
        try:
            ids = list(d["ok"]) + [b[0] for b in d["bad"]]
            return sorted(ids) == list(range(1, len(claims) + 1))
        except (KeyError, TypeError, IndexError):
            return False
    return {n - 1: str(why) for n, why, *_ in (list(b) + [""] for b in model.ask(VERIFY, text, valid, 8000)["bad"])}


def number_passages(passages):
    return {i for i, p in passages.items() if p["side"] == "MGMT" and MONEY.search(p["text"]) and re.search(r"revenue|ebit|ebid|profit|margin|\bPAT\b|\bPBT\b|sales", p["text"], re.I)}


def who_said(text, passages, pages, evidence="", also=""):
    """Code, no model: which numbers of an answer were only said by an analyst, and which are printed nowhere in its sources.
    Returns ([(numbers, analyst)], [(number, how it can be calculated or '')])."""
    told, asked = set(), {}
    for p in passages.values():
        if p["page"] in pages:
            if p["side"] == "ANALYST":
                for n in numbers(p["text"]):
                    asked.setdefault(n, p["speaker"])
            else:
                told |= numbers(p["text"])
    mine, printed = numbers(text), numbers(evidence) | told | set(asked)
    printed |= numbers(re.sub(r"(?<![\d,])(\d\d),(\d\d)(?![\d,])", r"\1 \2", evidence))      # a split said as "60,40" is two numbers
    near = mine | numbers(also)                      # the two amounts of a difference can stand in the next sentence of the answer
    by, loose = {}, []
    for n in sorted(mine):
        if n in asked and n not in told and (n > 12 or n != int(n)):
            by.setdefault(asked[n], []).append(n)
        elif n not in printed and n > 12 or n not in printed and n != int(n):
            if any(round(n * f, 4) in printed for f in (10, 100, 1000, .1, .01, .001)):
                continue                             # the same amount in another unit
            pairs = [(a, b) for a in sorted(near & printed, reverse=True) for b in sorted(near & printed) if a != b and b]
            how = next((f"{a:,g} {sign} {b:,g}" + "%" * (sign == "÷" and bool(re.search(rf"(?<![\d.]){b:g} ?(?:%|per cent)", text))) for a, b in pairs for sign, v in (("-", a - b), ("+", a + b), ("÷", a / b * 100), ("growth from", (a / b - 1) * 100)) if abs(abs(v) - n) <= max(.006 * n, .0051)), "")
            loose.append((n, how.replace(" growth from ", " compared with ")))
    return [(ns, who) for who, ns in by.items()], loose


TENS = {w: 10 * i for i, w in enumerate("ten twenty thirty forty fifty sixty seventy eighty ninety".split(), 1)}
TEENS = {w: i for i, w in enumerate("eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(), 11)}
ONES = {w: i for i, w in enumerate("one two three four five six seven eight nine".split(), 1)}


def spelled(text):
    """"seventy-five years" in the PDF proves a 75 in the summary."""
    low = text.lower()
    return ({float(TENS[a] + ONES.get(b, 0)) for a, b in re.findall(rf"\b({'|'.join(TENS)})(?:[-\s]+({'|'.join(ONES)})\b)?", low)} | {float(TEENS[w]) for w in re.findall(rf"\b({'|'.join(TEENS)})\b", low)})
