"""The examiner of the final test. Code only takes a first look. It says RIGHT only if nothing at all is doubtful.

In:  a question with its key, and the answer of the app
Out: RIGHT, NOT_RIGHT or UNSURE, and why. A person or another AI reads every answer that has words, and that reading decides

Code cannot understand a sentence. "Borrowing was 100 crore" and "Profit was 100 crore" hold the same number. So the number alone is never enough:
its own name, unit, period, basis and direction must stand in the same clause, and nothing else in the answer may speak against it.
"""
import re

import answer_test as A

# metric -> the names it may have in an answer. Any other metric needs its own "names" in the key
NAMES = {"revenue": r"revenues?(?: from operations)?|turnover|net sales|sales", "total_income": r"total income", "ebitda": r"ebitda(?! margin)", "ebitda_margin": r"ebitda margins?", "pat": r"profits? after tax|\bpat\b(?! margin)|net profits?|profits? for the (?:period|quarter|year)",
         "pat_margin": r"(?:pat|net profit) margins?", "pbt": r"profits? before tax|\bpbt\b", "eps": r"\beps\b|earnings per share", "nii": r"net interest income|\bnii\b", "nim": r"net interest margins?|\bnims?\b", "gnpa": r"gross npas?|gross non-performing assets?|\bgnpa\b",
         "gross_margin": r"gross margins?"}
RATIOS = {"ebitda_margin", "pat_margin", "nim", "gnpa", "gross_margin"}      # a percent is their own value. For all others a percent is a growth, and a growth needs a direction
OTHER = re.compile(r"\b(?:borrowings?|debts?|loans?|deposits?|advances|capex|capital expenditure|order book|orders?|expens\w+|costs?|cash|dividends?|other income|finance|provisions?|depreciation|assets|equity|net worth|inventor\w+|receivables|payables|liabilit\w+|investments?|"
                   r"profits?|pat|pbt|ebitda|ebit|revenues?|sales|turnover|income|margins?|eps|nii|nim|npas?)\b", re.I)
UP = re.compile(r"\b(?:up|ris\w+|rose|increas\w+|grow\w*|grew|higher|improv\w+|jump\w*|climb\w*|gain\w*|expan\w+|surg\w+|added)\b|\+(?=\s?\d)", re.I)
DOWN = re.compile(r"\b(?:down|fall\w*|fell|decreas\w+|declin\w+|lower\w*|drop\w*|shr[aiu]nk\w*|slip\w*|reduc\w+|contract(?:ed|s|ion)|dip\w*|weaken\w*)\b|[-\u2212](?=\s?\d)", re.I)
NOT = re.compile(r"\b(?:not|no|never|neither|nor|without|cannot|unlikely|denied|denies|instead of|rather than)\b|n't\b", re.I)
SURE_NO = re.compile(r"^(?:(?:the|this|these|no) )?[\w ,'()-]{0,80}\b(?:did|does|do|has|have|was|were|is|are)(?: not|n't)(?: \w+){0,2} (?:give\w*|provide\w*|disclose\w*|share\w*|specif\w+|quantif\w+|state\w*|report\w*|mention\w*|contain\w*|in)\b", re.I)


def clauses(line):
    """One statement each. A comma between two figures belongs to one list, so only words that begin something new cut a sentence."""
    return [c.strip() for c in re.split(r"(?<!Rs)(?<!No)(?<!approx)\.\s+|;\s+|\n+|,?\s+\b(?:while|whereas|but|although|though|however|despite)\b\s+|,\s+(?:and\s+)?(?=(?:the\s+)?(?:" + "|".join(NAMES.values()) + r")\b)", A.plain(line), flags=re.I) if c and c.strip()]


def name_of(fact):
    own = "|".join(r"\s+".join(map(re.escape, n.split())) for n in fact.get("names") or [])
    return re.compile(rf"(?:{own or NAMES.get(fact['metric'], r'(?!)')})", re.I)


def owned(clause, x, fact):
    """Does this number belong to the metric of the key? The name must stand in the clause, before the number, with no other figure's name in between.
    "100 crore of profit after tax" is accepted too: the name directly behind the number."""
    at = len(x["before"])
    names = list(name_of(fact).finditer(clause))
    before = [m for m in names if m.end() <= at]
    if before:
        return not OTHER.search(clause[before[-1].end():at])
    behind = [m for m in names if m.start() >= at]
    return bool(behind) and bool(re.fullmatch(r"[^.;]{0,40}?\b(?:of|as|in)\s+(?:(?:the|its|consolidated|standalone|net)\s+)*", clause[at:behind[0].start()], re.I)) and not OTHER.search(clause[at:behind[0].start()])


def way(clause, x):
    """up, down, or "" if it is not said or both are said."""
    up, down = bool(UP.search(clause)), bool(DOWN.search(clause)) or x["value"] < 0
    return "" if up == down else "up" if up else "down"


def basis_in(clause):
    return {b for b in ("consolidated", "standalone") if re.search(b, clause, re.I)}


