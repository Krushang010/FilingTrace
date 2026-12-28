"""The scores of a search. Small, so that every number can be checked by hand.

In:  the order in which the search returned the pieces, and which pieces prove which needed fact
Out: recall, precision, hit, complete, MRR and nDCG at k
"""
import math
import random


def search_scores(ranked, needs, k):
    """ranked: piece numbers, best first. needs: one set of piece numbers for each fact that the answer needs; any piece of a set proves that fact."""
    top, right = ranked[:k], set().union(*needs)
    found = sum(bool(n & set(top)) for n in needs)
    first = next((i for i, p in enumerate(top, 1) if p in right), None)
    gain = sum(1 / math.log2(i + 1) for i, p in enumerate(top, 1) if p in right)
    best = sum(1 / math.log2(i + 1) for i in range(1, min(k, len(right)) + 1))
    return dict(recall=found / len(needs), hit=float(found > 0), complete=float(found == len(needs)), precision=sum(p in right for p in top) / k,
                mrr=1 / first if first else 0.0, ndcg=gain / best)


def average(rows):
    return {name: sum(r[name] for r in rows) / len(rows) for name in rows[0]}


def interval(values, rounds=2000):
    """Where the average would land 95 times out of 100 with other questions of the same kind (bootstrap). Few questions give a wide range."""
    draw = random.Random(7)
    means = sorted(sum(draw.choices(values, k=len(values))) / len(values) for _ in range(rounds))
    return means[int(rounds * .025)], means[int(rounds * .975)]


def wilson(right, count, z=1.96):
    """The 95% range of a share. Honest for few questions too: 16 of 16 is 81% to 100%, not 100% to 100%."""
    if not count:
        return 0.0, 0.0
    share, k = right / count, z * z / count
    middle, half = (share + k / 2) / (1 + k), z / (1 + k) * (share * (1 - share) / count + k / count / 4) ** .5
    return max(0.0, middle - half), min(1.0, middle + half)
