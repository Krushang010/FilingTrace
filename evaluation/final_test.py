"""The final test of V1: 70 questions on four companies that the app has never seen. One run, one account of $3.00, published good or bad.

    python evaluation/final_test.py check      free: are the PDFs, the questions and the answer key complete and right?
    python evaluation/final_test.py freeze     free: writes final_lock.json. After that neither the app nor the questions may change
    python evaluation/final_test.py run        PAID, once. After a break the same command goes on where it stopped
    python evaluation/final_test.py judge      PAID from the same account: is every sentence proven by its pages?
    python evaluation/final_test.py sheet      free: writes all 70 responses with its key and its pages to one file, for the reader. Without any verdict
    python evaluation/final_test.py report     free: shows the result, when every answer has been read
    python evaluation/final_test.py more 0.50  only if the money ended early and the owner approves 50 cents more. It is shown in the result

In:  final_documents.json, final_questions.json, and the PDFs in data/final/pdfs
     final_marks.json from the reader, and final_decisions.json from the owner where reader and code disagree
Out: results/final_run.json with every answer, results/final_account.json with every cent, and final_result.json to publish

How it is counted, fixed before the run
- The main score is right out of 70. Always 70. Partly right, silent, wrong and error are not right.
- Code cannot understand a sentence, so code gives no final verdict. All 70 responses are read, also refusals, questions back and errors, by somebody who
  has not built the app and does not see what the code thinks (final_grade.py). Where the two disagree, the owner looks at the page and decides. All such cases are published.
- A finished answer always counts, also if a call failed on the way. Only a question that was cut off from OpenAI and got no answer is asked again, three
  times at most. After that it counts as an error, inside the 70. Every such break is listed.
- No score is shown before all 70 questions are finished and read.
- sheet, judge and report refuse to work if the app, the questions, the key, this test or the saved answers changed after the freeze or the run.
- What this test does not measure: company, kind and period of each PDF are given with the upload, so the app's own recognition of a new PDF is not tested.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "Application"), str(HERE)]

import answer_test as A
import final_grade as G
import metrics
import setup_chats

ROOT, DATA, RESULTS = HERE.parent, HERE.parent / "data" / "final", HERE / "results"
LIMIT, FOR_JUDGE = 3.00, .40                          # dollars for everything together, and the part that is kept for the judge
TRIES = 3
GROUPS = {"figure": 18, "why": 18, "calculation": 8, "follow_up": 8, "several_pdfs": 6, "not_there": 8, "long_list": 4}
NAMES = {"figure": "Exact figures", "why": "Why and how", "calculation": "Calculations", "follow_up": "Follow-up questions", "several_pdfs": "Several PDFs together", "not_there": "Not in the PDFs", "long_list": "Complete lists"}
KINDS = ("quarterly_results", "earnings_transcript", "investor_presentation", "annual_report", "rating_update", "order_notice", "other")
ELSEWHERE = 20                                       # at least so many questions have their proof in another PDF than the open one
UNITS = ("crore", "lakh", "million", "bn", "tn", "%", "₹", "")
PERIOD = re.compile(r"(?:(?:Q[1-4]|H[12]|9M) )?FY\d\d")
solid = lambda text: re.sub(r"[^a-z0-9%]", "", str(text).lower().replace("\u20b9", ""))


def load(name):
    path = HERE / name
    if not path.is_file():
        raise SystemExit(f"{name} is missing. Nothing was run.")
    return json.loads(path.read_text(encoding="utf-8"))


def digest(*things):
    return hashlib.sha256(json.dumps(things, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


# ------------------------------------------------------------------ the questions

def for_app(x):
    """A question as it is written -> as answer_test marks it. A point counts when one of its phrases is in the answer."""
    phrase = lambda words: r"\s+".join(re.escape(w) for w in words.split())
    pages = {}
    for p in x.get("proof") or []:
        pages.setdefault(p["document"], []).append(p["page"])
    return dict(id=x["id"], group=x["group"], question=x["question"], open=x["open"], after=x.get("after"), why=x.get("why") or "", route=["numbers", "research", "summary", "message"],
                facts=[dict(basis=None, loose=[]) | f for f in x.get("facts") or []], say=["|".join(phrase(w) for w in p["words"]) for p in x.get("points") or []], never=["|".join(phrase(w) for w in x["wrong"])] if x.get("wrong") else [],
                pages=pages, refuse=x["group"] == "not_there", allowed=x.get("allowed") or [])


def elsewhere(x):
    """Is the proof only in PDFs that are not open?"""
    return bool(x.get("proof")) and all(p["document"] != x["open"] for p in x["proof"])


def faults(questions, documents, used=(), texts=None):
    """Everything that is not right with the questions and the key. Empty = ready. texts: document -> the text of each page, or None = not looked at."""
    out, seen = [], {}
    say = lambda i, what: out.append(f"{i}: {what}")
    for name, d in documents.items():
        for k in ("company", "kind", "file", "sha256"):
            if not d.get(k):
                say(name, f"{k} is missing")
        if not d.get("published") and not d.get("held"):
            say(name, "the date is missing: published, or held for a call")
        if d.get("kind") not in KINDS:
            say(name, f"kind must be one of {', '.join(KINDS)}")
        if d.get("kind") in KINDS[:4] and not re.fullmatch(r"20\d\d-\d\d-\d\d", str(d.get("period_end") or "")):
            say(name, "period_end is missing, such as 2026-09-30")
        if any(solid(d.get("company"))[:8] == solid(u)[:8] for u in used):
            say(name, f"{d['company']} was used before")
    if len({d.get("company") for d in documents.values()}) != 4:
        out.append(f"There must be 4 companies, there are {len({d.get('company') for d in documents.values()})}")
    if [x.get("id") for x in questions] != [f"F{n:03}" for n in range(1, 71)]:
        out.append("The numbers must be F001 to F070, in order, each once")
    for g, n in GROUPS.items():
        have = sum(x.get("group") == g for x in questions)
        if have != n:
            out.append(f"{NAMES[g]}: {have} questions, {n} are planned")
    for x in questions:
        i, g = x.get("id"), x.get("group")
        if g not in GROUPS or x.get("open") not in documents or not str(x.get("question") or "").strip():
            say(i, "group, open or question is not right")
            continue
        company = documents[x["open"]].get("company")
        if solid(x["question"]) in {solid(y["question"]) for y in seen.values() if documents[y["open"]].get("company") == company} and g != "follow_up":
            say(i, "the same question is asked twice about this company")
        for f in x.get("facts") or []:
            if not f.get("values") or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in f["values"]) or not f.get("metric") or f.get("unit") not in UNITS or f.get("period") and not PERIOD.fullmatch(f["period"]) or f.get("basis") not in (None, "consolidated", "standalone") or "period" not in f:
                say(i, f"this figure is not complete: {json.dumps(f, ensure_ascii=False)}")
            elif not f.get("names") and f["metric"] not in G.NAMES:
                say(i, f"{f['metric']} is not a known name: give the names it can have in an answer, such as \"names\": [\"order book\"]")
            elif f["unit"] == "%" and f["metric"] not in G.RATIOS and not f.get("ratio") and f.get("direction") not in ("up", "down"):
                say(i, f"{f['metric']} in % is a growth: direction must be up or down. If it is a share or a ratio, write \"ratio\": true")
        for p in x.get("points") or []:
            if not p.get("text") or not p.get("words") or not all(len(w.strip()) > 2 for w in p["words"]):
                say(i, "a point needs a text and phrases of three letters or more")
        if g == "not_there":
            if x.get("facts") or x.get("points"):
                say(i, "a question without an answer has no figures and no points")
            if not x.get("why"):
                say(i, "why is missing: how was it checked that the PDFs do not say it?")
        else:
            if not x.get("facts") and not x.get("points"):
                say(i, "there is nothing that a right answer must hold")
            if not x.get("proof"):
                say(i, "the proof is missing")
        if g in ("figure", "calculation") and not x.get("facts"):
            say(i, "a figure is needed")
        if g == "why" and not x.get("points") or g == "long_list" and len(x.get("points") or []) < 4:
            say(i, "points are missing: a list needs at least four")
        if g == "several_pdfs" and len({p.get("document") for p in x.get("proof") or []}) < 2:
            say(i, "the proof must come from at least two PDFs")
        if (g == "follow_up") != bool(x.get("after")):
            say(i, "after belongs to a follow-up question, and only to that")
        elif x.get("after") and (x["after"] not in seen or documents[seen[x["after"]]["open"]].get("company") != company):
            say(i, "after must name an earlier question about the same company")
        if not any(line.startswith(f"{i}: ") for line in out):      # the key is tried out: it must accept a good answer and refuse a bad one
            good, wrong = x.get("good"), x.get("bad")
            if g != "not_there" and (not good or G.first_look(x, [good], "", "answered")[0] != "RIGHT"):
                say(i, "the key does not accept its own good answer: " + ("good is missing" if not good else "; ".join(G.first_look(x, [good], "", "answered")[1])))
            if not wrong or G.first_look(x, [wrong], "", "answered")[0] == "RIGHT":
                say(i, "the key accepts its own bad answer" if wrong else "bad is missing: a wrong answer that sounds right")
        for p in x.get("proof") or []:
            if p.get("document") not in documents or documents[p["document"]].get("company") != company:
                say(i, "the proof must be in a PDF of the same company")
            elif not isinstance(p.get("page"), int) or len(solid(p.get("words") or "")) < 3:
                say(i, "a proof needs a page number and the exact words")
            elif texts and p["document"] in texts:
                pages = texts[p["document"]]
                if not 1 <= p["page"] <= len(pages):
                    say(i, f"{p['document']} has no page {p['page']}")
                elif solid(p["words"]) not in solid(pages[p["page"] - 1]) and not p.get("picture"):
                    there = [n for n, t in enumerate(pages, 1) if solid(p["words"]) in solid(t)][:3]
                    say(i, f"these words are not on page {p['page']} of {p['document']}: {p['words'][:80]}" + (f" (they are on {there})" if there else ""))
        seen[i] = x
    other = sum(elsewhere(x) for x in questions)
    if other < ELSEWHERE:
        out.append(f"Only {other} questions have their proof in another PDF than the open one, at least {ELSEWHERE} are planned")
    return out


def read_pdfs(documents):
    """The text of every page, and what the app could not take."""
    import pymupdf
    here, texts, bad = {hashlib.sha256(p.read_bytes()).hexdigest(): p for p in (DATA / "pdfs").glob("*.pdf")}, {}, []
    for name, d in documents.items():
        file = here.get(d.get("sha256"))
        if not file:
            bad.append(f"{name}: the PDF {d.get('file')} is not in {DATA / 'pdfs'}, or it is another version")
            continue
        with pymupdf.open(file) as pdf:
            texts[name] = [p.get_text() for p in pdf]
        if len(texts[name]) > 500 or file.stat().st_size > 50 * 1024 ** 2:
            bad.append(f"{name}: {len(texts[name])} pages, {file.stat().st_size / 1024 ** 2:.0f} MB. The app takes at most 500 pages and 50 MB")
    return texts, bad


def check():
    documents, questions = load("final_documents.json"), load("final_questions.json")
    texts, bad = read_pdfs(documents)
    bad += faults(questions, documents, {d["company"] for d in load("documents.json").values()}, texts)
    print(f"{len(questions)} questions, {len(documents)} PDFs, {len({d.get('company') for d in documents.values()})} companies. Proof in another PDF: {sum(elsewhere(x) for x in questions)}. Proof read from a picture, so a person must look: "
          + (", ".join(x["id"] for x in questions if any(p.get("picture") for p in x.get("proof") or [])) or "none"))
    for b in bad:
        print("  " + b)
    print("\nREADY." if not bad else f"\nNOT READY: {len(bad)} things to correct.")
    return not bad


# ------------------------------------------------------------------ what must not change

def state():
    code = lambda folder, rx="*.py": hashlib.sha256(b"".join(p.name.encode() + p.read_bytes().replace(b"\r\n", b"\n") for p in sorted((ROOT / folder).rglob(rx)))).hexdigest()[:12]
    marks = hashlib.sha256(b"".join((HERE / n).read_bytes().replace(b"\r\n", b"\n") for n in ("final_test.py", "final_grade.py", "answer_test.py", "judge.py", "metrics.py", "setup_chats.py"))).hexdigest()[:12]
    return dict(application=code("Application"), app=code("app"), test=marks, questions=digest(load("final_questions.json")), documents=digest(load("final_documents.json")), limit=LIMIT)


def freeze():
    if (RESULTS / "final_run.json").is_file():
        raise SystemExit("The test has begun. Nothing can be frozen again.")
    if not check():
        raise SystemExit("Not frozen.")
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    except OSError:
        commit = ""
    (HERE / "final_lock.json").write_text(json.dumps(dict(state(), commit=commit, when=time.strftime("%Y-%m-%d %H:%M")), indent=1), encoding="utf-8")
    print("\nFROZEN. Commit final_questions.json, final_documents.json and final_lock.json now, before the run.")


def unchanged():
    lock, now = load("final_lock.json"), state()
    other = [k for k, v in now.items() if lock.get(k) != v]
    if other:
        raise SystemExit(f"Changed since the freeze: {', '.join(other)}. Nothing was done.")
    return lock


# ------------------------------------------------------------------ the money

class NoMoney(RuntimeError):
    pass


PRICE_IN, PRICE_OUT, PRICE_EMBED = 1 / 1e6, 5 / 1e6, .02 / 1e6      # dollars per token, list prices of gpt-6.1-terra and text-embedding-3-small on 31 December 2026
AROUND, ONE_PICTURE, LONGEST = 2000, 20_000, 128_000                  # tokens: the frame around a message, a picture, an answer without a stated maximum


def highest(kind, kw):
    """The most that a call can cost at list prices. A token has at least one byte, so a text never has more tokens than bytes. The answer has a stated maximum.
    Only the number for a picture is a high guess: how many tokens a picture has is decided by OpenAI."""
    size = lambda text: len(str(text).encode("utf-8"))
    if kind == "embedding":
        texts = kw.get("input")
        return sum(map(size, [texts] if isinstance(texts, str) else texts)) * PRICE_EMBED
    parts = kw.get("input")
    parts = [parts] if isinstance(parts, str) else [c for m in parts or [] for c in (m["content"] if isinstance(m.get("content"), list) else [m.get("content") or ""])]
    text = sum(size(p if isinstance(p, str) else p.get("text") or "") for p in parts) + size(kw.get("instructions") or "") + size(json.dumps(kw.get("text") or "", default=str, ensure_ascii=False))
    pictures = sum(isinstance(p, dict) and p.get("type") == "input_image" for p in parts)
    most = kw.get("max_output_tokens")
    return (text + AROUND + pictures * ONE_PICTURE) * PRICE_IN + (LONGEST if most is None else most) * PRICE_OUT


def real(kind, r):
    u = getattr(r, "usage", None)
    if kind == "embedding":
        n = getattr(u, "total_tokens", None)
        return None if n is None else n * PRICE_EMBED
    into, out = getattr(u, "input_tokens", None), getattr(u, "output_tokens", None)
    return None if into is None or out is None else into * PRICE_IN + out * PRICE_OUT


class Account:
    """The OpenAI client of the whole test. Reading, answers, tries again and the judge all pay from one file, also after a restart.
    The highest price is written down before a call and replaced by the real one after it. So a call that broke off, or a power cut, counts in full."""

    def __init__(self, client, path, limit=LIMIT):
        self.client, self.path, self.limit, self.lock, self.phase, self.stopped = client, Path(path), limit, threading.RLock(), "reading", ""
        self.book = json.loads(self.path.read_text(encoding="utf-8")) if self.path.is_file() else dict(limit=limit, paid={}, open={}, calls={}, number=0)
        if round(self.book["limit"], 6) != limit:
            raise SystemExit("The limit was changed after the test began. Nothing was run.")
        for phase, dollars in self.book["open"].values():      # these were on their way when the program ended
            self.book["paid"][phase] = self.book["paid"].get(phase, 0) + dollars
        self.book["open"] = {}
        self.responses = SimpleNamespace(create=lambda **kw: self.pay("llm", client.responses.create, kw))
        self.embeddings = SimpleNamespace(create=lambda **kw: self.pay("embedding", client.embeddings.create, kw))
        self.save()

    def close(self):
        getattr(self.client, "close", lambda: None)()

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        new = self.path.with_suffix(".tmp")
        new.write_text(json.dumps(self.book, indent=1), encoding="utf-8")
        for wait in (.05, .2, 1, 3, None):           # Windows can hold a file for a moment, for a virus scan
            try:
                return os.replace(new, self.path)
            except PermissionError:
                if wait is None:
                    raise
                time.sleep(wait)

    def spent(self):
        with self.lock:
            return sum(self.book["paid"].values()) + sum(d for _, d in self.book["open"].values())

    def left(self):
        """For the present part. What is kept for the judge is not there for the others."""
        with self.lock:
            kept = 0 if self.phase == "judge" else max(0.0, FOR_JUDGE - self.book["paid"].get("judge", 0))
            return self.limit + sum(m["dollars"] for m in self.book.get("more", [])) - kept - self.spent()

    def pay(self, kind, call, kw):
        most = highest(kind, kw)
        with self.lock:
            if "more than the" in self.stopped:
                raise NoMoney(self.stopped)
            if most > self.left() + 1e-12:
                self.stopped = f"a call could cost up to ${most:.3f}, and ${max(0.0, self.left()):.3f} is left for this part"
                raise NoMoney(self.stopped)
            self.book["number"] += 1
            n, phase = str(self.book["number"]), self.phase
            self.book["open"][n], self.book["calls"][phase] = [phase, most], self.book["calls"].get(phase, 0) + 1
            self.save()                              # first on the disk, then the call
        price = None
        try:
            r = call(**kw)
            price = real(kind, r)
            return r
        finally:
            with self.lock:
                self.book["open"].pop(n, None)
                self.book["paid"][phase] = self.book["paid"].get(phase, 0) + (most if price is None else price)
                if price is not None and price > most + 1e-12:      # must not happen. If it does, no further call is made
                    self.stopped = f"a call cost ${price:.3f}, more than the ${most:.3f} that was set aside for it"
                self.save()


# ------------------------------------------------------------------ the run

def keep(path, thing):
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_suffix(".tmp")
    new.write_text(json.dumps(thing, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(new, path)


FINISHED = ("answered", "partial", "not_found", "not_proven", "outside")


def finished_answer(row):
    return bool(row["answered"] or row["outcome"] in FINISHED)


def broken(calls, row, tries):
    """Did this question get no answer because OpenAI was cut off? -> "again", "error" after the last try, or "".
    A finished answer counts, right or wrong, also if a call failed on the way."""
    if finished_answer(row) or not A.cut_off(calls, row["action"]):
        return ""
    return "again" if tries < TRIES else "error"


def nothing(x, message):
    return dict(id=x["id"], group=x["group"], question=x["question"], open=x["open"], why=x["why"], expected_route=x["route"], route="message", answered=False, cited=[], answer="", notes=[], message=message, action="execution_failed", page_right=None,
                verdict="ERROR", facts=[], seconds=0, calls=0, usd=0, tokens_in=0, tokens_out=0, sources=[], claims=[], outcome=None, searches=0, retrieved=[])


def use_final(documents):
    """The parts that were made for the older sets now look at this one."""
    documents = {n: dict(period_end=None, held=None, published=None) | d | dict(set="final") for n, d in documents.items()}
    setup_chats.DATA, setup_chats.DOCUMENTS, A.PDFS, A.MOST = DATA, documents, documents, float("inf")      # the account is the only limit
    return documents


def run(client=None, ask=input):
    lock, documents, questions = unchanged(), use_final(load("final_documents.json")), load("final_questions.json")
    out, items = RESULTS / "final_run.json", [for_app(x) for x in questions]
    book = json.loads(out.read_text(encoding="utf-8")) if out.is_file() else dict(when=time.strftime("%Y-%m-%d %H:%M"), lock=lock, not_uploaded={}, not_summarised=None, tries={}, breaks=[], turns={}, questions=[])
    if book["lock"] != lock:
        raise SystemExit("This run was begun with another frozen version. Nothing was run.")
    if book.get("finished"):
        print(f"The test was finished on {book['finished']}. It is not run twice.")
        return None
    _, bad = read_pdfs(documents)
    if bad:
        raise SystemExit("Nothing was run and nothing was paid.\n  " + "\n  ".join(bad))
    done = {r["id"] for r in book["questions"]}
    from start.backend import paying_client
    from start.rehearsal import stop
    account = Account(client or paying_client(ROOT), RESULTS / "final_account.json")
    print(f"THE FINAL TEST: {70 - len(done)} of 70 questions, {len(documents)} PDFs. It counts once.\nSpent so far ${account.spent():.3f} of ${LIMIT:.2f}. ${FOR_JUDGE:.2f} is kept for the judge. The amounts follow token counts and list prices, not the bill of OpenAI.\nPlease keep this window open for about an hour.")
    if ask("Type yes: ").strip().lower() != "yes":
        return None
    refused = {}
    app = setup_chats.open_app(sorted(documents), account, wanted="final", refused=refused)
    turns, parents = {i: tuple(t) for i, t in book["turns"].items()}, {x["after"] for x in items if x["after"]}
    try:
        book["not_uploaded"] = refused
        if book["not_summarised"] is None:
            app["connection"]["allow_calls"](150)
            lost = [n for n in A.prepare(app, sorted(documents), locked=True) if n not in refused]
            if account.stopped:
                return print(f"\nSTOPPED by the money limit while reading: {account.stopped}. No question was asked. Send this output.")
            if A.cut_off(app["gate"].attempts):
                return print("\nOpenAI could not be reached, so no question was asked. Check the internet and the credit, then run the same command again.")
            book["not_summarised"] = lost
            keep(out, book)
            print(f"  Reading is done: ${account.spent():.3f}. Not uploaded: {', '.join(refused) or 'none'}. Not summarised: {', '.join(lost) or 'none'}\n")
        account.phase = "answers"
        for x in items:
            if x["id"] in done:
                continue
            if x["open"] in refused:
                row = nothing(x, refused[x["open"]])
            else:
                book["tries"][x["id"]] = book["tries"].get(x["id"], 0) + 1
                keep(out, book)
                start = len(app["gate"].attempts)
                with quiet():
                    row = A.measure([x], app, turns)[0]
                calls = app["gate"].attempts[start:]
                if account.stopped and not finished_answer(row):      # no answer of the app, so it is not counted. It is asked when there is money again
                    book["tries"][x["id"]] -= 1
                    book["breaks"].append(dict(id=x["id"], when=time.strftime("%Y-%m-%d %H:%M"), reason="money limit"))
                    print(f"\nSTOPPED by the money limit at {x['id']}: {account.stopped}. This question is not counted. Send this output: you decide how it goes on.")
                    break
                lost = broken(calls, row, book["tries"][x["id"]])
                if lost:
                    book["breaks"].append(dict(id=x["id"], when=time.strftime("%Y-%m-%d %H:%M"), reason="cut off from OpenAI", number=book["tries"][x["id"]], errors=[c.get("error_type") for c in calls if c.get("status") == "failed"], answer=row["answer"], verdict=row["verdict"]))
                if lost == "again":
                    turns.pop(x["id"], None)
                    print(f"\nOpenAI could not be reached at {x['id']} (try {book['tries'][x['id']]} of {TRIES}). Check the internet and the credit, then run the same command again. It asks this question again.")
                    break
                if lost == "error":
                    row = dict(nothing(x, f"cut off from OpenAI {TRIES} times"), usd=row["usd"], seconds=row["seconds"], calls=row["calls"])
            asked, lines = questions[int(x["id"][1:]) - 1], [c["claim"] for c in row["claims"]]
            row["elsewhere"], row["look"], row["group"] = elsewhere(asked), list(G.first_look(asked, lines, row["message"], row["outcome"])) if row["verdict"] != "ERROR" else ["NOT_RIGHT", ["technical error"]], asked["group"]
            row["verdict"] = "ERROR" if row["verdict"] == "ERROR" else ""      # the verdict of the older examiner is not used
            row["figure"] = bool(x["facts"])
            row["found"] = any(e["page"] in x["pages"].get(e["document"], ()) for e in row["retrieved"]) if row["searches"] and x["pages"] else None
            if x["id"] in parents and x["id"] in turns:
                book["turns"][x["id"]] = turns[x["id"]]
            book["questions"].append(row)
            done.add(x["id"])
            keep(out, book)                          # after every single question
            print(f"  {x['id']} finished, {len(done)} of 70. ${account.spent():.3f}", flush=True)      # no verdict here: nobody shall be tempted to stop
            if account.stopped:
                print(f"\nSTOPPED by the money limit after {x['id']}: {account.stopped}. Send this output: you decide how it goes on.")
                break
        if len(done) == 70:
            book["finished"], book["answers"] = time.strftime("%Y-%m-%d %H:%M"), digest(book["questions"])      # the seal of the answers
    finally:
        keep(out, book)
        stop(app["connection"], app["server"], app["thread"])
    if book.get("finished"):
        print("\nAll 70 questions are finished. Now: final_test.py judge, then final_test.py sheet. There is no score before every answer has been read.")
        return None
    print(f"NOT FINISHED: {70 - len(done)} questions are left. No score is shown before all 70 are done.")


class quiet:
    """measure() prints verdicts. They stay hidden until the end."""

    def __enter__(self):
        self.old, sys.stdout = sys.stdout, open(os.devnull, "w", encoding="utf-8")

    def __exit__(self, *_):
        sys.stdout.close()
        sys.stdout = self.old


# ------------------------------------------------------------------ the result

def percent(part, whole):
    if not whole:
        return "-"
    low, high = metrics.wilson(part, whole)
    return f"{part} of {whole} ({part / whole:.0%}, range {low:.0%} to {high:.0%})"


VERDICTS = ("RIGHT", "PART", "SILENT", "WRONG", "ERROR")


def words_of(row):
    return bool(row["answered"] and row["claims"]) and row["verdict"] != "ERROR"


def gave(row):
    """Did the question get an answer? A message without checked sentences is one only if the reading found that it says something about the matter."""
    return words_of(row) or row["verdict"] == "WRONG" or row["group"] != "not_there" and row["verdict"] in ("RIGHT", "PART")


def bad_mark(m, x):
    """What is wrong with a verdict of the reader or the owner? "" = complete, and verdict and points fit together."""
    n = len(x.get("points") or [])
    if not isinstance(m, dict) or m.get("verdict") not in VERDICTS:
        return f"needs a verdict: {', '.join(VERDICTS)}"
    if not str(m.get("reason") or "").strip():
        return "needs a reason"
    points = m.get("points", [])
    if not isinstance(points, list) or len(points) != n or any(type(p) is not bool for p in points):
        return f"needs true or false for each of the {n} points"
    if m["verdict"] == "RIGHT" and not all(points):
        return "RIGHT needs all points"
    if m["verdict"] in ("SILENT", "ERROR") and any(points):
        return f"{m['verdict']} cannot have a point"
    if m["verdict"] == "PART" and n and not x.get("facts") and (all(points) or not any(points)):
        return "PART needs some of the points, not all and not none"
    return ""


def settle(rows, questions, marks, decisions):
    """The final verdict of each response. -> (rows with their verdict, what is still missing, cases where reader and code disagree)
    All of them are read, also messages and errors. The reader's verdict and points count. Where the code disagrees, the owner's verdict and points count."""
    out, missing, disputes, key = [], [], [], {x["id"]: x for x in questions}
    for name, some in (("final_marks.json", marks), ("final_decisions.json", decisions)):
        missing += [f"{i}: is in {name}, but there is no such question" for i in some if i not in key]
    for r in rows:
        x, m, d, code = key[r["id"]], marks.get(r["id"]), decisions.get(r["id"]), "ERROR" if r["verdict"] == "ERROR" else r["look"][0]
        wrong = "not read yet" if m is None else bad_mark(m, x)
        if wrong:
            missing.append(f"{r['id']}: {wrong}")
            continue
        last, says = m, m["verdict"]
        if code == "ERROR" and says != "ERROR" or code != "ERROR" and (says == "ERROR" or code != "UNSURE" and (code == "RIGHT") != (says == "RIGHT")):
            disputes.append(dict(id=r["id"], code=code, code_says=r["look"][1], reader=says, reader_says=m["reason"], reader_points=m.get("points", []), **{f"owner{k}": (d or {}).get(v) for k, v in (("", "verdict"), ("_says", "reason"), ("_points", "points"))} if isinstance(d, dict) or d is None else {}))
            wrong = f"code says {code}, the reader says {says}. The owner decides" if d is None else bad_mark(d, x)
            if wrong:
                missing.append(f"{r['id']}: " + (wrong if d is None else f"the owner's decision {wrong}" if wrong.startswith("needs") else f"the owner's decision does not fit together: {wrong}"))
                continue
            last = d
        elif d is not None:
            missing.append(f"{r['id']}: has a decision of the owner, but reader and code do not disagree here. Take it out, or correct the mark")
            continue
        out.append(dict(r, verdict=last["verdict"], points=list(last.get("points", []))))
    return out, missing, disputes


def result(rows, account=None, judged=None):
    """All numbers of the test from the settled answers. The denominator of the main score is 70 and nothing else."""
    if len(rows) != 70 or len({r["id"] for r in rows}) != 70 or any(r["verdict"] not in VERDICTS for r in rows):
        raise ValueError("The score is only made from all 70 questions, each with its verdict")
    count = lambda some, *v: sum(r["verdict"] in v for r in some)
    has, none = [r for r in rows if r["group"] != "not_there"], [r for r in rows if r["group"] == "not_there"]
    answered, figures = [r for r in rows if gave(r)], [r for r in rows if r["figure"]]
    told, lists, times = [r for r in figures if gave(r)], [r for r in rows if r["group"] == "long_list"], sorted(r["seconds"] for r in rows)
    split = lambda some: dict(questions=len(some), right=count(some, "RIGHT"), partly=count(some, "PART"), silent=count(some, "SILENT"), wrong=count(some, "WRONG"), error=count(some, "ERROR"))
    paged, searched = [r for r in rows if r["page_right"] is not None], [r for r in rows if r["found"] is not None]
    out = dict(score=dict(right=count(rows, "RIGHT"), of=70), all=split(rows), groups={g: split([r for r in rows if r["group"] == g]) for g in GROUPS},
               answered=dict(right=count(answered, "RIGHT"), of=len(answered)),
               figures=dict(questions=len(figures), right=count(told, "RIGHT"), partly=count(told, "PART"), wrong=count(told, "WRONG", "SILENT"), no_answer=len(figures) - len(told)),      # silent with words = figures of something else
               refusals=dict(right=count(none, "RIGHT"), of=len(none), refused_although_it_is_there=sum(not gave(r) for r in has)),
               proof_in_open_pdf=split([r for r in has if not r["elsewhere"]]), proof_in_other_pdf=split([r for r in has if r["elsewhere"]]),
               lists=dict(points_found=sum(sum(r["points"]) for r in lists), points=sum(len(r["points"]) for r in lists), complete=sum(bool(r["points"]) and all(r["points"]) for r in lists), of=len(lists)),
               search=dict(right_page_found=sum(r["found"] for r in searched), of=len(searched)),
               right_page_cited=dict(yes=sum(r["page_right"] for r in paged), of=len(paged)), seconds=dict(p50=times[34], p95=times[66]))
    if account:
        out["dollars"] = {k: round(v, 4) for k, v in account["paid"].items()} | dict(all=round(sum(account["paid"].values()), 4), limit=account["limit"] + sum(m["dollars"] for m in account.get("more", [])))
    if judged:
        mine, bad = [r for r in judged["rows"] if not r["planted"]], [r for r in judged["rows"] if r["planted"]]
        out["faithfulness"] = dict(proven=sum(r["verdict"] == "proven" for r in mine), of=len(mine), no_verdict=sum(x["sentences"] for x in judged["no_verdict"] if not x["planted"]), planted_caught=sum(r["verdict"] != "proven" for r in bad), planted=len(bad))
    return out


def finished():
    """The finished run. It must belong to the frozen version, and neither questions nor answers may have changed since."""
    lock, path = unchanged(), RESULTS / "final_run.json"
    book = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if book and book.get("lock") != lock:
        raise SystemExit("This run was made with another frozen version than final_lock.json. Nothing was done.")
    if not book.get("finished"):
        raise SystemExit(f"NOT FINISHED: {len(book.get('questions', []))} of 70 questions. No score is shown before all 70 are done.")
    same = lambda some: [(x["id"], x["group"], x["open"], x["question"]) for x in some]
    if same(book["questions"]) != same(load("final_questions.json")) or book.get("answers") != digest(book["questions"]):
        raise SystemExit("The saved answers are not the ones of the finished run. Nothing was done.")
    return book


def sheet():
    """For the reader: question, key, response and cited pages of all 70. Nothing of what the code thinks, and nothing about how the app works."""
    book, key = finished(), {x["id"]: x for x in load("final_questions.json")}
    out = ["# The 70 responses to read", "", "All 70 need a mark, also refusals, questions back and errors. Compare each one with the key and with the PDF. Read it as an investor would. Then write final_marks.json:", "", "```json",
           '{"F001": {"verdict": "RIGHT", "reason": "short", "points": []}}', "```", "",
           "- RIGHT: everything that was asked is there and true. PART: something is right, something needed is missing. WRONG: a statement that matters is false, also next to a right one. SILENT: no answer, a question back, or it speaks about something else. ERROR: it only says that something went wrong on the technical side.",
           "- A right number under a wrong name, period, unit, basis or direction is WRONG. Two different values for the same thing are WRONG, unless the answer explains why both exist.",
           "- not_there: RIGHT only if it says that the PDFs do not have it, and claims nothing that they do not say. A question back, or a message about something else, is SILENT.",
           "- points: true or false for each point of the key, in its order. RIGHT needs all of them. SILENT and ERROR have none. PART has some, not all, unless the key also has facts.", ""]
    for r in book["questions"]:
        x = key[r["id"]]
        out += [f"## {r['id']} ({NAMES[x['group']]})", "", f"**Question:** {x['question']}", "", "**Key:** " + ("the PDFs do not have it. " + x["why"] if x["group"] == "not_there" else json.dumps(dict(facts=x.get("facts") or [], points=[p["text"] for p in x.get("points") or []]), ensure_ascii=False)), "",
                "**Proof:** " + ("; ".join(f"{p['document']} p. {p['page']}: {p['words']}" for p in x.get("proof") or []) or "none"), "", "**Answer:**", "", *([f"- {c['claim']}" for c in r["claims"]] if words_of(r) else ["> " + line for line in (r["answer"] or r["message"] or "(the app said nothing)").split("\n")]), "",
                *([f"The app adds: {r['answer'][r['answer'].index('Not found:'):]}", ""] if words_of(r) and "Not found:" in r["answer"] else []), *([f"Notes of the app: {'; '.join(r['notes'])}", ""] if r["notes"] else []), "**It cites:** " + ("; ".join(f"{d} p. {n}" for d, n in r["cited"]) or "nothing"), ""]
    path = RESULTS / "final_sheet.md"
    path.write_text("\n".join(out), encoding="utf-8")
    print(f"70 responses to read: {path}")


def report():
    book, questions = finished(), load("final_questions.json")
    marks, decisions = (json.loads((HERE / n).read_text(encoding="utf-8")) if (HERE / n).is_file() else {} for n in ("final_marks.json", "final_decisions.json"))
    rows, missing, disputes = settle(book["questions"], questions, marks, decisions)
    if missing:
        print(f"NO SCORE YET. {len(missing)} things are open:\n  " + "\n  ".join(missing))
        return None
    extra = [json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None for p in (RESULTS / "final_account.json", RESULTS / "final_judge.json")]
    x = result(rows, *extra)
    f, r, l = x["figures"], x["refusals"], x["lists"]
    print(f"\n{'=' * 22} THE FINAL TEST\n\nRIGHT: {percent(x['score']['right'], 70)}\nRight out of the questions that got an answer: {percent(x['answered']['right'], x['answered']['of'])}\n")
    print(f"{'':28}" + "".join(f"{h:>11}" for h in ("questions", "right", "partly", "silent", "wrong", "error")))
    for name, s in [*((NAMES[g], s) for g, s in x["groups"].items()), ("ALL", x["all"]), ("Proof in the open PDF", x["proof_in_open_pdf"]), ("Proof in another PDF", x["proof_in_other_pdf"])]:
        print(f"{name:28}" + "".join(f"{v:11}" for v in s.values()))
    print(f"\nFigures:       {f['questions']} questions. Right {f['right']}, partly {f['partly']}, wrong {f['wrong']}, no answer {f['no_answer']}")
    print(f"Refusals:      {r['right']} of {r['of']} right. No answer although the PDFs have it: {r['refused_although_it_is_there']}")
    print(f"Long lists:    {l['points_found']} of {l['points']} points found, {l['complete']} of {l['of']} complete")
    print(f"Search:        a page of the proof was found in {percent(x['search']['right_page_found'], x['search']['of'])} questions that used the search")
    print(f"Citations:     a right page in {percent(x['right_page_cited']['yes'], x['right_page_cited']['of'])}")
    if "faithfulness" in x:
        j = x["faithfulness"]
        print(f"Faithfulness:  {percent(j['proven'], j['of'])} sentences proven, says an AI judge. It caught {j['planted_caught']} of {j['planted']} planted mistakes. No verdict: {j['no_verdict']}")
    print(f"Time:          p50 {x['seconds']['p50']:.0f} s, p95 {x['seconds']['p95']:.0f} s\nMoney:         " + ", ".join(f"{k} ${v:.3f}" for k, v in x.get("dollars", {}).items()))
    print(f"Reading:       all {len(rows)} responses read. Reader and code disagreed {len(disputes)} times, the owner decided" + "".join(f"\n  {d['id']}: code {d['code']}, reader {d['reader']}, owner {d['owner']}: {d['owner_says']}" for d in disputes))
    print(f"Breaks:        {len(book['breaks'])}" + "".join(f"\n  {b['id']}: {b['reason']}, {b['when']}" for b in book["breaks"]))
    print(f"PDFs that could not be uploaded: {', '.join(book['not_uploaded']) or 'none'}. Not summarised: {', '.join(book['not_summarised'] or []) or 'none'}")
    print("Not measured:  the app's own recognition of company, kind and period of a new PDF. They were given with the upload.")
    keep(HERE / "final_result.json", dict(x, finished=book["finished"], lock=book["lock"], breaks=[dict(id=b["id"], reason=b["reason"], when=b["when"]) for b in book["breaks"]], not_uploaded=list(book["not_uploaded"]), not_summarised=book["not_summarised"], disputes=disputes,
                                          not_measured="Company, kind and period of each PDF were given with the upload", verdicts={r["id"]: r["verdict"] for r in rows}))
    print("\nEvery answer that is not right:")
    for row in rows:
        if row["verdict"] != "RIGHT":
            print(f"\n{row['id']} {row['verdict']}: {row['question']}\n    " + (row["answer"][:500] or row["message"][:300] or "(empty)").replace("\n", "\n    ") + (f"\n    [{marks[row['id']]['reason']}]" if row["id"] in marks else ""))
    return x


def more(dollars, ask=input):
    """More money, only by the owner. Neither the questions nor the app change."""
    path = RESULTS / "final_account.json"
    if not path.is_file() or not re.fullmatch(r"\d(?:\.\d\d?)?", dollars) or not 0 < float(dollars) <= 3:
        raise SystemExit("Give an amount from 0.01 to 3.00, after the test has begun. Nothing was changed.")
    book = json.loads(path.read_text(encoding="utf-8"))
    if ask(f"Approved so far ${book['limit'] + sum(m['dollars'] for m in book.get('more', [])):.2f}. ${float(dollars):.2f} more? Type yes: ").strip().lower() == "yes":
        book.setdefault("more", []).append(dict(dollars=float(dollars), when=time.strftime("%Y-%m-%d %H:%M")))
        keep(path, book)
        print("Written down. Run the test again.")


def judge(client=None, ask=input):
    import judge as J
    finished()
    documents = use_final(load("final_documents.json"))
    from start.backend import paying_client
    J.DOCUMENTS = {n: dict(d, period_end=d["period_end"] or None) for n, d in documents.items()}
    J.MOST = LIMIT
    account = Account(client or paying_client(ROOT), RESULTS / "final_account.json")
    account.phase, had = "judge", J.RESULTS
    J.RESULTS = RESULTS
    try:
        mine = J.answers("final_run.json")
        bad = J.planted(mine)
        print(f"{sum(len(x['sentences']) for x in mine)} sentences from {len(mine)} answers, and {len(bad)} answers with one planted mistake. ${account.left():.3f} is left.")
        if ask("Type yes: ").strip().lower() != "yes":
            return None
        verdicts, _ = J.judge(mine + bad, account)
    finally:
        J.RESULTS = had
    rows = [dict(id=x["id"], text=s["text"], verdict=v["verdict"], problem=v.get("problem") or "", planted=x.get("how") if x.get("planted") == n else None)
            for x, some in zip(mine + bad, verdicts) if some for n, (s, v) in enumerate(zip(x["sentences"], some)) if "planted" not in x or x["planted"] == n]
    keep(RESULTS / "final_judge.json", dict(rows=rows, no_verdict=[dict(id=x["id"], sentences=1 if "planted" in x else len(x["sentences"]), planted="planted" in x) for x, some in zip(mine + bad, verdicts) if not some]))
    if account.stopped:
        print(f"The money limit was reached: {account.stopped}. Sentences without a verdict are shown.")
    print(f"Saved. Spent ${account.spent():.3f}. The result comes with the report, when every answer has been read.")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    if sys.argv[1:2] == ["more"] and len(sys.argv) == 3:
        return more(sys.argv[2])
    what = dict(check=check, freeze=freeze, run=run, judge=judge, sheet=sheet, report=report).get(" ".join(sys.argv[1:]))
    if not what:
        raise SystemExit(__doc__)
    what()


if __name__ == "__main__":
    main()
