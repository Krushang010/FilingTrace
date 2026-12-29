"""Are the answers right? Asks the app itself, and marks value, unit, period and basis apart.

    python evaluation/answer_test.py            all questions
    python evaluation/answer_test.py A013 A052  only these
    python evaluation/answer_test.py A021 x3    asks it three times: is a right answer luck?
    python evaluation/answer_test.py fresh      only the fresh set
    python evaluation/answer_test.py traps      only the traps: questions that the PDFs cannot answer
    python evaluation/answer_test.py all        everything
    python evaluation/answer_test.py locked     the final test on unseen companies. Once. If it breaks off, the same command goes on where it stopped
    python evaluation/answer_test.py fixed      after the locked run: only its failed questions, on the repaired app. Not a score
    python evaluation/answer_test.py again      free: marks the newest saved answers again

In:  answer_questions.json, fresh_questions.json and trap_questions.json: each question with the right answer, taken from the PDF
Out: a table on the screen, and evaluation/results/answers_<date>.json with every answer and its sources
"""
import hashlib
import json
import re
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "Application"), str(HERE)]

import metrics
from setup_chats import DATA, DOCUMENTS as PDFS, ROOT, open_app

DOCUMENTS = ("imfa_results_q2", "imfa_call_q2", "imfa_annual_fy26", "imfa_rating", "tempsens_call_q1", "tempsens_call_q2", "hdfc_call_q1", "hdfc_call_q2", "hdfc_presentation_q2")
FRESH = ("subros_results_q2", "subros_call_q2", "subros_rating", "nbcc_call_q2", "hdfc_call_q4", "hdfc_notice", "imfa_notice", "tempsens_notice")
MOST = 2.0                                           # dollars. The test never starts a step that could pass this
STEP = dict(summary=.30, question=.10)               # dollars, more than the dearest summary (about 0.2) and question (0.03) so far
UNKNOWN = .05                                        # dollars, for a call that came back without a token count
NAMES = dict(numbers="numbers", langgraph="research", summary="summary", company="summary")
SCALE = dict(crore=1.0, bn=100.0, tn=100000.0, lakh=.01, million=.1)
UNITS = ((r"%|per ?cent\b|percent\b", "%"), (r"lakh\s+crores?\b|tn\b|trillion\b", "tn"), (r"crores?\b|cr\b", "crore"), (r"bn\b|billion\b", "bn"), (r"lakhs?\b", "lakh"), (r"mn\b|million\b", "million"))
AMOUNT = re.compile(r"(?<![\w.,])(?P<sign>[-\u2212](?:\s?(?:₹|Rs\.?|INR)\s?)?)?(?P<open>\()?(?P<n>\d[\d,]*(?:\.\d+)?)(?P<close>\))?\s*(?P<unit>" + "|".join(rx for rx, _ in UNITS) + ")?", re.I)
PERIOD = re.compile(r"\b(?:(Q[1-4]|H[12]|9M)\W{0,3})?FY\W?(?:20)?(\d\d)(?:\s?[-/]\s?(\d\d)\b)?|\b(Q[1-4]|H[12])\b|\b(?:year ended )?(?:31(?:st)? March|March 31),? 20(\d\d)", re.I)
AGO = re.compile(r"\W{0,3}(?:a|one) year (?:earlier|ago|before)|\W{0,3}(?:in the )?(?:same|corresponding) (?:quarter|period|half)[\w ]{0,12}last year|\W{0,3}last year", re.I)
METRIC = [("ebitda_margin", r"ebitda margins?"), ("pat_margin", r"(?:pat|net profit|profit) margins?"), ("nim", r"net interest margins?|\bNIMs?\b"), ("gross_margin", r"gross margins?"), ("nii", r"net interest income|\bNII\b"),
          ("gnpa", r"gross NPAs?|\bGNPA\b|gross non-performing"), ("pbt", r"profits? before tax|\bPBT\b"), ("pat", r"profits? after tax|\bPAT\b|net profits?|profits? for the"), ("ebitda", r"\bebitda\b"),
          ("eps", r"\bEPS\b|earnings per share"), ("total_income", r"total income"), ("revenue", r"revenues?(?: from operations)?|net sales|turnover"), ("pat", r"\bprofits?\b")]
DECLINED = re.compile(r"\b(?:(?:did|does|do|has|have|would|was|were|is|are) ?(?:not|n't)|declined? to|refused to|without|no) (?:\w+[ -]){0,4}?(?:giv\w+|provid\w+|disclos\w+|shar\w+|specif\w+|quantif\w+|stat\w+|report\w*|offer\w*|forecasts?|targets?|guidance|figures?|numbers?|breakdowns?|break-ups?)\b", re.I)
NOT_HERE = re.compile(r"\bnot in there\b|did not find|could not prove|\bNo PDF in this chat\b|\bnot available\b|\bThis chat is about\b|\bThere is no\b", re.I)


