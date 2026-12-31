"""Free check of the rules around Qdrant. No model call, no PDF, no database needed.

    python evaluation/qdrant_rules_test.py

In:  nothing
Out: one line per rule, and "ALL GOOD" or what failed
"""
import copy
import sys
from pathlib import Path
from types import SimpleNamespace as NS

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "Application"), str(HERE)]

import numpy as np

import qdrant_test as q
from research.vector_search import HybridSearch, with_numpy

bad = []


def check(name, good):
    print(("ok      " if good else "FAILED  ") + name)
    if not good:
        bad.append(name)


# 1. When does the benchmark pass?
def rows(count=82, **scores):
    """Made-up results. Every question has the average of 28 December, unless another score is given for one engine."""
    base = dict(q.BASELINE)

    def one(name):
        x = {**base, **scores.get(name, {})}
        return dict(order=[1, 2, 3], read=[1, 2], scores={5: dict(recall=x["Recall@5"], precision=x["Precision@5"], mrr=0, ndcg=0), 10: dict(recall=x["Recall@10"], precision=0, mrr=x["MRR@10"], ndcg=x["nDCG@10"])})
    return [dict(id=f"S{n:03}", document="d", numpy=one("numpy"), qdrant=one("qdrant"), meaning_same=True, same_order=True, same_read=True, differences=[]) for n in range(1, count + 1)]


def failed(some):
    return [name for name, good, _ in q.judge(some)[0] if not good]


def changed(some, **facts):
    some = copy.deepcopy(some)
    some[40].update(facts)
    return some


zero, tie, gap = dict.fromkeys(q.BASELINE, 0.0), dict(tie=True, gap=0.0), dict(tie=False, gap=.01)
check("the scores of 28 December on both sides pass", not failed(rows()) and not q.judge(rows())[1])
check("0% on both sides fails", len(failed(rows(numpy=zero, qdrant=zero))) == 10)
check("both engines equally a little worse fails", failed(rows(numpy={"Recall@10": .87}, qdrant={"Recall@10": .87})) == ["NumPy Recall@10 is as on 28 December", "Qdrant Recall@10 is not below 28 December and not below NumPy"])
check("NumPy suddenly better than its baseline is noticed", failed(rows(numpy={"MRR@10": .7}, qdrant={"MRR@10": .7})) == ["NumPy MRR@10 is as on 28 December"])
for m in q.BASELINE:
    check(f"only Qdrant worse in {m} fails", failed(rows(qdrant={m: q.BASELINE[m] - .01})) == [f"Qdrant {m} is not below 28 December and not below NumPy"])
check("Qdrant better than NumPy is allowed", not failed(rows(qdrant={"Recall@10": .9})))
check("81 questions fail", failed(rows(81)) == ["All 82 known questions, each once"])
check("83 questions fail", failed(rows(83)) == ["All 82 known questions, each once"])
check("no question fails", failed([]) == ["All 82 known questions, each once"])
check("one question twice instead of another fails", "All 82 known questions, each once" in failed(rows(81) + rows(1)))
x = changed(rows(), meaning_same=False, same_order=False, cause_proven=True, differences=[tie])
check("a tie that changes only the order: passes, nothing to review", not failed(x) and not q.judge(x)[1])
x = changed(x, same_read=False)
check("a tie that gives the agent other pieces: never passes by itself, a person looks", not failed(x) and [r["id"] for r in q.judge(x)[1]] == ["S041"])
check("other pieces without any difference by meaning: also shown", [r["id"] for r in q.judge(changed(rows(), same_read=False))[1]] == ["S041"])
check("a difference that is not a tie fails", bool(failed(changed(rows(), meaning_same=False, same_order=False, cause_proven=True, differences=[gap]))))
check("a tie next to a real difference fails", bool(failed(changed(rows(), meaning_same=False, same_order=False, cause_proven=True, differences=[tie, gap]))))
check("a tie that is not proven to be the cause fails", bool(failed(changed(rows(), meaning_same=False, same_order=False, cause_proven=False, differences=[tie]))))
check("another joined order without a tie fails", bool(failed(changed(rows(), same_order=False, cause_proven=True))))

# 2. Money
sent = []


def client(tokens=100, broken=False):
    def create(**kw):
        sent.append(kw)
        if broken:
            raise ConnectionError("lost")
        return NS(data=[], usage=NS(total_tokens=tokens))
    return NS(embeddings=NS(create=create), responses=NS(create=create))


