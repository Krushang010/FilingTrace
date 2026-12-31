"""The front door for summaries: one or many PDFs in, one summary each out, or a comparison of calls.

In:  PDFs
Out: summaries and what they cost
"""
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from reading.pdf_reader import read_call, read_doc
from reading.pdf_text import as_text, clean_title
from shared.ask_model import CACHE, Model, openai_call
from shared.text_tools import KINDS, period_index, same_company
from summaries.call_summary import check_brief
from summaries.document_summary import analyse_doc
from summaries.promises import track_record
from summaries.prompts import FACTS, RULES, STORY

def wants_comparison(question):
    return bool(re.search(r"\b(?:compare|promis|commit|deliver(?:ed)? on|walk(?:ing)? the talk|track record|kept|keep (?:its|their) word|"
                          r"fail(?:ed)? to|last quarter|previous quarter|rat(?:e|ing) (?:the |of )?management)", question, re.I))


def analyse(files, compare=False, quarters=None, call=openai_call, max_calls=12, cache=CACHE, one_company=False):
    started = time.perf_counter()
    files = [files] if isinstance(files, (str, Path, bytes)) else list(files)
    calls = sorted((read_call(f, (quarters or {}).get(f)) for f in files), key=lambda c: period_index(c["quarter"]))
    names = [c["quarter"] for c in calls]
    if len(set(names)) != len(names):
        raise ValueError(f"Two files are for the same quarter: {names}. Nothing was spent.")
    if compare and len(calls) < 2:
        raise ValueError("Upload at least two quarters to check promises. Nothing was spent.")
    model = Model(call, max_calls, cache)
    shape = lambda d: isinstance(d.get("metrics"), list) and isinstance(d.get("commitments"), list)
    long = RULES + FACTS + STORY

    def read(c):
        text = f"QUARTER: {c['quarter']}\n" + as_text(c["passages"])
        # Full story for the latest call only. Older calls get a short, cheap read.
        saved = model.cache and model.path(long, text).exists()
        full = c is calls[-1] or bool(saved)
        ok = (lambda d: shape(d) and isinstance(d.get("sections"), list)) if full else shape
        return check_brief(model.ask(long if full else RULES + FACTS, text, ok), c, model, full)
    with ThreadPoolExecutor(4) as pool:
        briefs = list(pool.map(read, calls))
    if not one_company and any(not same_company(b["company"], briefs[-1]["company"]) for b in briefs[:-1]):
        raise ValueError("These calls are from different companies: " + ", ".join(b["company"] for b in briefs))
    track = track_record(model, calls, briefs) if compare else None
    history = [dict(quarter=b["quarter"], result=b["result"]["label"], sentiment=(b["sentiment"] or {}).get("label", "Not assessed")) for b in reversed(briefs)]
    return dict(latest=briefs[-1], history=history, track=track, usage=dict(model.usage, seconds=round(time.perf_counter() - started, 1)))


def load(f):
    """A path, or (name, bytes) from an upload box. A bare name is also looked up in Downloads."""
    if isinstance(f, tuple):
        return str(f[0]), f[1]
    path = next((p for p in (Path(f), Path.home() / "Downloads" / f) if p.is_file()), None)
    if not path:
        raise FileNotFoundError(f"No file called '{f}' here ({Path.cwd()}) or in Downloads. Nothing was spent. "
                                "Right-click the PDF, choose 'Copy as path', and paste it like r\"C:\\folder\\file.pdf\".")
    return path.name, path.read_bytes()


def analyse_upload(files, question="", quarters=None, call=openai_call, max_calls=12, cache=CACHE, each=False, one_company=False):
    """each=True: every call gets its own full summary, newest first. Otherwise calls of one company become one result.
    one_company=True: the app has already made sure that all files are of one company.
    One file or many, any mix. Every document gets its own summary; only earnings calls are ever compared."""
    started, notes, docs, results = time.perf_counter(), [], [], []
    owner = lambda d: "one" if one_company else d["company"] or d["name"]      # a call without a company name is never put together with another one
    for f in [files] if isinstance(files, (str, Path, tuple)) else list(files):
        name, data = load(f)
        if any(d["data"] == data for d in docs):
            notes.append(f"{name} is the same file as another upload, so it was read once.")
            continue
        try:
            d = read_doc(data, name)
            if d["kind"] == "call":
                d["quarter"] = read_call(data, (quarters or {}).get(name))["quarter"]
                twin = next((x for x in docs if x["kind"] == "call" and (owner(x), x["quarter"]) == (owner(d), d["quarter"])), None)
                if twin:
                    notes.append(f"{name} is the same quarter ({d['quarter']}) as {twin['name']}, so only the first one was used.")
                    continue
                said = re.search(r"(?<![A-Za-z])Q([1-4])", clean_title(name), re.I)
                if said and said[1] != d["quarter"][1]:
                    notes.append(f"{name} says Q{said[1]} in its name, but inside it is the {d['quarter']} call. The PDF's own quarter is used.")
            docs.append(d)
        except Exception as error:
            results.append(dict(kind="error", title=clean_title(name), files=[name], error=str(error)))
    calls, jobs = {}, []
    for d in docs:
        if d["kind"] == "call":
            calls.setdefault(owner(d), []).append(d)
        else:
            jobs.append([d])
    compare = wants_comparison(question)
    groups = [sorted(g, key=lambda d: -period_index(d["quarter"])) for g in calls.values()]
    jobs = ([[d] for g in groups for d in g] if each and not compare else list(calls.values())) + jobs
    if compare and not any(len(j) > 1 for j in calls.values()):
        notes.append("To compare quarters or check promises, upload at least two earnings calls of the same company.")

    def work(group):
        d, model = group[0], Model(call, max_calls, cache)
        try:
            if d["kind"] == "call":
                r = analyse([x["data"] for x in group], compare=compare and len(group) > 1, quarters={x["data"]: x["quarter"] for x in group}, call=call, max_calls=max_calls, cache=cache, one_company=one_company)
                return dict(kind="call", title=f"Earnings call {r['latest']['quarter']}", files=[x["name"] for x in group], data=r, usage=r["usage"])
            b = analyse_doc(d, model)
            return dict(kind=d["kind"], title=f"{KINDS[d['kind']]} {b['period']}".strip(), files=[d["name"]], data=b, usage=model.usage)
        except Exception as error:           # one bad document must not lose the others
            return dict(kind="error", title=clean_title(d["name"]), files=[x["name"] for x in group], error=str(error), usage=model.usage)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(work, jobs)) + results
    usage = {k: round(sum(r.get("usage", {}).get(k, 0) for r in results), 4) for k in ("calls", "cached", "input_tokens", "output_tokens", "cost_usd")}
    return dict(results=results, notes=notes, usage=dict(usage, seconds=round(time.perf_counter() - started, 1)))