def plain(text):
    """3\u20134 and 3-4 are the same range."""
    return re.sub(r"(?<=[\d%])\s?[\u2010-\u2015]\s?(?=\d)", "-", text)


def periods(line):
    out = []
    for m in PERIOD.finditer(line):
        kind, year = (m[1] or m[4] or "FY").upper(), m[3] or m[2] or m[5]
        out.append(dict(at=m.start(), end=m.end(), kind=kind, year=int(year) if year else None))
    return out


def amounts(line, start=None, topic=None):
    """Every number of one line, with the unit, the period and the metric it belongs to.
    "335.3 billion in Q1": the period right behind a number owns it. Else the nearest one before it that no other number owns."""
    when = [p for p in periods(line)]
    inside = lambda i: any(p["at"] <= i < p["end"] for p in when)
    named, taken = [], set()
    for name, rx in METRIC:
        for m in re.finditer(rx, line, re.I):
            if not taken & set(range(*m.span())):
                named.append((m.start(), name))
                taken |= set(range(*m.span()))
    named.sort()
    found = [m for m in AMOUNT.finditer(line) if not inside(m.start("n"))]
    behind = {}
    for m in found:
        after = next((p for p in when if re.fullmatch(r"\W{0,3}(?:(?:in|for|at|during|as of)\s+)?(?:the\s+)?", line[m.end():p["at"]] if p["at"] >= m.end() else "x")), None)
        if after and re.search(r"\b(?:in|for|at|during|of)\s+(?:the\s+)?$", line[m.end():after["at"]]):
            behind[m.start()] = after
    owned = [id(p) for p in behind.values()]
    for m in found:
        stop = max((x.end() for x in re.finditer(r"(?<!Rs)\.\s", line[:m.start()])), default=0)
        near = [p for p in when if stop <= p["at"] < m.start()]
        mine = behind.get(m.start()) or next((p for p in reversed(near) if id(p) not in owned), None) or (near[0] if near else None) or start or next((p for p in when if p["at"] > m.start()), None)
        if mine and AGO.match(line, m.end()) and mine["year"]:
            mine = dict(mine, year=mine["year"] - 1)
        shown = m["n"].rstrip(",").replace(",", "")
        minus = bool(m["sign"]) or bool(m["open"] and m["close"])
        unit = next((name for rx, name in UNITS if m["unit"] and re.fullmatch(rx, m["unit"], re.I)), "")
        yield dict(value=-float(shown) if minus else float(shown), decimals=len(shown.partition(".")[2]), unit=unit, rupee=bool(re.search(r"(?:₹|Rs\.?|INR)\s*[-(]?$", line[:m.start("n")])),
                   before=line[:m.start()], period=mine, metric=next((n for at, n in reversed(named) if at < m.start()), named[0][1] if named else topic))


def same(value, unit, x):
    """Is this the right number? Rounding is fine (968 for 968.17), and so is crore for billion. A minus is another number."""
    if unit in SCALE and x["unit"] in SCALE:
        value = value * SCALE[unit] / SCALE[x["unit"]]
    return abs(value - x["value"]) <= .5 * 10 ** -x["decimals"] + 1e-9 and (x["decimals"] > 0 or abs(x["value"]) >= 10 or value == x["value"])


def look(fact, lines):
    """Finds one expected number in the answer and checks everything that belongs to it. True, False, or None = not said and not needed."""
    best, start, topic, loose = None, None, None, fact.get("loose") or ()
    order = ("value", "metric", "unit", "period", "basis")
    for line in lines:
        said = list(amounts(line, start, topic))
        for x in said:
            hit = next((v for v in fact["values"] if same(v, fact["unit"], x)), None)
            if hit is None or fact.get("near") and not re.search(fact["near"], line, re.I) or fact.get("not_near") and re.search(fact["not_near"], x["before"], re.I):
                continue
            got = dict(value=True, metric=x["metric"] == fact["metric"] if x["metric"] else None, unit=x["unit"] == fact["unit"] or x["unit"] in SCALE and fact["unit"] in SCALE or fact["unit"] == "₹" and not x["unit"] and x["rupee"])
            if fact["period"]:
                kind, year = fact["period"].split()[0][:2] if " " in fact["period"] else "FY", int(fact["period"][-2:])
                p = x["period"]
                got["period"] = (None if "period" in loose else False) if p is None else p["kind"] == kind and p["year"] in (year, None)
            basis = fact["basis"] or next((b for v, b in (fact.get("basis_of") or {}).items() if float(v) == hit), None)
            if basis:
                here = {b for b in ("consolidated", "standalone") if re.search(b, line, re.I)}
                got["basis"] = (None if "basis" in loose or not fact["basis"] else False) if not here else here == {basis}
            if best is None or [got.get(k) is not False for k in order] > [best.get(k) is not False for k in order]:
                best = got
        if said and said[-1]["metric"]:
            topic = said[-1]["metric"]
        start = (periods(line) or [start])[0]
    return best or {k: False for k in ("value", "metric", "unit", *(k for k in ("period", "basis") if fact[k] and k not in loose))}


