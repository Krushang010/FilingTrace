"""Qdrant against NumPy: the same 82 questions, the same vectors, the same words, the same joining. Only the order by meaning comes from another place.

    python evaluation/qdrant_test.py

In:  search_questions.json, and the PDFs and saved embeddings of the evaluation chats. Your own chats are never opened
Out: a table on the screen, and evaluation/results/qdrant_<date>.json. No answer is written. Only texts without a saved embedding cost something:
     they are counted before the first call, and no call is made that could pass LIMIT

PASSED needs all of this: the 82 known questions, NumPy as good as in the saved run of 28 December, Qdrant not below it, and the same pieces for the agent.
If the agent would read other pieces in even one question, the end is REVIEW NEEDED, also when the reason is only a tie.
"""
import json
import pickle
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "Application"), str(HERE)]

import numpy as np

import metrics
from search_test import right_pieces

SAME = 1e-6                                          # two scores that are nearer than this are a tie: float32 holds about 7 digits
MEASURES = (("Recall@5", 5, "recall"), ("Recall@10", 10, "recall"), ("Precision@5", 5, "precision"), ("MRR@10", 10, "mrr"), ("nDCG@10", 10, "ndcg"))
LIMIT = .01                                          # dollars, approved by the owner on 31 December 2026
PRICE = .02 / 1e6                                    # dollars for one token of text-embedding-3-small
EXPECTED = [f"S{n:03}" for n in range(1, 83)]
BASELINE = {"Recall@5": .80488, "Recall@10": .87805, "Precision@5": .20488, "MRR@10": .59529, "nDCG@10": .64463}      # NumPy + BM25 + RRF, search_20261228_1742.json
TRIES = ["revenue growth", "outlook for the next year", "revenue growth and the outlook for the next year"]
problems, reviews = [], []


def check(name, good, more=""):
    print(("  ok      " if good else "  FAILED  ") + name + (f"  ({more})" if more != "" else ""))
    if not good:
        problems.append(name)


class OverLimit(RuntimeError):
    pass


class Purse:
    """The OpenAI client for this test: embeddings only, and never a request that could pass the limit. A text has at most as many tokens as bytes, so the
    highest price is known before the call. After it, the real price counts."""

    def __init__(self, client, limit=LIMIT):
        self.limit, self.spent, self.calls = limit, 0.0, 0
        self.responses = SimpleNamespace(create=self.no_answers)
        self.embeddings = SimpleNamespace(create=lambda **kw: self.pay(client, kw))

    @staticmethod
    def no_answers(**kw):
        raise OverLimit("This test writes no answers, so it may not call the answer model")

    def pay(self, client, kw):
        most = highest(kw["input"])
        if self.spent + most > self.limit:
            raise OverLimit(f"This request could cost up to ${most:.4f}, and ${self.limit - self.spent:.4f} of ${self.limit:.2f} is left. It was not sent")
        self.calls, self.spent = self.calls + 1, self.spent + most      # a request that breaks may still be billed, so it counts in full
        r = client.embeddings.create(**kw)
        used = getattr(getattr(r, "usage", None), "total_tokens", None)
        if used is not None:
            self.spent += used * PRICE - most
        return r


def highest(texts):
    return sum(len(t.encode("utf-8")) for t in ([texts] if isinstance(texts, str) else texts)) * PRICE


def preflight(missing, limit=LIMIT):
    """missing: the texts without a saved embedding. -> (may it start?, what to say)"""
    most = highest(missing)
    said = f"Texts without a saved embedding: {len(missing)}. Highest possible price: ${most:.4f}, likely about ${most / 4:.4f}. Approved: ${limit:.2f}."
    return most <= limit, said if most <= limit else said + " That could pass the limit, so nothing was sent."


class Book:
    """One PDF, once with each engine."""

    def __init__(self, research, chat, package):
        from research import research_graph as rg, vector_search as vs
        from research.research_answers import Desk, shelf
        snapshot = research.evidence.load(chat, package)
        make = lambda: next(s for s in shelf(research, chat, snapshot["document"]["company"], package, snapshot) if s.package == package)
        self.vs, self.topic, self.chat, self.package = vs, rg.topic, chat, package
        self.desk, self.qdrant, self.numpy = Desk(research, chat), make(), make()
        self.pieces = self.qdrant.pieces

    def missing(self, texts):
        """Which of these have no saved embedding. Free."""
        return [t for t in dict.fromkeys(texts) if self.desk.cached.cache.get(t) is None]

    def start(self):
        self.vectors = np.asarray(self.desk.embed([p["text"] for p in self.pieces], "session_document_retrieval"))
        self.open()

    def open(self):
        self.vs.ENGINE = "qdrant"
        start = time.perf_counter()
        self.qdrant.service = self.qdrant.open_search(self.desk)
        self.opened = time.perf_counter() - start
        self.vs.ENGINE = "numpy"
        self.numpy.service = self.numpy.open_search(self.desk)
        self.vs.ENGINE = "qdrant"


