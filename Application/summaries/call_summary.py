"""The summary of one earnings call: what it must contain, growth and margins by code, the result label.

In:  the raw reply of the model and the call
Out: a checked summary
"""
import json
import re

from reading.pdf_reader import read_call
from reading.pdf_text import as_text
from shared.checks import Checker, number_passages, second_opinion, tidy_metrics
from shared.text_tools import AREAS, CORE, MONEY, NEW, SENTIMENT, STAGE, growth, listed, number, numbers, period_index, plain, squash
from summaries.prompts import RESULTS

# ---- Rating rules. Change these numbers to change what the labels mean. ----
STRONG = dict(revenue=10, profit=15, margin_pp=-0.5)   # all must be met (YoY %)
WEAK_PROFIT = -5                                       # profit down 5% or more


def has_results(metrics, quarter):
    now = {m["metric"] for m in metrics if m["period"][:1].upper() == "Q" and period_index(m["period"]) == period_index(quarter)}
    return bool(now & {"revenue", "total_income"} and now & {"ebitda", "pbt", "pat"})


FRESH = re.compile(
    r"\b(?:launch(?:ed|ing|es)?|inaugurat\w+|commission(?:ed|ing)|foray\w*|maiden|acqui(?:red|ring|sition)|joint venture|\bJV\b|\bMoU\b|appoint(?:ed|ment)|newly|greenfield|brownfield)\b|"
    r"\b(?:enter(?:ed|ing)?|entry) (?:in|into|to)\b.{0,40}\b(?:market|segment|business|space|geograph\w+|countr\w+)\b|\bfor the first time\b|"
    r"\bnew(?:er)? (?:\w+ ){0,2}(?:products?|models?|plants?|facilit\w+|lines?|capacit\w+|markets?|segments?|geograph\w+|countr\w+|customers?|clients?|orders?|business(?:es)?|vertical|technolog\w+|program\w*|platforms?|projects?|unit|director|ceo|cfo|chairman|promoters?|partner\w*|brands?|variants?|stores?|branches|hospitals?|contracts?)\b", re.I)


def new_things(c, raw, spoken):
    """What is new in the company. Each item needs a source; its stage says whether it has really happened."""
    out = []
    for x in listed(raw, "new")[:12]:
        if c.proof(x, f"{x.get('what') or ''}: {x.get('text') or ''}", spoken):
            x.update(type=x.get("type") if x.get("type") in NEW else "other", stage=x.get("stage") if x.get("stage") in STAGE else "", what=plain(x.get("what") or NEW["other"]), text=plain(x.get("text") or ""))
            out.append(x)
    return out


def new_claim(x):
    stage = {"done": "it has happened", "underway": "work has started", "planned": "planned or announced, not reported as done", "exploring": "only being considered"}.get(x["stage"], "not stated")
    return f"New for the company: {x['what']}: {x['text']} | Stage: {stage}"


COMMONPLACE = set("""plant plants project projects agreement agreements approval approvals approved capacity expansion launch launched signed order orders phase
new line lines company limited business appointment appointed appeal escalation strategy target targets guidance market markets product products facility
customer customers partner partnership deal investment stage work start started contract contracts award plan plans planned possible proposed update decision examination
first second third additional large major from with into and for the unit units service services programme program entry growth north south east west india indian national international global""".split())


def mark_earlier(latest, older):
    """Code, not the model: was this "new" thing already talked about in an earlier call? older: [(quarter, passages)]"""
    company = set(re.findall(r"[a-z]{3,}", latest["company"].lower()))
    own = " ".join(p["text"] for q, passages in older if q == latest["quarter"] for p in passages.values())
    names = {w.lower() for w in re.findall(r"(?<=[a-z,] )[A-Z][A-Za-z]{3,}", own)} - set(re.findall(r"\b[a-z]{4,}", own))      # always written with a capital: a place, project or partner
    for x in latest.get("new", []):
        words = {w for w in re.findall(r"[a-z]{4,}", x["what"].lower())} - COMMONPLACE - company
        words = words & names or words
        x["earlier"] = next(([q, p["page"]] for q, passages in sorted(older, key=lambda o: period_index(o[0])) if period_index(q) < period_index(latest["quarter"])
                             for p in passages.values() if words and p["side"] == "MGMT" and all(re.search(rf"\b{w}", p["text"], re.I) for w in words)), None)


