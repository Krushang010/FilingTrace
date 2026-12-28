"""Did management keep its word? Compares the promises of older calls with what later calls say.

In:  the summaries of several calls
Out: kept, missed, delayed, with proof
"""
import json
import re
from datetime import timedelta

from reading.pdf_reader import call_day
from reading.pdf_text import as_text
from shared.checks import second_opinion
from shared.text_tools import AREAS, CORE, MONTHS, month_end, number, numbers, period_index, plain, spoken_date, squash
from summaries.prompts import TRACK

MIN_PROMISES = 3                                       # settled promises needed for a rating
SHOW = dict(achieved="Achieved", partly="Partly done", missed="Missed", delayed="Delayed", lowered="Target cut",
            on_track="On track, says management", at_risk="At risk", reaffirmed="Repeated, no result yet", not_due="Not due yet", silent="Deadline passed, no word", no_update="No update", open="Discussed, not settled")
POINTS = dict(achieved=1, partly=.5, missed=0, delayed=0, lowered=0)
STEP_MISSED = re.compile(r"\b(?:miss(?:ed|ing)|behind (?:plan|schedule|target)|fell short|fallen short|shortfall|slipped)\b", re.I)
RESULT = re.compile(r"\b(?:spent|added|commissioned|completed|achieved|installed|signed|grew|grown|reached|delivered|executed|incurred|invested|received|collected)\b[^.;]{0,80}?\d|\d[^.;]{0,60}?\b(?:spent|added|commissioned|completed|achieved|installed|signed|delivered|executed|incurred|invested)\b", re.I)
NOT_YET = re.compile(r"\b(?:not|never|no|yet to|without|expect\w*|will|would|plan\w*|target\w*|aim\w*|hope\w*|intend\w*|likely|to be|should|may|might|could|going to|scheduled)\b", re.I)


def on_track(outcome):
    """ "We are on track" is a claim, not a result. By code: a missed step is a risk. A delivered number must stand in a part of the
    sentence that is about the past: "not yet commissioned 2.5 GW" and "expects 2.5 GW to be commissioned" deliver nothing."""
    parts = re.split(r"[.;]\s|,\s(?=[a-z])|\b(?:and|but|while|though|although)\b", outcome)
    done = any(RESULT.search(x) and not NOT_YET.search(x) for x in parts)
    return "at_risk" if STEP_MISSED.search(outcome) else "on_track" if done else "reaffirmed"


def settle(status, due, now):
    """The calendar has the last word, not the model."""
    passed = due is not None and due <= now
    if status == "missed" and due is not None and not passed:
        return "at_risk"
    if status in ("on_track", "reaffirmed", "at_risk") and passed:
        return "delayed"
    if status == "no_update":
        return "silent" if passed else "not_due" if due is not None else "no_update"
    return status


def deadline(timeline, said):
    """The last date that these words allow, or None if they are too vague. By code, from the day of the call."""
    t, out = str(timeline or "").lower(), []
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "couple of": 2, "a": 1}
    t = re.sub(r"\b(couple of|one|two|three|four|five|six)\b", lambda m: str(words[m[1]]), t)
    for m in re.finditer(r"(?:next|within|in|coming|another)\s+(?:the\s+)?(?:next\s+)?(?:about\s+)?(?:\d+\s*(?:to|-|–|or)\s*)?(\d+)\s*(day|week|month)s?", t):
        n = int(m[1])
        out.append(month_end(said.year, said.month + n) if m[2] == "month" else said + timedelta(days=n * (7 if m[2] == "week" else 1)))
    if re.search(r"next few days|in a few days", t):
        out.append(said + timedelta(days=21))
    quarter_end = (said.month - 1) // 3 * 3 + 3
    if re.search(r"\b(?:this|current|ongoing) quarter\b", t):
        out.append(month_end(said.year, quarter_end))
    if re.search(r"\bnext quarter\b", t):
        out.append(month_end(said.year, quarter_end + 3))
    for m in re.finditer(r"\b(?:by|before|in|till|until|end of)\s+(?:the\s+)?(?:end\s+(?:of\s+)?)?(?:\d{1,2}(?:st|nd|rd|th)?\s+)?(" + "|".join(MONTHS) + r")\b(?:\s+\d{1,2}\b)?,?\s*(20\d\d)?", t):
        month = MONTHS.index(m[1]) + 1
        out.append(month_end(int(m[2]) if m[2] else said.year + (month < said.month), month))
    return max(out) if out else None