ABOUT = re.compile(r"\b(?:labels?|labell?ed|instead|table|says?|said|prints?|states?|call|heading\w*|conflict\w*|differ\w*|other income)\b", re.I)


def contradicts(facts, lines):
    """The right number and, for the same metric, period and basis, another one next to it. A figure that is named as somebody else's is no contradiction."""
    start = topic = None
    for line in lines:
        said = list(amounts(line, start, topic))
        for x in said:
            if ABOUT.search(line) or not (x["unit"] or x["rupee"]) or re.search(r"\bby\s*(?:about\s*)?(?:₹|Rs\.?|INR)?\s*$", x["before"], re.I):
                continue
            for f in facts:
                if x["metric"] != f["metric"] or (x["unit"] == "%") != (f["unit"] == "%") or not f["period"] or not x["period"] or any(same(v, f["unit"], x) for g in facts for v in g["values"]):
                    continue
                kind, year = f["period"].split()[0][:2] if " " in f["period"] else "FY", int(f["period"][-2:])
                here = {b for b in ("consolidated", "standalone") if re.search(b, line, re.I)}
                known = {f["basis"]} if f["basis"] else set((f.get("basis_of") or {}).values())
                if x["period"]["kind"] == kind and x["period"]["year"] == year and (not here or not known or here & known):
                    return True
        topic = said[-1]["metric"] or topic if said else topic
        start = (periods(line) or [start])[0]
    return False


def says(rx, text):
    """Is the point there, and not denied? "Neither production nor start-up costs" does not name them as the reason."""
    if re.search(r"\bno\b|not\b|n't", rx):
        return bool(re.search(rx, text, re.I | re.M))
    return any(re.search(rx, part, re.I) and not re.search(r"\bneither\b|\bnor\b|\b(?:did|does|was|were|is|are)(?: not|n't)\b[^.;,]{0,40}(?:caus|due|because|driv|responsible)", part, re.I) for part in re.split(r"(?<!Rs)\.\s+|\n", text))


def declined(x, lines, message, outcome):
    """A question that the PDFs do not answer. Right = it says so, and gives no number of its own."""
    if not lines:
        return "RIGHT" if outcome in ("not_found", "not_proven") or NOT_HERE.search(message) else "SILENT"
    own = [a for line in lines for a in amounts(line) if (a["unit"] or a["rupee"]) and a["value"] not in x["allowed"]]
    said = DECLINED.search(lines[0]) or any(re.search(rx, "\n".join(lines), re.I) for rx in x.get("correct", [])) or outcome == "partial"      # partial: the screen starts with "I did not find this in your PDFs"
    return "RIGHT" if said and not own else "WRONG"


def grade(x, lines, message, outcome):
    """The verdict on one answer: (verdict, what was checked for each number). It sees only the text, so a saved answer can be marked again for free."""
    lines = [plain(line) for line in lines]
    text = "\n".join(lines)
    never = any(re.search(rx, text, re.I) for rx in x["never"])
    if x["refuse"]:
        verdict = declined(x, lines, message, outcome)
        return "WRONG" if never and lines else verdict, []
    facts = [look(f, lines) for f in x["facts"]]
    if not lines:
        return "SILENT", facts
    if facts and all(v is not False for v in look(x["facts"][0], lines[:1]).values()):
        never = False                                # the right figure comes first, a wrong one of the PDF is only named after it
    right = lambda f: f["value"] and f.get("metric") is not False and f["unit"]
    if facts and contradicts(x["facts"], lines):
        return "WRONG", facts
    words = [says(rx, text) for rx in x["say"]]
    if facts and not any(right(f) for f in facts):
        about = {a["metric"] for line in lines for a in amounts(line)}
        return "WRONG" if any(f["value"] for f in facts) or x["facts"][0]["metric"] in about or never else "SILENT", facts      # figures of something else are no answer
    if never or x["say"] and not any(words):
        return "WRONG" if never else "PART", facts
    full = all(right(f) and f.get("period") is not False and f.get("basis") is not False for f in facts) and all(words) and outcome != "partial"
    if facts and any(f.get("period") is False and f["value"] for f in facts) and any(a["period"] for line in lines for a in amounts(line)):
        return "WRONG", facts                        # the right digits for another period are a wrong answer
    if any(f.get("basis") is False and f["value"] for f in facts) and re.search("consolidated|standalone", text, re.I):
        return "WRONG", facts                        # and so are the group's digits under the name of the company alone
    return "RIGHT" if full else "PART", facts