def phrases_of(question):
    """The search phrases, as the app makes them."""
    from research.planner import THIS_ONE, engine, filing_words, per_call_question
    first = " ".join(engine.tidy(THIS_ONE.sub(" ", per_call_question(question)[1].replace("in this call", " "))).split()) or question
    return [first, *filing_words(question)]


def difference(book, vector, a, b):
    """Why two orders by meaning differ: the biggest gap between the scores of pieces that changed places. A gap of zero is a tie."""
    score = book.vectors @ vector
    gap = max((abs(float(score[x] - score[y])) for x, y in zip(a, b) if x != y), default=0.0)
    return dict(gap=gap, tie=gap <= SAME, same_text=all(book.pieces[x]["text"] == book.pieces[y]["text"] for x, y in zip(a, b) if x != y), places=[n + 1 for n, (x, y) in enumerate(zip(a, b)) if x != y])


def compare(questions, books):
    rows = []
    for name, b in books.items():                    # all phrases of a PDF at once: one small call instead of many, or none if they are saved
        b.desk.embed(list(dict.fromkeys(p for x in questions if x["document"] == name for p in phrases_of(x["question"]))) + TRIES, "retrieval")
    for n, x in enumerate(questions):
        book, needs = books[x["document"]], None
        needs, phrases = right_pieces(book.qdrant, x["needs"]), phrases_of(x["question"])
        words = book.topic(" ".join([x["question"], *phrases[1:]]))
        asked = [v / np.linalg.norm(v) for v in np.asarray(book.desk.embed(phrases, "retrieval"), dtype="float32")]
        row, every = dict(id=x["id"], document=x["document"], pieces=len(book.pieces), right=[sorted(s) for s in needs], phrases=len(phrases)), np.arange(len(book.pieces))
        for name in ("qdrant", "numpy") if n % 2 else ("numpy", "qdrant"):      # taking turns, so that no engine always finds a warm computer
            source, start = getattr(book, name), time.perf_counter()
            order = source.rank(book.desk, phrases)
            row[name] = dict(ms=(time.perf_counter() - start) * 1000, order=[int(i) for i in order], read=[int(i) for i in source.pick(order, words, 10, x["question"])],
                             scores={k: metrics.search_scores(order, needs, k) for k in (5, 10)})
        start = time.perf_counter()
        meaning = [book.qdrant.index.nearest(v, every) for v in asked]
        row["qdrant"]["meaning_ms"], start = (time.perf_counter() - start) * 1000 / len(asked), time.perf_counter()
        exact = [[int(i) for i in np.argsort(-(book.vectors @ v))[:20]] for v in asked]      # exactly as RetrievalService does it
        row["numpy"]["meaning_ms"] = (time.perf_counter() - start) * 1000 / len(asked)
        row["meaning_same"] = meaning == exact
        row["differences"] = [difference(book, v, a, b) for v, a, b in zip(asked, meaning, exact) if a != b]
        if row["qdrant"]["order"] != row["numpy"]["order"]:      # is the order by meaning the only cause? Give the Qdrant side the order of NumPy: then all must be equal
            line, index = iter(exact), book.qdrant.index
            index.nearest = lambda *a: next(line)
            row["cause_proven"] = [int(i) for i in book.qdrant.rank(book.desk, phrases)] == row["numpy"]["order"]
            del index.nearest
        row["same_order"], row["same_read"] = row["qdrant"]["order"] == row["numpy"]["order"], row["qdrant"]["read"] == row["numpy"]["read"]
        rows.append(row)
    return rows


def shown(name, value):
    return f"{value:.1%}" if name[0] in "RP" else f"{value:.3f}"


def scores_of(rows):
    return {name: {m: metrics.average([r[name]["scores"][k] for r in rows])[key] for m, k, key in MEASURES} for name in ("numpy", "qdrant")}