def more_new(items, passages, sides=("MGMT",)):
    """Safety net without the model: sentences that sound new, from passages no item above has used."""
    used, out = {i for x in items for i in x["src"]}, []
    for i, p in passages.items():
        if p["side"] in sides and i not in used:
            out += [(p["page"], p["speaker"], t) for t in re.split(r"(?<!Rs\.)(?<!No\.)(?<!Shri\.)(?<!Mr\.)(?<!Ms\.)(?<=[.?!])\s+(?=[A-Z])", p["text"]) if FRESH.search(t) and 40 < len(t) < 600]
    return out[:15]


def spoken_revenue(passages, quarter, metrics):
    """Safety net by code: "revenue has gone up to INR 38,784 crores from INR 33,233 crores" in the opening remarks.
    Only the company's own total counts: plain "revenue", both years given, and larger than profit for that period."""
    out, y = [], quarter[-4:]
    amount = r"(?:INR|Rs\.?|₹)\s*([\d,]+(?:\.\d+)?)\s*(?:crores?|cr\b)"
    rx = re.compile(r"\b(?:our|the|total|consolidated|company's)\s+(?:total\s+|consolidated\s+)?revenues?(?: from operations?)?\s+(?:has|have|had|was|were|is|stood|grew|rose|increased)\b[^.]{0,70}?" + amount + r"[^.\d]{0,40}?\b(?:from|against|versus|compared (?:to|with))\s+" + amount, re.I)
    for i, p in passages.items():
        if p["side"] == "ANALYST":
            break
        when = ""
        for t in re.split(r"(?<!Rs\.)(?<=[.?!])\s+(?=[A-Z])", p["text"]) if p["side"] == "MGMT" else ():
            cue = re.sub(r"(?:previous|last|corresponding) (?:financial )?(?:year|quarter|period)|year[- ]on[- ]year", "", t, flags=re.I)
            when = "H1 " + y if re.search(r"half[- ]?year|\bH1\b", cue, re.I) and quarter[:2] == "Q2" else quarter if re.search(r"\bquarter\b|\bQ[1-4]\b", cue, re.I) else y if re.search(r"full[- ]year|for the year|during the year|\bFY", cue, re.I) else when
            m = rx.search(t)
            if m and when:
                value, prior = number(m[1]), number(m[2])
                rival = [x["value"] for x in metrics if x["period"] == when and x["metric"] in ("ebitda", "pbt", "pat") and x.get("unit") == "INR crore"]
                if value and prior and all(value > v for v in rival) and not any(x["metric"] == "revenue" and x["period"] == when for x in metrics + out):
                    out.append(dict(metric="revenue", basis="unspecified", period=when, value=value, unit="INR crore", prior=prior, yoy_pct=None, src=[i], pages=[p["page"]]))
    return out


def ask_numbers(model, quarter, passages, ids):
    return model.ask(RESULTS, f"QUARTER: {quarter}\n" + as_text(passages, ids), lambda d: isinstance(d.get("metrics"), (list, dict)), 4000)


def metric_claims(metrics):
    todo = []
    for m in metrics:
        name = f"{CORE[m['metric']]} ({m['basis']}, {m['period']})"
        todo.append((m, "value", f"{name} was {m['value']:g} {m.get('unit')}"))
        if m["prior"] is not None:
            todo.append((m, "prior", f"{name}: same period last year was {m['prior']:g}"))
        if m["yoy_pct"] is not None:
            todo.append((m, "yoy_pct", f"{name}: changed {m['yoy_pct']:+g}% year on year"))
    return todo


def read_numbers(file, model):
    """Only the headline numbers of one call, for a number question about a call nobody has summarised yet.
    Two small calls, and the same checks as in the full summary: by code against the page, then a second reading."""
    call = read_call(file)
    passages, c = call["passages"], Checker(call["passages"])
    ids = number_passages(passages)
    metrics = [m for m in tidy_metrics(ask_numbers(model, call["quarter"], passages, ids)) if c.metric(m)] if ids else []
    todo = metric_claims(metrics)
    for n in second_opinion(model, [(t, m["src"]) for m, _, t in todo], passages):
        m, kind, _ = todo[n]
        m["bad" if kind == "value" else kind] = True if kind == "value" else None
    metrics = [m for m in metrics if not m.get("bad")]
    return merge_same(metrics + spoken_revenue(passages, call["quarter"], metrics))