def target_result(promise, briefs):
    """If the target is a number and that period was reported, code decides."""
    t = promise["target"]
    if not t or not promise["due"]:
        return None
    hits = [(b, m) for b in briefs for m in b["metrics"] if m["metric"] == t["metric"]
            and period_index(m["period"]) == period_index(promise["due"]) and m["period"][:1].upper() == promise["due"][:1].upper()
            and (t.get("basis") not in ("standalone", "consolidated") or m["basis"] == t["basis"])]
    if len({m["value"] for _, m in hits}) != 1:
        return None
    b, m = hits[-1]
    good = m["value"] >= t["value"] if t["op"] == "at_least" else m["value"] <= t["value"]
    unit = "%" if m["unit"] == "%" else " " + str(m["unit"])
    return ("achieved" if good else "missed", f"{CORE[m['metric']]} came in at {m['value']:g}{unit} in {m['period']}, against a target of {t['value']:g}{unit}.",
            [(b["quarter"], p) for p in m["pages"]])


GENERIC = {"start", "launch", "target", "level", "sales", "growth", "projec", "commis", "comple", "annual", "busine", "capaci", "additi", "constr", "operat", "plan", "plans", "improv", "expect", "transm"}
NOT_NAMES = {"Management", "Board", "Tata", "Power", "Limited", "INR", "The", "FY", "Company", "January", "February", "March", "April", "June", "July", "August", "September", "October", "November", "December"}


def stems_of(topic):
    return {w[:6].lower() for w in re.findall(r"[A-Za-z]{4,}", topic)} - GENERIC


def mentioned(topic, later, made, promise=""):
    """Before saying 'not mentioned', let code look for the topic's own words in later management answers. A promise about a named
    place (Jalpura-Khurja) needs that name: "transmission" and "project" alone are in every call."""
    names = {w for w in re.findall(r"(?<![.?!] )(?<!^)\b[A-Z][a-z]{3,}", promise)} - NOT_NAMES
    stems = stems_of(topic) - {n[:6].lower() for n in names}

    def about(t):
        low = t.lower()
        found = sum(w in low for w in stems)
        return any(n.lower() in low for n in names) and (found >= 1 or not stems) if names else stems and found >= min(2, len(stems))
    hits = [p for p in later.values() if p["side"] == "MGMT" and period_index(p["quarter"]) > period_index(made) and about(p["text"])]
    return sorted({(p["quarter"], p["page"]) for p in hits})[:3]


def in_its_words(text, original):
    """Keep a condition only if it was really said when the promise was made."""
    text = plain(text).strip().rstrip(".")
    words, said = re.findall(r"[a-z]{4,}", text.lower()), original.lower()
    return text if words and len(text) < 200 and sum(w[:6] in said for w in words) >= .7 * len(words) and numbers(text) <= numbers(original) else ""


def years_of(r):
    """The financial years a promise is about: 'FY27 and FY28' -> {27, 28}, 'this year' said in Q1 FY27 -> {27}"""
    out = {int(y) for y in re.findall(r"FY\W?(?:20)?(\d\d)", r["timeline"])}
    if re.search(r"\b(?:this|current) (?:financial |fiscal )?year\b|for the year", r["timeline"], re.I):
        out |= {int(re.search(r"(\d\d)$", r["made"])[1])}
    return out