def one_fact(fact, said):
    """said: [(clause, number)]. -> (is it there, reasons against it)"""
    seen, why = False, []
    kind, year = (fact["period"].split()[0][:2] if " " in fact["period"] else "FY", int(fact["period"][-2:])) if fact.get("period") else (None, None)
    growth = fact["unit"] == "%" and fact["metric"] not in RATIOS and not fact.get("ratio")
    for clause, x in said:
        hit = any(A.same(abs(v) if growth else v, fact["unit"], dict(x, value=abs(x["value"])) if growth else x) for v in fact["values"])
        unit = x["unit"] == fact["unit"] or x["unit"] in A.SCALE and fact["unit"] in A.SCALE or fact["unit"] == "\u20b9" and x["rupee"] and not x["unit"]
        if not hit or not unit:
            continue
        against = []
        if not owned(clause, x, fact):
            against.append(f"{x['before'][-40:].strip()} {x['value']:g} is not named as {fact['metric']}")
        if NOT.search(clause):
            against.append("the sentence holds a no or not")
        if kind and not (x["period"] and x["period"]["kind"] == kind and x["period"]["year"] == year):
            against.append(f"{fact['period']} does not stand with it")
        if fact.get("basis") and basis_in(clause) != {fact["basis"]}:
            against.append(f"{fact['basis']} does not stand with it")
        if growth and way(clause, x) != fact.get("direction"):
            against.append(f"it should be {fact.get('direction')}, the sentence says {way(clause, x) or 'nothing clear'}")
        if not against:
            seen = True
        why.append(against)
    if seen:
        return True, []
    return False, min(why, key=len) if why else [f"{fact['metric']} {fact['values'][0]:g} {fact['unit']} is not in the answer"]


def another_value(facts, allowed, said):
    """The right figure, and another one for the same thing somewhere else in the answer. It does not matter who is supposed to have said it."""
    for clause, x in said:
        if not (x["unit"] or x["rupee"]) or x["value"] in allowed or re.search(r"\bby\s*(?:about\s*)?(?:\u20b9|Rs\.?|INR)?\s*$", x["before"], re.I):
            continue
        for f in facts:
            if (x["unit"] == "%") != (f["unit"] == "%") or not owned(clause, x, f) or any(A.same(abs(v), g["unit"], dict(x, value=abs(x["value"]))) for g in facts for v in g["values"]):
                continue
            here, p = basis_in(clause), x["period"]
            if f.get("basis") and here and f["basis"] not in here:
                continue
            if f.get("period") and p and (p["kind"], p["year"]) != (f["period"].split()[0][:2] if " " in f["period"] else "FY", int(f["period"][-2:])):
                continue
            return f"it also gives {x['value']:g}{x['unit']} for {f['metric']}: {clause[:120]}"
    return ""


def first_look(x, lines, message, outcome):
    """-> (RIGHT, NOT_RIGHT or UNSURE; the reasons). x: a question of final_questions.json"""
    lines = [line for line in lines if line.strip()]
    parts = [c for line in lines for c in clauses(line)]
    text = " ".join(" ".join(parts).split())
    if x["group"] == "not_there":
        if not lines:
            if outcome in ("not_found", "not_proven"):
                return "RIGHT", []
            return ("UNSURE", ["a message: read if it answers this question"]) if A.NOT_HERE.search(message or "") else ("NOT_RIGHT", ["it does not say that the PDFs do not have it"])
        loud = [c for c in parts if not SURE_NO.search(c)]
        return ("NOT_RIGHT", [f"it states something although the PDFs do not have it: {loud[0][:120]}"]) if loud else ("UNSURE", ["it refuses in its own words: read if they hold a claim"])
    if not lines:
        return "NOT_RIGHT", ["no answer"]
    reasons, said, start = [], [], None
    for line in lines:                               # a period can stand once at the beginning of a line, or in the line before
        for clause in clauses(line):
            said += [(clause, n) for n in A.amounts(clause, start)]
            start = (A.periods(clause) or [start])[-1]
    phrase = lambda w: r"(?<!\w)" + r"\s+".join(map(re.escape, w.split())) + r"(?!\w)"
    for w in x.get("wrong") or []:
        if re.search(phrase(w), text, re.I):
            reasons.append(f"it holds what must not be there: {w}")
    facts = [dict(dict(basis=None, period=None), **f) for f in x.get("facts") or []]
    for f in facts:
        reasons += one_fact(f, said)[1]
    if facts:
        reasons += [r for r in [another_value(facts, set(x.get("allowed") or []), said)] if r]
    for p in x.get("points") or []:
        where = [c for c in parts for w in p["words"] if re.search(phrase(w), c, re.I)]
        if not where:
            reasons.append(f"missing: {p['text']}")
        elif all(NOT.search(c) for c in where) and not any(NOT.search(w) for w in p["words"]):
            reasons.append(f"only with a no or not: {p['text']}")
    if outcome == "partial":
        reasons.append("the app itself says that the answer is not complete")
    return ("NOT_RIGHT", reasons) if reasons else ("RIGHT", [])


def points_found(x, lines):
    parts = [c for line in lines for c in clauses(line)]
    return [any(re.search(r"(?<!\w)" + r"\s+".join(map(re.escape, w.split())) + r"(?!\w)", c, re.I) and (not NOT.search(c) or NOT.search(w)) for c in parts for w in p["words"]) for p in x.get("points") or []]