def check_brief(raw, call, model, full):
    c, passages = Checker(call["passages"]), call["passages"]
    b = dict(company=str(raw.get("company") or "").strip(), call_date=str(raw.get("call_date") or ""),
             quarter=call["quarter"], congrats=call["congrats"], full=full)
    if not b["company"] or squash(b["company"])[:8] not in squash(" ".join(p["text"] for p in passages.values())):
        raise ValueError("The company name could not be confirmed in the PDF.")

    b["metrics"] = [m for m in tidy_metrics(raw) if c.metric(m)]
    if not has_results(b["metrics"], b["quarter"]):       # the main numbers are missing: one small extra read of the number passages
        ids = number_passages(passages)
        if ids:
            again = ask_numbers(model, b["quarter"], passages, ids)
            old = {(m["metric"], m["period"], m["basis"]) for m in b["metrics"]}
            b["metrics"] += [m for m in tidy_metrics(again) if c.metric(m) and (m["metric"], m["period"], m["basis"]) not in old]
    b["commitments"] = []
    for x in listed(raw, "commitments")[:12]:
        if c.proof(x, f"{x.get('promise', '')} {x.get('timeline') or ''}", True):
            x["area"] = x.get("area") if x.get("area") in AREAS else "other"
            x["due"] = x.get("due") if period_index(x.get("due")) else None
            t = x.get("target")
            ok = isinstance(t, dict) and t.get("metric") in CORE and t.get("op") in ("at_least", "at_most") and number(t.get("value")) is not None
            x["target"] = dict(t, value=number(t["value"])) if ok else None
            b["commitments"].append(x)
    b["one_offs"] = [x for x in listed(raw, "one_offs") if x.get("effect") in ("helped", "hurt") and c.proof(x, x.get("text"), True)]
    s = raw.get("sentiment") if isinstance(raw.get("sentiment"), dict) else {}
    b["sentiment"] = s if s.get("label") in SENTIMENT and c.proof(s, s.get("why"), True) else None

    b["card"] = [x for x in listed(raw, "card")[:3] if c.proof(x, x.get("text"), True)] if full else []
    b["takeaways"] = [x for x in listed(raw, "takeaways")[:5] if c.proof(x, f"{x.get('lead')}: {x.get('text')}", True)] if full else []
    if full:
        b["new"] = new_things(c, raw, True)
    b["facts"] = [x for x in listed(raw, "facts")[:25] if c.proof(x, f"{x.get('label')}: {x.get('value')}", True)] if full else []
    b["unanswered"] = [x for x in listed(raw, "unanswered")[:4] if c.proof(x, x.get("text"))] if full else []
    b["sections"] = []
    for sec in listed(raw, "sections")[:6] if full else []:
        good = [x for x in listed(sec, "bullets")[:5] if c.proof(x, f"{x.get('lead')}: {x.get('text')}", True)]
        if good:
            b["sections"].append(dict(title=str(sec.get("title") or "More"), bullets=good, quote=c.quote(sec["quote"]) if sec.get("quote") else None))

    if full:   # second model call: does the source really mean this?
        todo = metric_claims(b["metrics"])
        for k in ("card", "one_offs", "unanswered"):
            todo += [(x, k, x["text"]) for x in b[k]]
        todo += [(x, "takeaway", f"{x['lead']}: {x['text']}") for x in b["takeaways"]]
        todo += [(x, "new", new_claim(x)) for x in b["new"]]
        todo += [(x, "facts", f"{x['label']}: {x['value']}") for x in b["facts"]]
        todo += [(x, "commitments", f"Management commitment: {x['promise']} | Timeline: {x['timeline']} | Due: {x['due']}") for x in b["commitments"]]
        for sec in b["sections"]:
            todo += [(x, "bullet", f"{x['lead']}: {x['text']}") for x in sec["bullets"]]
            if sec["quote"]:
                todo.append((sec["quote"], "quote", f"Quote by {sec['quote']['speaker']}: {sec['quote']['text']}"))
        if b["sentiment"]:
            todo.append((b["sentiment"], "sentiment", f"Management sentiment about the future is {b['sentiment']['label']}: {b['sentiment']['why']}"))
        for n, why in second_opinion(model, [(plain(t), x["src"]) for x, _, t in todo], passages).items():
            item, kind, text = todo[n]
            c.reject(text, why)
            if kind in ("prior", "yoy_pct"):
                item[kind] = None              # the amount can stay, only the comparison goes
            else:
                item["bad"] = True
        keep = lambda xs: [x for x in xs if not x.get("bad")]
        for k in ("metrics", "card", "one_offs", "unanswered", "takeaways", "new", "facts", "commitments"):
            b[k] = keep(b[k])
        for sec in b["sections"]:
            sec["bullets"] = keep(sec["bullets"])
            sec["quote"] = None if sec["quote"] and sec["quote"].get("bad") else sec["quote"]
        b["sections"] = [s for s in b["sections"] if s["bullets"]]
        b["sentiment"] = None if b["sentiment"] and b["sentiment"].get("bad") else b["sentiment"]

    b["metrics"] += spoken_revenue(passages, b["quarter"], b["metrics"])
    b["metrics"] = merge_same(b["metrics"])
    add_margins(b["metrics"])
    b["result"] = result_quality(b["metrics"], b["quarter"], spoken_ebitda(passages))
    b["withheld"] = c.withheld
    b["said"] = other_numbers(b, passages) if full else []
    if full:
        b["more_new"] = more_new(b["new"], passages)
    return b