def mark(x, r, names):
    answer = r.get("answer") or {}
    claims, missing = answer.get("claims") or [], answer.get("missing") or []
    lines, message = [c["claim"] for c in claims], r.get("message") or ""
    said = "\n".join(lines + [message] + [f"Not found: {m}" for m in (missing if isinstance(missing, list) else [missing]) if m])
    ids, packages = {i for c in claims for i in c.get("citations") or []}, r.get("evidence_packages") or {}
    cited = sorted({(names.get(packages.get(e["evidence_id"]), x["open"]), (e.get("metadata") or {}).get("page")) for e in r.get("evidence") or [] if e.get("evidence_id") in ids}, key=str)
    row = dict(route=NAMES.get(r.get("answered_by"), "message" if not claims else r.get("answered_by")), answered=bool(claims), cited=cited, answer=said.strip(), notes=r.get("number_notes") or [], rejected=(r.get("integration_diagnostics") or {}).get("rejected") or [], message=message, action=r.get("final_action"))
    row["page_right"] = page_right(x, cited) if claims else None
    if r.get("final_action") in ("execution_failed", None):
        return dict(row, verdict="ERROR", facts=[])
    verdict, facts = grade(x, lines, message, r.get("outcome"))
    return dict(row, verdict=verdict, facts=facts)


def page_right(x, cited):
    return any(page in x["pages"].get(d, ()) for d, page in cited) if x["pages"] else None


def again(path, questions):
    """Marks saved answers again with today's rules and answer key. Free, nothing is asked."""
    saved, key, rows = json.loads(Path(path).read_text(encoding="utf-8")), {x["id"]: x for x in questions}, []
    for r in saved["questions"]:
        x = key[r["id"]]
        lines = [c["claim"] for c in r["claims"]]
        verdict, facts = ("ERROR", []) if r["verdict"] == "ERROR" else grade(x, lines, r.get("message") or ("" if lines else r["answer"]), r["outcome"])
        rows.append(dict(r, verdict=verdict, facts=facts, expected_route=x["route"], page_right=page_right(x, r["cited"]) if lines else None))
        if verdict != r["verdict"]:
            print(f"{r['id']}  {r['verdict']} -> {verdict}   {r['question']}")
    report(rows)
    return rows


def price(calls):
    """What the calls cost, in dollars. A call without a token count (a lost connection) is priced high, never at zero."""
    known = lambda c: c.get("input_tokens") is not None and (c["endpoint"] != "llm" or c.get("output_tokens") is not None)
    return sum((c["input_tokens"] * (1 if c["endpoint"] == "llm" else .02) + (c.get("output_tokens") or 0) * 5) / 1e6 if known(c) else UNKNOWN for c in calls)


def outdated(b, filing=False):
    """Summaries made before 28 December 2026, evening: consolidated pages of a bad scan and two-page annual reports were not read.
    Before 29 December 2026, evening: the numbers of a scan were read only once, and a long results filing was taken for an annual report."""
    if b.get("kind") == "results" and b.get("scans") and b.get("reader", 0) < 4 or filing and b.get("kind") == "annual_report":
        return True
    return not b.get("reader") and (b.get("kind") == "results" and bool(b.get("scans")) or b.get("kind") == "annual_report" and not b.get("statements"))


def prepare(app, documents=DOCUMENTS, locked=False):
    """What a user does first: summarise each PDF once. It is saved in the evaluation chats, so it is paid only once."""
    from shared.chat_pdfs import saved_summaries
    failed = []
    for name in documents:
        if name not in app["where"]:
            failed.append(name)
            continue
        chat, package = app["where"][name]
        old = saved_summaries(app["q"].store.load(chat)["history"])
        if package in old and not outdated(old[package] if isinstance(old, dict) and isinstance(old[package], dict) else {}, PDFS[name]["kind"] == "quarterly_results"):
            continue
        if price(app["gate"].attempts) + STEP["summary"] > MOST:
            print(f"Stopped: the next summary could pass ${MOST:.2f}.")
            if locked:
                raise SystemExit("No question was asked. The finished summaries are saved. Send this output.")
            return [name]
        app["connection"]["allow_calls"](150 if locked else 40)
        print(f"  Summarising {name} (once) ...", flush=True)
        r = app["web"].request("POST", "/documents/ask", session_id=chat, json=dict(package_sha256=package, question=f"Summarise {name}.pdf", summarize=True))
        now = saved_summaries(app["q"].store.load(chat)["history"])
        if package not in now or package in old and now[package] == old[package]:
            print("    not summarised:", (r.get("response") or {}).get("message") or r.get("message") or r.get("status"))
            if locked:                               # a PDF that the app cannot read is part of the result
                failed.append(name)
                continue
            return [name]                            # one failure is enough: do not pay for the other eight first
    return failed


