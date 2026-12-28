"""One company, all its PDFs: writes one answer from facts that were already checked.

In:  checked facts and figures
Out: a short report with links
"""
import re
from datetime import date
from html import escape

from reading.annual_report import NAMES
from shared.checks import second_opinion
from shared.text_tools import MONTHS, NEW, SPLIT, STAGE, listed, month_end, numbers, plain, spoken_date
from summaries.call_summary import COMMONPLACE
from summaries.prompts import BRIEF, BRIEF_TASK

DOC_NAME = {"call": "earnings call", "presentation": "presentation", "annual_report": "annual report", "rating": "credit rating", "results": "results", "order": "order notice"}


def doc_day(kind, b):
    """When was this document made? From the document itself. If it does not say, a cautious guess from its period."""
    day = spoken_date(b.get("call_date") if kind == "call" else b.get("date"))
    if day:
        return day, True
    m = re.match(r"(?:Q([1-4])\s*)?FY(\d\d)", str(b.get("quarter") or b.get("period") or ""))
    return (month_end(1999 + int(m[2]), 3 + 3 * int(m[1] or 4) + 1), False) if m else (None, False)


def brief_facts(docs, figures=()):
    """docs: [(package, kind, data)]. Everything the summaries already proved, newest document first. figures: [(text, [(package, page)])] by code."""
    out, dated = {}, []
    for package, kind, b in docs:
        day, sure = doc_day(kind, b)
        name = f"{b.get('quarter') or b.get('period') or ''} {DOC_NAME.get(kind, 'document')}".strip()
        dated.append(dict(package=package, kind=kind, b=b, day=day, sure=sure, name=name))
    dated.sort(key=lambda d: (d["day"] is not None, d["day"] or date(1900, 1, 1)), reverse=True)

    def add(d, kind, text, pages, won=False, item=None):
        text = " ".join(plain(text).split())
        if text and pages:
            out[len(out) + 1] = dict(page=0, side="DOC", speaker="", text=text, kind=kind, won=won, item=item, doc=d["name"], package=d["package"], day=d["day"], sure=d["sure"], links=[(d["package"], n, d["name"]) for n in pages[:3]])
    for text, links in figures:
        out[len(out) + 1] = dict(page=0, side="CALCULATED", speaker="", text=text, kind="NUMBER", doc="numbers", package=None, day=None, sure=True, links=[(p, n, next((d["name"] for d in dated if d["package"] == p), "document")) for p, n in links][:3])
    for d in dated:
        b = d["b"]
        for x in b.get("new") or []:
            add(d, "NEW", f"{x['what']}: {x['text']} Stage: {STAGE.get(x['stage'], 'not stated').lower()}.", x["pages"], x.get("type") == "customer" and x.get("stage") in ("done", "underway"), x)
        for x in b.get("takeaways") or []:
            add(d, "MAIN POINT", f"{x['lead']}: {x['text']}", x["pages"])
        for x in (b.get("commitments") or []) + (b.get("plans") or []):
            add(d, "PLAN", f"{x.get('topic') or ''}: {x['promise']} Timeline: {x['timeline']}", x["pages"])
        for x in b.get("flags") or []:
            add(d, "WARNING", x["text"], x["pages"])
        for x in b.get("unanswered") or []:
            add(d, "UNCLEAR", x["text"], x["pages"])
        for x in b.get("facts") or []:
            add(d, "BUSINESS NUMBER", f"{x['label']}: {x['value']}", x["pages"])
        for s in b.get("sections") or []:
            for x in s["bullets"]:
                add(d, "DETAIL", f"{x['lead']}: {x['text']}", x["pages"])
        st = b.get("statements") or {}
        for k in ("cfo", "capex", "free_cash", "debt", "receivables", "inventory", "dividend"):
            if k in (st.get("rows") or {}):
                now, old = st["rows"][k]
                add(d, "AUDITED NUMBER", f"{NAMES[k]} ({st['basis']}): ₹{now:,.2f} crore in {st['cols'][0]}, ₹{old:,.2f} crore in {st['cols'][1]}.", [st["pages"][k]])
        s = b.get("sentiment")
        if s and s.get("pages"):
            add(d, "TONE", f"Management sounded {s['label'].lower()}: {s['why']}", s["pages"])
    room, keep = 60000, {}
    rank = ["NUMBER", "NEW", "MAIN POINT", "PLAN", "WARNING", "AUDITED NUMBER", "UNCLEAR", "BUSINESS NUMBER", "TONE", "DETAIL"]
    for n, f in sorted(out.items(), key=lambda x: (rank.index(x[1]["kind"]), x[0])):      # very many PDFs: the details of the oldest go first
        room -= len(f["text"]) + 60
        if room > 0:
            keep[n] = f
    return {n: keep[n] for n in sorted(keep)}, dated