def other_numbers(b, passages):
    """Management sentences with a number the summary did not use, so nothing is lost."""
    used = json.dumps({k: v for k, v in b.items() if k not in ("withheld", "congrats")}, ensure_ascii=False)
    have = numbers(re.sub(r'"(?:src|pages)": \[[^\]]*\]', "", used))
    out = []
    for p in passages.values():
        for s in re.split(r"(?<!Rs\.)(?<=[.?!])\s+(?=[A-Z])", p["text"]) if p["side"] == "MGMT" else ():
            if numbers(" ".join(m[0] for m in MONEY.finditer(s))) - have:
                out.append((p["page"], p["speaker"], s))
    return out


def merge_same(metrics):
    """One row per figure. Rates that disagree with each other or with the amounts are kept as a visible conflict."""
    out = {}
    for m in metrics:
        first = out.setdefault((m["metric"], m["basis"], m["period"], m["value"], m["unit"]), m)
        first.setdefault("rates", [])
        if m.get("yoy_pct") is not None and m["yoy_pct"] not in first["rates"]:
            first["rates"].append(m["yoy_pct"])
        if first is not m:
            first["src"], first["pages"] = sorted({*first["src"], *m["src"]}), sorted({*first["pages"], *m["pages"]})
            if first.get("prior") is None:
                first["prior"] = m.get("prior")
            elif m.get("prior") not in (None, first["prior"]):
                first["priors"] = sorted({*first.get("priors", [first["prior"]]), m["prior"]})
    for m in out.values():
        rates = m.pop("rates")
        real = growth(m) if m["unit"] != "%" and m.get("prior") and m["prior"] > 0 else None
        clash = rates and m["unit"] != "%" and (max(rates) - min(rates) >= .5 or real is not None and any(abs(r - real) >= .5 for r in rates))
        m["conflict"] = ""
        if clash:
            m["conflict"] = "The document says " + " and ".join(f"{r:g}%" for r in rates) + (f", its own figures give {real:.1f}%" if real is not None else ", so it is not used for the rating")
            if real is None:
                m["yoy_pct"] = None
        if m.get("priors"):
            m["conflict"] = (m["conflict"] + ". " if m["conflict"] else "") + "Last year's figure is given as " + " and ".join(f"{p:g}" for p in m["priors"])
    return list(out.values())


def add_margins(metrics):
    """EBITDA margin from EBITDA and revenue, when the call gives both on the same basis."""
    find = {(m["metric"], m["basis"], period_index(m["period"]), m["period"][:1]): m for m in metrics}
    for (name, basis, when, kind), e in list(find.items()):
        r = find.get(("revenue", basis, when, kind))
        if name != "ebitda" or not r or r.get("unit") != e.get("unit") or not r["value"] or ("ebitda_margin", basis, when, kind) in find:
            continue
        now, ge, gr = e["value"] / r["value"] * 100, growth(e), growth(r)
        before = None if ge is None or gr is None or gr <= -100 else now * (1 + gr / 100) / (1 + ge / 100) if ge > -100 else None
        metrics.append(dict(metric="ebitda_margin", basis=basis, period=e["period"], value=round(now, 2), unit="%",
                            prior=None if before is None else round(before, 2), yoy_pct=None, calculated=True,
                            src=sorted({*e["src"], *r["src"]}), pages=sorted({*e["pages"], *r["pages"]})))