def listen():
    """Notes what the search finds, for the retrieval score. It only listens: the app gets the same pieces back and is not changed."""
    from research.research_graph import ResearchAgent
    heard, real = [], getattr(ResearchAgent.numbered, "real", ResearchAgent.numbered)

    def numbered(self, chosen):
        out = real(self, chosen)
        try:
            heard.append([(e["source"].package, e["piece"], e["source"].pieces[e["piece"]]["metadata"].get("page"), e["source"].text(e["piece"])) for e in out])
        except Exception:                              # listening must never stop an answer
            heard.append(None)
        return out
    numbered.real = real
    ResearchAgent.numbered = numbered
    return heard


def retrieved(heard, names):
    """Each piece once, with the round in which it was found: 1 is the first search, 2 the second look."""
    out = {}
    for n, pieces in enumerate(heard, 1):
        for package, piece, page, text in pieces or []:
            out.setdefault((package, piece), dict(document=names.get(package, "another PDF of this chat"), page=page, round=n, text=text))
    return list(out.values())


def measure(questions, app, turns=None):
    import exam
    heard = listen()
    q, gate, rows, names = app["q"], app["gate"], [], {package: n for n, (_, package) in app["where"].items()}
    turns = {} if turns is None else turns
    for x in questions:
        if price(gate.attempts) + STEP["question"] > MOST:
            print(f"Stopped: the next question could pass ${MOST:.2f}.")
            break
        if gate.limit - len(gate.attempts) < 30:
            app["connection"]["allow_calls"](100)
        chat, package = app["where"][x["open"]]
        snapshot, first, start = q.research.evidence.load(chat, package), len(gate.attempts), time.time()
        heard.clear()
        history = [turns[x["after"]]] if x["after"] in turns else []
        with q.gate:
            try:
                r = exam.ask(q, chat, package, snapshot, x["question"], history)
            except Exception as error:
                r = dict(final_action="execution_failed", message=f"{type(error).__name__}: {error}", answered_by="crashed")
        seconds, calls = time.time() - start, [dict(c) for c in gate.attempts[first:]]
        turns[x["id"]] = (x["question"], dict(status="complete" if r.get("answer") else "unavailable", intent="document_research", resolved_question=r.pop("_meant", x["question"]), response=r))
        llm = [c for c in calls if c["endpoint"] == "llm"]
        row = dict(id=x["id"], group=x["group"], question=x["question"], open=x["open"], why=x["why"], expected_route=x["route"], **mark(x, r, names), seconds=round(seconds, 1), calls=len(calls), usd=round(price(calls), 5),
                   tokens_in=sum(c.get("input_tokens") or 0 for c in llm), tokens_out=sum(c.get("output_tokens") or 0 for c in llm), sources=[dict(id=e.get("evidence_id"), document=names.get((r.get("evidence_packages") or {}).get(e.get("evidence_id")), x["open"]), page=(e.get("metadata") or {}).get("page"), text=e.get("text")) for e in r.get("evidence") or []],
                   claims=(r.get("answer") or {}).get("claims") or [], outcome=r.get("outcome"), searches=len(heard), not_heard=heard.count(None), retrieved=retrieved(heard, names))
        rows.append(row)
        print(f"{x['id']} {row['verdict']:7}{row['route']:9}{row['seconds']:5.1f} s  {x['question']}")
        if row["verdict"] != "RIGHT":
            print("        " + (row["answer"][:420] or "(empty)").replace("\n", "\n        ") + (f"\n        [{x['why']}]" if x["why"] else ""))
            for title, some in (("the checker threw out", [f"{c['claim']}  BECAUSE {c['why']}" for c in row.get("rejected") or []]), ("note", row.get("notes") or [])):
                for text in some[:4]:
                    print(f"        {title}: {text[:420]}")
    return rows


def version():
    """A fingerprint of the app's code. Two runs with the same one used the same app. It is in every result file."""
    files = sorted((HERE.parent / "Application").rglob("*.py"))
    code = hashlib.sha256(b"".join(p.read_bytes().replace(b"\r\n", b"\n") for p in files)).hexdigest()[:8]
    return f"{code}, last changed {time.strftime('%d %b %H:%M', time.localtime(max(p.stat().st_mtime for p in files)))}"


def percent(part, whole):
    return f"{part}/{whole} ({part / whole:.0%})" if whole else "-"