def refused(work):
    try:
        work()
    except q.OverLimit:
        return True
    return False


big, small = ["a" * 510_000], ["a" * 100_000]            # up to $0.0102 and $0.0020
check("a request that could pass 1 cent is not sent", refused(lambda: q.Purse(client()).embeddings.create(input=big)) and not sent)
check("the answer model is never called", refused(lambda: q.Purse(client()).responses.create(input="x")) and not sent)
p = q.Purse(client(tokens=25_000))
p.embeddings.create(input=small)
check("after a request the real price counts", p.calls == 1 and abs(p.spent - 25_000 * q.PRICE) < 1e-12)
p = q.Purse(client(tokens=100_000))
done = [refused(lambda: p.embeddings.create(input=small)) for _ in range(8)]
check("many small requests stop before 1 cent", done == [False] * 5 + [True] * 3 and p.spent <= q.LIMIT)
p = q.Purse(client(broken=True))
try:
    p.embeddings.create(input=small)
except ConnectionError:
    pass
check("a request that broke counts in full", abs(p.spent - q.highest(small)) < 1e-12)
check("signs of more than one byte are counted by bytes", q.highest("₹") == 3 * q.PRICE)
check("nothing missing: free, may start", q.preflight([]) == (True, "Texts without a saved embedding: 0. Highest possible price: $0.0000, likely about $0.0000. Approved: $0.01."))
check("too much missing: may not start, and it says so", q.preflight(big)[0] is False and "nothing was sent" in q.preflight(big)[1])

# 3. The rules of the older search are kept
pieces = [dict(chunk_id=f"c{n}", text=f"revenue of year {n} was {n} crore", metadata=dict(company="X", page=n + 1, pages=[n + 1], document_type="annual_report", source_sha256="s")) for n in range(4)]
vectors = np.eye(4, 8, dtype="float32")
index = NS(store=NS(dimensions=8), nearest=lambda v, allowed: [int(i) for i in allowed[np.argsort(-(vectors[allowed] @ v))]])
new, old = HybridSearch(pieces, index), with_numpy(pieces, lambda texts: vectors)
scope, v = dict(company="X", document_types=set(), accounting_basis=None, explicit_source=None), vectors[2]


def outcome(search, *a, **k):
    try:
        return [c["chunk_id"] for c in search.retrieve(*a, **k)]
    except Exception as error:
        return type(error).__name__, str(error)


wrong = v.copy()
wrong[0] = np.nan
for name, a, k in (("a normal search", ("revenue", v, scope), dict(k=3)), ("limit to page 2 and its source", ("revenue", v, {**scope, "allowed_pdf_pages": {2}, "source_sha256": "s"}), dict(k=3)),
                   ("limit to page 2 only", ("revenue", v, {**scope, "allowed_pdf_pages": {2}}), {}), ("limit to a source only", ("revenue", v, {**scope, "source_sha256": "s"}), {}), ("an empty page limit", ("revenue", v, {**scope, "allowed_pdf_pages": set()}), {}),
                   ("a vector of the wrong length", ("revenue", v[:5], scope), {}), ("a vector of the wrong type", ("revenue", v.astype("float64"), scope), {}), ("a vector with a hole", ("revenue", wrong, scope), {}),
                   ("k = 0", ("revenue", v, scope), dict(k=0)), ("k = True", ("revenue", v, scope), dict(k=True)), ("k = 2.0", ("revenue", v, scope), dict(k=2.0)), ("another company", ("revenue", v, {**scope, "company": "Y"}), {})):
    a, b = outcome(new, *a, **k), outcome(old, *a, **k)
    normal = name in ("a normal search", "another company")
    check(f"{name}: same as before ({'results' if normal else 'refused'})", a == b and isinstance(a, list) is normal)
only = {**scope, "allowed_pdf_pages": {2}, "source_sha256": "s"}
check("the exact-page search still gives only page 2", [c["metadata"]["page"] for c in new.select_exact_page(only)] == [2] and new.select_exact_page(only) == old.select_exact_page(only))
check("the state of the search can still be asked", new.diagnostics()["indexed_chunks"] == 4 and new.diagnostics()["embedding_shape"] == [4, 8])

print("\nALL GOOD" if not bad else f"\nFAILED: {len(bad)}")
sys.exit(bool(bad))