def spoken_ebitda(passages):
    """'EBITDA has increased by 5% on year-on-year basis': the quarter's growth when management gives no amount. Company level only."""
    for p in passages.values():
        if p["side"] != "MGMT":
            continue
        longer = False
        for x in re.split(r"(?<=[.!?])\s+(?=[A-Z])", p["text"]):
            longer = bool(re.search(r"\b(?:half|H1|H2|nine months?|full[- ]year|for the year|FY)\b", x, re.I)) or longer and not re.search(r"\bquarter\b", x, re.I)
            m = re.match(r"(?:(?:And|Also|During the quarter),? )?(?:(?:our|the) )?(?:overall |consolidated |total )?EBITDA (?:has |have |was |is )?(?:also )?(increased|grown|grew|gone up|up|declined|decreased|fallen|fell|gone down|down) (?:by )?(?:nearly |about |around |over )?(\d+(?:\.\d+)?)\s?%", x, re.I)
            if m and not longer and re.search(r"year[- ]on[- ]year|\by-?o-?y\b|last year|previous year|corresponding", x, re.I) and "margin" not in x.lower():
                return -float(m[2]) if re.match(r"dec|fall|fell|gone down|down", m[1], re.I) else float(m[2])
    return None


def result_quality(metrics, quarter, ebitda_said=None):
    best = None
    for basis in ("consolidated", "standalone", "unspecified"):
        rows = {}
        for m in metrics:
            if m["basis"] == basis and m["period"][:1].upper() == "Q" and period_index(m["period"]) == period_index(quarter):
                rows.setdefault(m["metric"], []).append(m)
        g = {k: growth(v[0]) for k, v in rows.items() if len({x["value"] for x in v}) == 1}   # two values = do not judge
        g = {k: v for k, v in g.items() if v is not None}
        if best is None or len(g) > len(best[1]):
            best = (basis, g)
    basis, g = best
    revenue = g.get("revenue", g.get("total_income"))
    profit = g.get("pat", g.get("pbt", g.get("ebitda")))
    if revenue is None or profit is None:
        known = [f"{n} {x:+.1f}%" for n, x in (("Revenue", revenue), ("Profit", g.get("pat", g.get("pbt"))), ("EBITDA", g.get("ebitda"))) if x is not None]
        return dict(label="Not assessed", why=(", ".join(known) + f" vs last year ({basis}). " if known else "") + ("Total revenue growth was not found." if revenue is None else "Profit growth was not found."))
    margin, ebitda, span = g.get("ebitda_margin"), g.get("ebitda", ebitda_said), ""
    own = margin
    if margin is None:                               # no quarterly EBITDA amount was given: use the half year or full year that ends with this quarter
        longer = [m for m in metrics if m["metric"] == "ebitda_margin" and m["basis"] == basis and m["period"][:1].upper() != "Q" and period_index(m["period"]) == period_index(quarter) and growth(m) is not None]
        if longer:
            margin, span = growth(longer[0]), longer[0]["period"].split()[0] + " " if longer[0]["period"][:1].upper() == "H" else "full-year "
    why = f"Revenue {revenue:+.1f}%, profit {profit:+.1f}%" + (f", EBITDA {ebitda:+.1f}%" if ebitda is not None and own is None else "") + (f", EBITDA margin {own:+.1f} pp" if own is not None else "") + f" vs last year ({basis})"
    if own is None and margin is not None:
        why += f". {span.strip().capitalize() if span.startswith('full') else span.strip()} EBITDA margin {margin:+.1f} pp, shown only, not counted for the quarter"
    if ebitda is None and own is None and revenue >= STRONG["revenue"] and profit >= STRONG["profit"]:
        why += ". The quarter's EBITDA is not given, so it is not called Strong"
    if profit <= WEAK_PROFIT:
        label = "Weak"
    elif revenue >= STRONG["revenue"] and min(profit, ebitda if ebitda is not None else profit) >= STRONG["profit"] and (ebitda is not None or own is not None) and (own is None or own >= STRONG["margin_pp"]):
        label = "Strong"
    else:
        label = "Average"
    return dict(label=label, why=why)