def day_text(d, sure=True):
    return f"{d.day} {MONTHS[d.month - 1].capitalize()} {d.year}" if d and sure else f"about {MONTHS[d.month - 1].capitalize()} {d.year}" if d else "date not given"


def same_topic(what, text, facts, company):
    """Is this text about the same topic? By its name, such as Kharkhoda. Without a name, every word of the topic must be there.
    "Compressors" alone does not make home appliances and Karsanpura one topic."""
    own = set(re.findall(r"[a-z]{3,}", company.lower()))
    words = {w.lower() for w in re.findall(r"[A-Za-z]{5,}", what)} - COMMONPLACE - own
    everything = " ".join(f["text"] for f in facts.values())
    names = {w for w in words if re.search(rf"\b{w}", everything, re.I) and not re.search(rf"\b{w}", everything)}
    found = lambda w: re.search(rf"\b{w}", text, re.I)
    return any(found(w) for w in names) if names else bool(words) and all(found(w) for w in words)


def big_wins(facts):
    """The largest orders and business won, by the rupee amount in the text. Found by code, so the short answer cannot forget them."""
    out = {}
    for n, f in facts.items():
        size = [float(m[1].replace(",", "")) for m in re.finditer(r"(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d+)?)\s*(?:crores?|cr)\b", f["text"], re.I)] if f.get("won") else []
        if size and max(size) not in out:
            out[max(size)] = n
    return [(size, out[size]) for size in sorted(out, reverse=True)[:3]]