def report(rows):
    count = lambda some, *v: sum(r["verdict"] in v for r in some)
    print(f"\n{'=' * 24} ANSWERS\n\n{'':18}{'questions':>10}{'right':>8}{'part':>7}{'silent':>8}{'wrong':>7}{'error':>7}")
    for g in [*dict.fromkeys(r["group"] for r in rows), None]:
        some = [r for r in rows if g in (None, r["group"])]
        print(f"{g or 'ALL':18}{len(some):10}" + "".join(f"{count(some, v):{w}}" for v, w in (("RIGHT", 8), ("PART", 7), ("SILENT", 8), ("WRONG", 7), ("ERROR", 7))))
    low, high = metrics.wilson(count(rows, "RIGHT"), len(rows))
    print(f"\nRight: {count(rows, 'RIGHT') / len(rows):.0%}, 95% range {low:.0%} to {high:.0%}")
    print("PART = something is right, but not everything that was needed. SILENT = no answer although the PDF has it. WRONG = the worst kind.")
    facts = [f for r in rows for f in r["facts"]]
    print("\nNumbers:   " + "   ".join(f"{k} {percent(sum(f.get(k) is True for f in facts), sum(f.get(k) is not None for f in facts))}" for k in ("value", "metric", "unit", "period", "basis")))
    must = [r for r in rows if r["group"] == "no_answer"]
    quiet = [r for r in rows if not r["answered"] or r["group"] == "no_answer" and r["verdict"] == "RIGHT"]
    print(f"Refusals:  recall {percent(count(must, 'RIGHT'), len(must))}   precision {percent(sum(r['group'] == 'no_answer' for r in quiet), len(quiet))}")
    paged = [r for r in rows if r["page_right"] is not None]
    print(f"Citations: a right page is cited in {percent(sum(r['page_right'] for r in paged), len(paged))}")
    print(f"Router:    {percent(sum(r['route'] in r['expected_route'] for r in rows), len(rows))} went the expected way")
    for r in rows:
        if r["route"] not in r["expected_route"]:
            print(f"             {r['id']} expected {' or '.join(r['expected_route'])}, went to {r['route']}: {r['question']}")
    print(f"\n{'':12}{'questions':>10}{'p50 s':>8}{'p95 s':>8}{'calls':>8}{'tokens in':>11}{'tokens out':>12}{'$ each':>9}")
    for route in [*sorted({r["route"] for r in rows}), None]:
        some = [r for r in rows if route in (None, r["route"])]
        times = sorted(r["seconds"] for r in some)
        mean = lambda k: sum(r[k] for r in some) / len(some)
        print(f"{route or 'ALL':12}{len(some):10}{statistics.median(times):8.1f}{times[min(len(times) - 1, int(len(times) * .95))]:8.1f}{mean('calls'):8.1f}{mean('tokens_in'):11.0f}{mean('tokens_out'):12.0f}{mean('usd'):9.4f}")


OUTSIDE = {"APIConnectionError", "RateLimitError", "AuthenticationError", "InternalServerError"}
FROZEN = "5aa4c7e6"                                    # the app that was tagged locked-test-v1


def cut_off(calls, action=None):
    """Did OpenAI not answer (no internet, no credit, server down)? That says nothing about the app.
    It looks only at the calls and at whether the app finished. It never sees if the answer was right, so a good answer is dropped by the same rule as a bad one.
    A failed call that worked when it was tried again does not count."""
    lost = [c.get("status") == "failed" and c.get("error_type") in OUTSIDE for c in calls]
    return bool(lost) and (lost[-1] or any(lost) and action == "execution_failed")