def judge(rows):
    """The rules of acceptance, apart from the app, so that they can be tested. -> (checks: name, good, more), (questions to look at)"""
    ids, checks = [r["id"] for r in rows], []
    checks.append(("All 82 known questions, each once", sorted(ids) == EXPECTED, len(ids)))
    if not rows:
        return checks, []
    out, near = scores_of(rows), lambda m, x: float(f"{x * 100:.1f}") if m[0] in "RP" else float(f"{x:.3f}")
    for m in BASELINE:
        checks.append((f"NumPy {m} is as on 28 December", near(m, out["numpy"][m]) == near(m, BASELINE[m]), f"{shown(m, out['numpy'][m])}, then {shown(m, BASELINE[m])}"))
    for m in BASELINE:
        checks.append((f"Qdrant {m} is not below 28 December and not below NumPy", near(m, out["qdrant"][m]) >= near(m, BASELINE[m]) and out["qdrant"][m] >= out["numpy"][m] - 1e-9, shown(m, out["qdrant"][m])))
    checks.append(("Every order by meaning is the same, or differs only in ties", all(r["meaning_same"] or r["differences"] and all(d["tie"] for d in r["differences"]) for r in rows), f"{sum(r['meaning_same'] for r in rows)} of {len(rows)} exactly the same"))
    checks.append(("Where the joined order differs, a tie is proven to be the cause", all(r["same_order"] or r["cause_proven"] and not r["meaning_same"] for r in rows), f"{sum(r['same_order'] for r in rows)} of {len(rows)} exactly the same"))
    return checks, [r for r in rows if not r["same_read"]]


def table(rows, books):
    print(f"\n1. SEARCH QUALITY, {len(rows)} questions, {len({r['document'] for r in rows})} PDFs\n")
    print(f"{'':24}" + "".join(f"{m:>13}" for m in BASELINE))
    out = scores_of(rows)
    for label, x in (("28 December, saved", BASELINE), ("NumPy + BM25 + RRF", out["numpy"]), ("Qdrant + BM25 + RRF", out["qdrant"])):
        print(f"{label:24}" + "".join(f"{shown(m, x[m]):>13}" for m in BASELINE))
    for r in rows:
        if not (r["meaning_same"] and r["same_order"] and r["same_read"]):
            print(f"  {r['id']} {r['document']}: by meaning {'same' if r['meaning_same'] else 'different'}, joined {'same' if r['same_order'] else 'different'}, pieces the agent reads {'same' if r['same_read'] else 'DIFFERENT'}. "
                  + "; ".join(f"places {d['places']}: " + ("a tie" + (", the PDF prints the same text twice" if d["same_text"] else "") if d["tie"] else f"NOT a tie, scores {d['gap']:.2g} apart") for d in r["differences"]))
    print()
    checks, look = judge(rows)
    for name, good, more in checks:
        check(name, good, more)
    print(f"  {'ok     ' if not look else 'REVIEW '} The agent reads the same pieces  ({len(rows) - len(look)} of {len(rows)})")
    for r in look:                                   # a person decides, not this test: here is what changed
        page = lambda some: ", ".join(f"piece {i} (p. {books[r['document']].pieces[i]['metadata'].get('page')}{', holds the answer' if any(i in n for n in r['right']) else ''})" for i in some) or "none"
        old, new = r["numpy"]["read"], r["qdrant"]["read"]
        print(f"            {r['id']}: only with NumPy: {page([i for i in old if i not in new])}. Only with Qdrant: {page([i for i in new if i not in old])}." + (" The same pieces in another order." if sorted(old) == sorted(new) else ""))
        reviews.append(r["id"])
    return out


def before(rows):
    """The saved run of 28 December, if it is here: did anything else in the search change since?"""
    old = sorted((HERE / "results").glob("search_*.json"))
    if old:
        top = {q["id"]: q["top"]["both"] for q in json.loads(old[-1].read_text(encoding="utf-8"))["questions"]}
        same = sum(top.get(r["id"]) == r["qdrant"]["order"][:10] for r in rows)
        print(f"  note    Against the saved run {old[-1].stem}: the first 10 are the same for {same} of {len(rows)} questions")