def company_brief(model, company, docs, question, task, figures=(), table=None):
    """One answer about the company, written by the model from checked facts of all its documents, then checked again. Two calls."""
    facts, dated = brief_facts(docs, figures)
    if not facts:
        raise ValueError("There is nothing to write about yet.")
    line = lambda n, f: f"[{n}] {f['kind']} | {f['doc'] if f['kind'] != 'NUMBER' else 'worked out by code'}{' | ' + day_text(f['day'], f['sure']) if f['day'] else ''} | {f['text']}"
    text = f"COMPANY: {company}\nDOCUMENTS, newest first: " + "; ".join(f"{d['name']} ({day_text(d['day'], d['sure'])})" for d in dated) + f"\nQUESTION: {question}\n\nFACTS\n" + "\n".join(line(n, f) for n, f in facts.items())
    wins = big_wins(facts)
    if wins:
        text += "\n\nMUST BE IN \"answer\": the business won in " + " and ".join(f"[{n}]" for _, n in wins) + ", with the amounts, in one or two sentences."
    raw = model.ask(BRIEF + BRIEF_TASK[task], text, lambda d: isinstance(d.get("answer"), list) and isinstance(d.get("changes"), list), 14000)
    withheld, reworded = [], []

    def source_line(x):
        """The model's row failed a check. The topic is still news, so show the line that was already checked against the PDF: the newest one about it."""
        src = [n for n in (x.get("src") if isinstance(x.get("src"), list) else []) if type(n) is int and n in facts and facts[n].get("item")]
        named = [n for n in src if same_topic(str(x.get("what") or ""), facts[n]["text"], facts, company)] or src
        if not named:
            return None
        n = max(named, key=lambda n: (facts[n]["day"] is not None, facts[n]["day"] or date(1900, 1, 1), -n))
        it = facts[n]["item"]
        return dict(what=plain(it["what"]), now=plain(it["text"]), before="", stage=it.get("stage") if it.get("stage") in STAGE else "", type=it.get("type") if it.get("type") in NEW else "other",
                    src=[n], links=[list(l) for l in facts[n]["links"]], own=True)

    def proven(x, words):
        src = [n for n in dict.fromkeys(x.get("src") if isinstance(x.get("src"), list) else []) if type(n) is int and n in facts]
        words, have = plain(words), " ".join(f"{facts[n]['text']} {facts[n]['doc']} {day_text(facts[n]['day'], facts[n]['sure'])}" for n in src)
        if not src or not words.strip():
            why = "no source"
        elif re.search(r"\bfacts? \d|\[\d+\]", words):
            why = "it talks about its input"
        elif numbers(words) - numbers(have):
            why = "a number is not in its source"
        else:
            links = list(dict.fromkeys(l for n in src for l in facts[n]["links"]))
            x.update(src=src, links=[list(l) for l in links[:5]])
            return True
        withheld.append(f"{words} ({why})")
        return False
    b = dict(kind="company", company=company, question=question, task=task, documents=[dict(package=d["package"], name=d["name"], date=day_text(d["day"], d["sure"])) for d in dated], table=table)
    b["answer"] = [x for x in listed(raw, "answer")[:6] if proven(x, x.get("text"))]
    b["changes"] = listed(raw, "changes")[:10]
    for x in b["changes"]:
        x["bad"] = not (x.get("now") and proven(x, f"{x.get('what') or ''}: {x['now']} {x.get('before') or ''}"))
    b["story"] = [dict(title=str(s.get("title") or "More"), points=[x for x in listed(s, "points")[:4] if proven(x, f"{x.get('lead') or ''}: {x.get('text') or ''}")]) for s in listed(raw, "story")[:5]] if task == "report" else []
    b["watch"], b["unclear"] = ([x for x in listed(raw, k)[:5] if proven(x, x.get("text"))] for k in ("watch", "unclear"))
    todo = [(x, str(x["text"])) for x in b["answer"] + b["watch"] + b["unclear"]] + [(x, f"{x.get('lead')}: {x['text']}") for s in b["story"] for x in s["points"]]
    for x in [x for x in b["changes"] if not x["bad"]]:
        x["stage"], x["type"] = x.get("stage") if x.get("stage") in STAGE else "", x.get("type") if x.get("type") in NEW else "other"
        todo.append((x, f"{x['what']}: now: {x['now']}" + (f" | earlier: {x['before']}" if x.get("before") else "") + f" | Stage now: {STAGE.get(x['stage'], 'not stated')}"))
    if todo:                                             # an independent look: is every sentence what the cited facts say?
        cited = {n: dict(facts[n], text=line(n, facts[n]).split("] ", 1)[1]) for n in sorted({n for x, _ in todo for n in x["src"]})}
        for n, why in second_opinion(model, [(t, x["src"]) for x, t in todo], cited).items():
            withheld.append(f"{todo[n][1]} ({why})")
            todo[n][0]["bad"] = True
    for i, x in enumerate(b["changes"]):
        line_ = source_line(x) if x["bad"] else None
        if line_ and not any(y.get("src") == line_["src"] or not y["bad"] and line_["src"][0] in (y.get("src") or []) for y in b["changes"] if y is not x):
            b["changes"][i] = dict(line_, bad=False)
            reworded.append(line_["what"])
    for holder, key in [(b, k) for k in ("answer", "changes", "watch", "unclear")] + [(s, "points") for s in b["story"]]:
        holder[key] = [x for x in holder[key] if not x.get("bad")]
    b["story"] = [s for s in b["story"] if s["points"]]
    if not b["answer"] and not b["changes"]:
        raise ValueError("The written answer could not be proven from the documents.")
    for size, n in wins:                                 # code, not the model: is a large order missing from the short answer?
        if size not in {float(v) for x in b["answer"] for v in numbers(plain(x["text"]))}:
            b["answer"].append(dict(text=re.sub(r"\s*Stage: [^.]*\.$", "", facts[n]["text"]), src=[n], links=[list(l) for l in facts[n]["links"]]))
    for x in b["changes"]:                               # code, not the model: does a newer document also talk about this topic?
        seen = [facts[n]["day"] for n in x["src"] if facts[n]["day"]]
        newer = [f for f in facts.values() if f["day"] and seen and f["day"] > max(seen) and f["kind"] in ("NEW", "PLAN", "MAIN POINT") and same_topic(x["what"], f["text"], facts, company)]
        if newer:
            f = max(newer, key=lambda f: (f["kind"] == "NEW", f["day"]))
            x["newer"] = dict(text=f["text"], links=[list(l) for l in f["links"]])
    b["withheld"], b["reworded"] = withheld, reworded
    return b


def company_list(company, docs, question, task, figures, table, why):
    """The model did not answer. The same facts and figures are still there: every new item of every PDF, newest first. By code, free."""
    facts, dated = brief_facts(docs, figures)
    items = []
    for d in dated:
        for x in d["b"].get("new") or []:
            if x["pages"] and x["text"]:
                items.append(dict(what=plain(x["what"]), type=x["type"] if x.get("type") in NEW else "other", now=f"{plain(x['text'])}", before="", stage=x.get("stage") if x.get("stage") in STAGE else "",
                                  src=[], day=day_text(d["day"], d["sure"]), links=[[d["package"], n, d["name"]] for n in x["pages"][:3]]))
    return dict(kind="company", company=company, question=question, task=task, table=table, answer=[], changes=items, story=[], watch=[], unclear=[], withheld=[], plain=True,
                documents=[dict(package=d["package"], name=d["name"], date=day_text(d["day"], d["sure"])) for d in dated],
                notes=[f"This is not the written answer. {why} So this is the checked list from all PDFs, newest first. An older line can be overtaken by a newer one. Ask again for the written answer."])