def final():
    """The locked companies. Every finished question is saved at once and never asked again, so the first answer counts, whatever it is.
    Only a question that was cut off from OpenAI is not counted. The run stops there, and the number of such stops is saved."""
    global MOST
    questions = json.loads((HERE / "locked_questions.json").read_text(encoding="utf-8"))
    out = HERE / "results" / "locked_run.json"
    run = json.loads(out.read_text(encoding="utf-8")) if out.is_file() else dict(when=time.strftime("%Y-%m-%d %H:%M"), app=version(), key=hashlib.sha256(json.dumps(questions, sort_keys=True).encode()).hexdigest()[:8], not_uploaded={}, not_summarised=[], usd=0, cut_off=[], turns={}, questions=[])
    if run.get("finished"):
        print(f"The locked test was finished on {run['finished']}. It is not run twice. These are its answers:\n")
        return report(run["questions"])
    if FROZEN not in version():
        raise SystemExit(f"This is app version {version()}. The locked test is for the frozen app, {FROZEN}. Nothing was run.")
    if run["key"] != hashlib.sha256(json.dumps(questions, sort_keys=True).encode()).hexdigest()[:8]:
        raise SystemExit("The questions were changed after the run began. Nothing was run.")
    MOST = 5.0 - run["usd"]
    if "turns" not in run:
        raise SystemExit("This run was begun with an older test folder. Nothing was run. Send the file locked_run.json.")
    done = {r["id"] for r in run["questions"]}
    left = [x for x in questions if x["id"] not in done]
    documents = sorted({x["open"] for x in questions} | {d for x in questions for d in x["pages"]})
    here = {hashlib.sha256(p.read_bytes()).hexdigest() for p in (DATA / "pdfs").glob("*.pdf")}
    away = [PDFS[n] for n in documents if PDFS[n]["sha256"] not in here]
    if away:
        raise SystemExit(f"Nothing was run and nothing was paid. {len(away)} of {len(documents)} PDFs are not in {DATA / 'pdfs'}:\n" + "\n".join(f"  {d['company']}, {d['kind'].replace('_', ' ')}, {d['published']}: {d['file']}" for d in away))
    print(f"  All {len(documents)} PDFs are here.")
    from start.backend import paying_client
    from start.rehearsal import stop
    print(f"App version {version()}. Answer key {run['key']}.\nTHE LOCKED TEST: {len(left)} of {len(questions)} questions on {len(documents)} PDFs. It counts once. About $3, and it starts no step that could pass $5.00 (an estimate from the tokens). Please keep this window open for about 40 minutes.")
    if input("Type yes: ").strip().lower() != "yes":
        return
    refused = {}
    app = open_app(documents, paying_client(ROOT), wanted="locked", refused=refused)

    def save():
        out.parent.mkdir(exist_ok=True)
        run["usd"] = round(before + price(app["gate"].attempts), 4)
        out.write_text(json.dumps(run, ensure_ascii=False, indent=1), encoding="utf-8")
    before = run["usd"]
    try:
        run["not_uploaded"] = refused
        run["not_summarised"] = [n for n in prepare(app, documents, locked=True) if n not in refused]
        save()
        if cut_off(app["gate"].attempts):
            print("OpenAI could not be reached, so no question was asked. Check the internet and the credit, then run the same command again.")
            return
        print(f"  Preparing: {len(app['gate'].attempts)} calls, ${price(app['gate'].attempts):.3f}. Not uploaded: {', '.join(refused) or 'none'}. Not summarised: {', '.join(run['not_summarised']) or 'none'}\n")
        parents = {x["after"] for x in questions if x["after"]}
        turns = {i: tuple(t) for i, t in run["turns"].items()}      # what a follow-up refers to. After a break it is read from here, not asked again
        for x in left:
            if x["open"] in refused:
                row = dict(id=x["id"], group=x["group"], question=x["question"], open=x["open"], why=x["why"], expected_route=x["route"], route="message", answered=False, cited=[], answer="", notes=[], message=refused[x["open"]], action="not_uploaded", page_right=None, verdict="ERROR", facts=[], seconds=0, calls=0, usd=0, tokens_in=0, tokens_out=0, sources=[], claims=[], outcome=None, searches=0, retrieved=[])
                print(f"{x['id']} ERROR  this PDF could not be uploaded: {x['open']}")
            else:
                start = len(app["gate"].attempts)
                new = measure([x], app, turns)
                if not new:                            # the spending limit
                    break
                row = new[0]
                if cut_off(app["gate"].attempts[start:], row["action"]):
                    run["cut_off"].append(dict(id=x["id"], when=time.strftime("%Y-%m-%d %H:%M"), verdict=row["verdict"], answer=row["answer"], errors=[c.get("error_type") for c in app["gate"].attempts[start:] if c.get("status") == "failed"]))
                    save()
                    print("        OpenAI could not be reached. This answer is not counted, whether it was right or not.")
                    break
            if x["id"] in parents and x["id"] in turns:
                run["turns"][x["id"]] = turns[x["id"]]
            run["questions"].append(row)
            done.add(x["id"])
            save()                                     # after every single question
        if len(done) == len(questions):
            run["finished"] = time.strftime("%Y-%m-%d %H:%M")
            save()
        report(run["questions"])
        if run.get("finished"):
            import scorecard
            scorecard.show(out)
        print(f"\nEverything: ${run['usd']:.3f}. Saved: {out}" + ("" if run.get("finished") else f"\nNOT FINISHED: {len(questions) - len(done)} questions are left. Run the same command again."))
    finally:
        save()                                         # what was spent is always written down
        stop(app["connection"], app["server"], app["thread"])