def speed_and_memory(rows, books):
    print("\n2. TIME AND MEMORY\n")
    middle = lambda name, key: statistics.median(r[name][key] for r in rows)
    slow = lambda name, key: sorted(r[name][key] for r in rows)[int(len(rows) * .95)]
    out = {}
    for key, label in (("meaning_ms", "Order by meaning, one phrase"), ("ms", "Whole search of a question")):
        out[key] = {n: dict(middle=middle(n, key), p95=slow(n, key)) for n in ("numpy", "qdrant")}
        print(f"  {label:32} NumPy {middle('numpy', key):7.2f} ms (95%: {slow('numpy', key):.2f})   Qdrant {middle('qdrant', key):7.2f} ms (95%: {slow('qdrant', key):.2f})")
    big = max(books.values(), key=lambda b: len(b.pieces))
    out["opening"] = {name: round(b.opened, 3) for name, b in books.items()}
    print(f"  Opening Qdrant for a PDF, once per question: {min(out['opening'].values()):.2f} to {max(out['opening'].values()):.2f} s")
    big.qdrant.close()
    big.numpy.service = None
    for name in ("numpy", "qdrant"):
        big.vs.ENGINE, source = name, getattr(big, name)
        tracemalloc.start()
        source.service = source.open_search(big.desk)
        out["memory_mb_" + name] = tracemalloc.get_traced_memory()[0] / 1e6
        tracemalloc.stop()
    big.vs.ENGINE = "qdrant"
    print(f"  Memory for the longest PDF ({len(big.pieces)} pieces), words and vectors: NumPy {out['memory_mb_numpy']:.0f} MB, Qdrant {out['memory_mb_qdrant']:.0f} MB")
    return out


def proof(rows, books):
    print("\n3. IS IT REALLY QDRANT?\n")
    check("The search object holds no vectors, so NumPy cannot answer", all(b.qdrant.service._vectors is None for b in books.values()))
    book = min(books.values(), key=lambda b: len(b.pieces))
    client = book.qdrant.index.store.client
    asked, real, phrases = [], client.query_points, TRIES[:2]
    normal = book.qdrant.rank(book.desk, phrases)

    def seen(*a, **k):
        asked.append(k.get("limit"))
        return real(*a, **k)
    client.query_points = seen
    book.qdrant.rank(book.desk, phrases)
    check("Each search phrase is one query to Qdrant", len(asked) == len(phrases), f"{len(asked)} queries for {len(phrases)} phrases")

    def turned(*a, **k):                             # Qdrant is made to lie: its best and its worst pieces change places
        r = real(*a, **{**k, "limit": len(book.pieces)})
        points = sorted(r.points, key=lambda h: h.score)[:k["limit"]]
        for n, h in enumerate(points):
            h.score = 1 - n / 100
        r.points = points
        return r
    client.query_points = turned
    check("If Qdrant gives a wrong order, the result of the app changes", book.qdrant.rank(book.desk, phrases) != normal)
    client.query_points = real
    check("With the right order it is as before", book.qdrant.rank(book.desk, phrases) == normal)
    check("Every point belongs to its own PDF, and none is missing", all(b.qdrant.index.store.count() == len(b.pieces) and {p["package_sha256"] for p in b.qdrant.index.stored().values()} == {b.package} for b in books.values()))
    places = {str(b.qdrant.index.store.path) for b in books.values()}
    from app.backend import session_directory
    check("Every PDF has its own index, in the folder of its own chat", len(places) == len(books) and all(session_directory(b.desk.root, b.chat) in b.qdrant.index.store.path.parents for b in books.values()), f"{len(books)} PDFs in {len({b.chat for b in books.values()})} chats")


def restart(books, gate):
    print("\n4. RESTART, DELETE, ISOLATION\n")
    cases, question = [], TRIES[2]
    for b in books.values():
        v = np.asarray(b.desk.embed([question], "retrieval")[0], dtype="float32")
        v = v / np.linalg.norm(v)
        cases.append(dict(root=str(b.desk.root), chat=b.chat, package=b.package, configuration=b.desk.cached.cache.configuration(), pieces=b.pieces, vector=v, order=b.qdrant.index.nearest(v, np.arange(len(b.pieces)))))
        b.qdrant.close()
    with tempfile.TemporaryDirectory() as folder:    # another Python, started new: it has only the folders on the disk, and no embeddings
        file = Path(folder) / "cases.pickle"
        file.write_bytes(pickle.dumps(cases))
        done = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--restart", str(file)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    check("After a restart: the same results from the disk, nothing embedded again", done.returncode == 0 and "SAME" in done.stdout, done.stdout.strip()[-60:] or done.stderr.strip()[-200:])
    first = len(gate.attempts)
    for b in books.values():
        b.open()
    check("Opened again in the app: nothing added, nothing paid", all(b.qdrant.index.added == 0 for b in books.values()) and len(gate.attempts) == first)