def company_body(b, link):
    """The company page: the answer, the numbers, what changed, the story, what to watch."""
    e = lambda s: escape(str(s if s is not None else ""))
    short = {d["package"]: d["name"] for d in b["documents"]}

    def pages(links):
        out = []
        for p, n, name in links:
            label = f"{short.get(p, name)}, p. {n}"
            url = link(p) if link else None
            out.append(f'<a class="p" target="_blank" href="{e(url)}#page={n}">{e(label)}</a>' if url else f'<span class="p">{e(label)}</span>')
        return " ".join(out)
    part = lambda title, body: f"<section><h2>{e(title)}</h2>{body}</section>"
    bullets = lambda xs: "<ul>" + "".join(f"<li>{'<b>' + e(plain(x['lead']).rstrip(':')) + ':</b> ' if x.get('lead') else ''}{e(plain(x['text']))}{pages(x['links'])}</li>" for x in xs) + "</ul>"
    grid = lambda head, rows: '<div class="scroll"><table><tr>' + "".join(f"<th>{e(h)}</th>" for h in head) + "</tr>" + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table></div>"
    n = len(b["documents"])
    top = f"<h1>{e(b['company'])}</h1><div class='sub'>{'Company report' if b['task'] == 'report' else 'What is new'} · from {n} document{'s' if n > 1 else ''}, newest first: " + e("; ".join(f"{d['name']} ({d['date']})" for d in b["documents"])) + "</div>"
    if b.get("plain"):
        top += f"<p class='warn'>{e(b['notes'][0])}</p>"
    if b["answer"]:
        top += part("In short", "".join(f"<p>{e(plain(x['text']))} {pages(x['links'])}</p>" for x in b["answer"]))
    out, sums = [], []
    for t in b.get("table") or []:
        rows = [[f"<b>{e(r['name'])}</b>", f"{e(r['now'])} {pages(r['links'])}", e(r["prior"] or "–"), f"<span class='{'good' if r['change'].startswith('+') else 'bad' if r['change'].startswith('-') else ''}'>{e(r['change'])}</span>"] for r in t["rows"]]
        sums.append(part(f"Numbers, {t['period']}", "<p class='n'>Copied and calculated by code, not by the AI model. Compared like for like.</p>" + grid(["", t["period"], "A year earlier", "Change"], rows) + ("<details><summary>About these numbers</summary>" + "".join(f"<p class='n'>{e(x)}</p>" for x in t["notes"]) + "</details>" if t["notes"] else "")))
    out += sums if b["task"] == "report" else []
    if b["changes"]:
        colour = {"done": "good", "underway": "good", "planned": "warn", "exploring": "warn"}
        out.append(part("What changed", grid(["What", "Now", "Stage"], [[f"<b>{e(plain(x['what']))}</b><br><span class='n'>{e(NEW[x['type']])}</span>",
            e(plain(x["now"])) + (f"<br><span class='n'>Before: {e(plain(x['before']))}</span>" if x.get("before") else "") + pages(x["links"]) + (f"<br><span class='n warn'>A newer document also says: {e(x['newer']['text'])}</span>{pages(x['newer']['links'])}" if x.get("newer") else ""),
            f"<b class='{colour.get(x['stage'], '')}'>{e(stage_name(x))}</b>"] for x in b["changes"]])))
    out += sums if b["task"] != "report" else []
    out += [part(s["title"], bullets(s["points"])) for s in b["story"]]
    if b["watch"]:
        out.append(part("What to watch next", bullets(b["watch"])))
    if b["unclear"]:
        out.append(part("Unclear or different between documents", bullets(b["unclear"])))
    if b.get("notes") or b.get("older"):
        out.append("".join(f"<p class='n warn'>{e(x)}</p>" for x in (b.get("notes") or [])[1 if b.get("plain") else 0:]) + "".join(f"<p class='n'>{e(x)}</p>" for x in b.get("older") or []))
    if b.get("reworded"):
        out.append(f"<p class='n'>The AI's wording did not pass the check for: {e(', '.join(b['reworded']))}. The table shows the checked line from the PDF's own summary instead.</p>")
    if b["withheld"]:
        out.append(f"<details><summary>{len(b['withheld'])} AI statement{'s' if len(b['withheld']) > 1 else ''} not shown, with the reason</summary><ul>" + "".join(f"<li>{e(w)}</li>" for w in b["withheld"]) + "</ul></details>")
    out.append("<p class='n'>" + ("Collected by code from the checked summaries of these PDFs." if b.get("plain") else "Written by the AI model from facts that were checked against these PDFs, then checked again.") + " It can miss or simplify details. Not investment advice.</p>")
    return top + SPLIT + "".join(out)


def stage_name(x):
    """"Done" for business that was only won reads as if it had been delivered."""
    return "Won, not yet delivered" if x.get("type") == "customer" and x.get("stage") == "done" else STAGE.get(x.get("stage"), "Not stated")