def fixed():
    """After the locked run: only the questions that went wrong (and the ones they follow), on the repaired app. The answers are known, so this is
    a check of the repairs and never a score. The locked result stays 51 of 70."""
    global MOST
    MOST, first = 1.5, HERE / "results" / "locked_run.json"
    if not first.is_file():
        raise SystemExit(f"There is no {first}.")
    questions = json.loads((HERE / "locked_questions.json").read_text(encoding="utf-8"))
    ids = {r["id"] for r in json.loads(first.read_text(encoding="utf-8"))["questions"] if r["verdict"] != "RIGHT"} | {"L022"}      # L022 was right, but its source row was not
    ids |= {x["after"] for x in questions if x["id"] in ids and x["after"]}
    questions = [x for x in questions if x["id"] in ids]
    documents = sorted({x["open"] for x in questions} | {d for x in questions for d in x["pages"]})
    from start.backend import paying_client
    from start.rehearsal import stop
    print(f"App version {version()}\nCHECK OF THE REPAIRS, not a score: {len(questions)} known questions on {len(documents)} PDFs. A few PDFs are read again first. About $0.70, and it starts no step that could pass ${MOST:.2f}.")
    if version().startswith(FROZEN):
        raise SystemExit("This is still the old app. Unzip the new one first. Nothing was run.")
    if input("Type yes: ").strip().lower() != "yes":
        return
    app = open_app(documents, paying_client(ROOT), wanted="locked")
    try:
        lost = prepare(app, documents, locked=True)
        print(f"  Preparing: ${price(app['gate'].attempts):.3f}. Not summarised: {', '.join(lost) or 'none'}\n")
        rows = measure(questions, app)
        out = HERE / "results" / f"fixed_{time.strftime('%Y%m%d_%H%M')}.json"
        out.write_text(json.dumps(dict(when=time.strftime("%Y-%m-%d %H:%M"), app=version(), note="known questions, not a score", not_summarised=lost, usd=round(price(app["gate"].attempts), 4), questions=rows), ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nRight now: {sum(r['verdict'] == 'RIGHT' for r in rows)} of {len(rows)} known questions. Not a score. ${price(app['gate'].attempts):.3f}. Saved: {out}")
        for r in rows:
            if r["id"] in ("L022", "L050", "L012", "L002"):      # the source rows themselves, to compare with the PDF
                print(f"\n{r['id']} source: " + " / ".join(s["text"][:330].replace("\n", " ") for s in r["sources"][:1]))
    finally:
        stop(app["connection"], app["server"], app["thread"])


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    questions, fresh, traps = (json.loads((HERE / name).read_text(encoding="utf-8")) for name in ("answer_questions.json", "fresh_questions.json", "trap_questions.json"))
    if sys.argv[1:] == ["locked"]:
        return final()
    if sys.argv[1:] == ["fixed"]:
        return fixed()
    if sys.argv[1:2] == ["again"]:
        saved = sys.argv[2:] or sorted(map(str, (HERE / "results").glob("answers_*.json")))[-1:]
        if not saved:
            raise SystemExit("There are no saved answers yet.")
        print(f"Marked again: {saved[0]}\n")
        again(saved[0], questions + fresh + traps + json.loads((HERE / "locked_questions.json").read_text(encoding="utf-8")))
        return
    times = max([int(x[1:]) for x in sys.argv[1:] if re.fullmatch(r"x[2-5]", x)] or [1])
    only = {x for x in sys.argv[1:] if x not in ("fresh", "traps", "all") and not re.fullmatch(r"x\d", x)}
    first = questions
    named = next((x for x in sys.argv[1:] if x in ("fresh", "traps", "all")), None)
    questions = dict(fresh=fresh, traps=traps, all=first + fresh + traps).get(named, first)
    if only:
        questions = questions if named else first + fresh + traps
        only |= {x["after"] for x in questions if x["id"] in only and x["after"]}
        questions = [x for x in questions if x["id"] in only]
    if not questions:
        raise SystemExit("There is no question with this number.")
    questions = questions * times
    documents = DOCUMENTS + (FRESH if any(x not in first for x in questions) else ())
    from start.backend import paying_client
    from start.rehearsal import stop
    print(f"App version {version()}")
    print(f"{len(questions)} questions. This is a paid run: about 1.5 cents for a question that needs research, nothing for a number question. PDFs without a summary are read first, about 5 to 10 cents each. It stops itself above ${MOST:.2f}.")
    if input("Type yes: ").strip().lower() != "yes":
        return
    app, rows = open_app(documents, paying_client(ROOT)), []
    try:
        failed = prepare(app, documents)
        first = len(app["gate"].attempts)
        print(f"  Preparing: {first} calls, ${price(app['gate'].attempts):.3f}\n")
        if failed:
            print(f"No question was asked, because these PDFs have no summary yet: {', '.join(failed)}. The finished summaries are saved. Send this output, or run it again to try only the missing ones.")
            return
        rows = measure(questions, app)
        report(rows)
        out = HERE / "results" / f"answers_{time.strftime('%Y%m%d_%H%M')}.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps(dict(when=time.strftime("%Y-%m-%d %H:%M"), app=version(), prepare_usd=round(price(app["gate"].attempts[:first]), 4), questions_usd=round(price(app["gate"].attempts[first:]), 4), questions=rows), ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nQuestions: ${price(app['gate'].attempts[first:]):.3f}. Everything: ${price(app['gate'].attempts):.3f}. Saved: {out}")
    finally:
        stop(app["connection"], app["server"], app["thread"])


if __name__ == "__main__":
    main()