def target_moved(before, after):
    """50% to 60% became 60% to 70%: that is a new target, not the same one again. Compared only when both are in % or both in crore."""
    for unit in (r"(?:%|per ?cent)", r"crores?"):
        got = []
        for text in (before, after):
            text = re.sub(r"(\d)\s*(?:%|per ?cent)?\s*(?:to|-|–)\s*(?=\d)", r"\1 to ", text)
            m = re.search(rf"(\d[\d,]*(?:\.\d+)?)(?: to (\d[\d,]*(?:\.\d+)?))?\s*{unit}", text, re.I)
            got.append(m and (number(m[1]), number(m[2] or m[1])))
        if all(got) and got[0] != got[1]:
            (a, b), (c, d) = got
            return "Target raised" if c >= a and d >= b else "Target lowered" if c <= a and d <= b else "Target changed"
    return ""


def one_promise(rows):
    """The same promise said again in the next call is one promise: it is shown once and counted once, with both places. A result for the first
    year never settles the second one."""
    out = []
    for r in rows:
        old = next((x for x in out if x["area"] == r["area"] and x["made"] != r["made"] and stems_of(x["topic"]) and stems_of(x["topic"]) == stems_of(r["topic"]) and years_of(x) & years_of(r)), None)
        if old is None:
            out.append(r)
            continue
        moved = target_moved(old.get("latest", old["promise"]), r["promise"])
        old["latest"] = r["promise"]
        old.setdefault("again", []).append(f"{moved or 'Said again'} in {r['made']}, p. {r['made_pages'][0]}: {r['promise']}")
        if r["status"] not in ("no_update", "not_due", "silent"):
            old.update(status=r["status"], outcome=r["outcome"], where=r["where"])
    for r in out:
        years = sorted(years_of(r))
        if len(years) > 1 and r["status"] in ("achieved", "on_track", "at_risk", "reaffirmed"):
            r["later_part"] = f"This is about FY{years[0]}. " + " and ".join(f"FY{y}" for y in years[1:]) + " cannot be judged yet."
            r["status"] = "partly" if r["status"] == "achieved" else r["status"]
    return out