def from_disk(file):
    from research import vector_search as vs

    def nothing(texts):
        raise RuntimeError("something had to be embedded again")
    for c in pickle.loads(Path(file).read_bytes()):
        index = vs.QdrantIndex(c["root"], c["chat"], c["package"], c["configuration"], c["pieces"], nothing)
        order = index.nearest(c["vector"], np.arange(len(c["pieces"])))
        index.close()
        if order != c["order"]:
            sys.exit("DIFFERENT")
    print("SAME")


def deleting(app, books):
    """A new chat with a copy of one index. Then the chat is deleted the way the screen does it."""
    from app.backend import session_directory
    b, web = min(books.values(), key=lambda x: len(x.pieces)), app["web"]
    chat, other = web.request("POST", "/sessions")["session_id"], b.qdrant.index.store.path
    index = b.vs.QdrantIndex(b.desk.root, chat, b.package, b.desk.cached.cache.configuration(), b.pieces, lambda texts: b.desk.embed(texts, "session_document_retrieval"))
    place = index.store.path
    check("The same PDF in another chat gets its own index", place != other and index.store.count() == len(b.pieces))
    index.close()
    web.request("DELETE", f"/research/chats/{chat}")
    check("Chat deleted: its vectors are gone from the disk", not place.exists() and not session_directory(b.desk.root, chat).exists())
    check("The other chats keep theirs", other.exists())


def main():
    if sys.argv[1:2] == ["--restart"]:
        return from_disk(sys.argv[2])
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    from setup_chats import ROOT, open_app
    from start.backend import paying_client
    from start.rehearsal import stop
    questions = json.loads((HERE / "search_questions.json").read_text(encoding="utf-8"))
    purse = Purse(paying_client(ROOT))
    app, books = open_app(sorted({x["document"] for x in questions}), purse), {}      # opening is free
    try:
        research = app["q"].research
        for x in questions:
            if x["document"] not in books:
                books[x["document"]] = Book(research, *app["where"][x["document"]])
        missing = [t for name, b in books.items() for t in b.missing([p["text"] for p in b.pieces] + [p for x in questions if x["document"] == name for p in phrases_of(x["question"])] + TRIES)]
        may, said = preflight(missing)
        print(f"{len(questions)} questions, Qdrant against NumPy.\n{said}")
        if not may:
            return print("\nSTOPPED before any call. Send this to Claude.")
        if missing and input("Type yes to start: ").strip().lower() != "yes":
            return
        app["connection"]["allow_calls"](30)
        for b in books.values():
            b.start()
        check("Qdrant could be opened for every PDF", all(b.qdrant.index is not None for b in books.values()), ", ".join(f"{n} {len(b.pieces)}" for n, b in books.items()))
        if problems:
            return print("\nSTOPPED. Send this to Claude.")
        rows = compare(questions, books)
        quality = table(rows, books)
        before(rows)
        cost = speed_and_memory(rows, books)
        proof(rows, books)
        restart(books, app["gate"])
        deleting(app, books)
        print(f"\nPaid: {purse.calls} embedding calls, ${purse.spent:.5f} of ${LIMIT:.2f}")
        verdict = "NOT PASSED" if problems else "REVIEW NEEDED" if reviews else "QDRANT PASSED"
        out = HERE / "results" / f"qdrant_{time.strftime('%Y%m%d_%H%M')}.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps(dict(when=time.strftime("%Y-%m-%d %H:%M"), verdict=verdict, calls=purse.calls, usd=purse.spent, problems=problems, reviews=reviews, quality=quality, cost=cost, questions=rows), ensure_ascii=False, indent=1, default=float), encoding="utf-8")
        print(f"Saved: {out}\n\n{verdict}." + (f" {len(problems)} checks failed. Send this to Claude." if problems else f" The agent would read other pieces in {len(reviews)} questions. Look at them before you accept." if reviews else ""))
    except OverLimit as error:
        print(f"\nSTOPPED by the money limit. {error}. Spent: ${purse.spent:.5f}. Send this to Claude.")
    finally:
        for b in books.values():
            b.qdrant.close()
        stop(app["connection"], app["server"], app["thread"])


if __name__ == "__main__":
    main()