def track_record(model, calls, briefs):
    promises = [dict(x, made=b["quarter"]) for b in briefs[:-1] for x in b["commitments"]]
    now = period_index(briefs[-1]["quarter"])
    if not promises:
        return dict(rating="Not rated", why="No checkable promises were found in the earlier calls.", rows=[], areas=[])
    later = {f"{c['quarter']}:{i}": dict(p, quarter=c["quarter"]) for c in calls[1:] for i, p in c["passages"].items()}
    first = calls[0]["quarter"]
    everything = {**{f"{first}:{i}": dict(p, quarter=first) for i, p in calls[0]["passages"].items()}, **later}
    ask = [dict(id=n, made_in=x["made"], promise=x["promise"], timeline=x["timeline"], due=x["due"],
                original_words=" ".join(everything[f"{x['made']}:{i}"]["text"] for i in x["src"])) for n, x in enumerate(promises, 1)]
    text = "PROMISES\n" + json.dumps(ask, ensure_ascii=False) + "\n\nLATER CALLS\n" + "\n\n".join(
        f"=== {c['quarter']} ===\n" + as_text(c["passages"], tag=c["quarter"] + ":") for c in calls[1:])

    def valid(d):
        r = d.get("results")
        return isinstance(r, list) and all(isinstance(x, dict) for x in r) and sorted(str(x.get("id")) for x in r) == sorted(str(a["id"]) for a in ask)
    answers = {int(x["id"]): x for x in model.ask(TRACK, text, valid, 8000)["results"]}

    rows, claims = [], []
    for n, x in enumerate(promises, 1):
        a = answers[n]
        status = a.get("status") if a.get("status") in {*POINTS, "on_track", "open", "no_update", "not_a_promise"} else "no_update"
        if status == "not_a_promise":
            continue
        src = [s for s in a.get("src") or [] if s in later and period_index(later[s]["quarter"]) > period_index(x["made"])] if isinstance(a.get("src"), list) else []
        said = str(a.get("outcome") or "")
        proven = any(later[s]["side"] == "MGMT" for s in src) and numbers(said) <= numbers(" ".join(later[s]["text"] for s in src) + " " + x["promise"])
        if status != "no_update" and not proven:
            status = "no_update"
        first_words = " ".join(everything[f"{x['made']}:{i}"]["text"] for i in x["src"])
        row = dict(topic=x["topic"], area=x["area"], made=x["made"], promise=x["promise"], timeline=x["timeline"], due=x["due"], condition=in_its_words(a.get("condition"), first_words),
                   made_pages=x["pages"], outcome=said if status != "no_update" else "Not mentioned in the later calls.",
                   where=sorted({(later[s]["quarter"], later[s]["page"]) for s in src}) if status != "no_update" else [])
        fixed = target_result(x, [b for b in briefs if period_index(b["quarter"]) > period_index(x["made"])])
        if fixed:
            status, row["outcome"], row["where"] = fixed
        elif status == "no_update":
            again = mentioned(x["topic"], later, x["made"], x["promise"])
            if again:
                status, row["where"], row["outcome"] = "open", again, "The topic came up again, but there is no clear result yet. Read the page."
        else:
            claims.append((row, f"Promise in {x['made']}: {x['promise']} ({x['timeline']}). Later: {said} So it was: {SHOW[status]}.",
                           [f"{x['made']}:{i}" for i in x["src"]] + src))
        row["status"] = on_track(row["outcome"]) if status == "on_track" else status
        rows.append(row)
    for n in second_opinion(model, [(t, s) for _, t, s in claims], everything if len(calls) > 1 else later):
        claims[n][0].update(status="open", outcome="Talked about again, but the two calls do not settle it clearly. Read the pages.")
    days = {b["quarter"]: call_day(c["passages"], c["quarter"], c.get("front") or "") or spoken_date(b.get("call_date")) for b, c in zip(briefs, calls)}
    for r in rows:
        by, last = None if r["due"] or not days.get(r["made"]) else deadline(r["timeline"], days[r["made"]]), days.get(briefs[-1]["quarter"])
        if by and last:                              # no fiscal period was named, but the words give a date
            r["by_date"] = f"{by.day} {MONTHS[by.month - 1].capitalize()} {by.year}"
            r["status"] = settle(r["status"], 0 if by < last else 2, 1)
        else:
            r["status"] = settle(r["status"], period_index(r["due"]), now)

    # The same promise repeated in several calls counts once: keep the first time it was made.
    seen, unique = set(), []
    for r in rows:
        key = (r["area"], squash(r["topic"]), r["due"])
        if key not in seen:
            seen.add(key)
            unique.append(r)
    unique = one_promise(unique)
    settled = [r for r in unique if r["status"] in POINTS]
    quiet = sum(r["status"] == "silent" for r in unique)
    quiet = f" {quiet} deadline{'s have' if quiet > 1 else ' has'} passed without a word in the later calls." if quiet else ""
    areas = []
    for a, name in AREAS.items():
        mine = [r for r in settled if r["area"] == a]
        if mine:
            areas.append(dict(area=name, kept=sum(POINTS[r["status"]] for r in mine), total=len(mine)))
    kept = sum(POINTS[r["status"]] for r in settled)
    out = dict(rows=unique, areas=sorted(areas, key=lambda a: a["kept"] / a["total"]), kept=kept, total=len(settled))
    if len(settled) < MIN_PROMISES:
        return dict(out, rating="Not rated", why=f"Only {len(settled)} promise(s) can be judged so far. At least {MIN_PROMISES} are needed." + quiet)
    share = kept / len(settled)
    return dict(out, rating="Delivers" if share >= .75 else "Mixed" if share >= .4 else "Falls short",
                why=f"Kept {kept:g} of {len(settled)} promises that can be judged." + quiet)
