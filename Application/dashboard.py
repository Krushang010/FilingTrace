"""The dashboard: how much the app is used, what it costs, how fast it is, what went wrong, and how good it is. Free.

    python Application/main.py --watch

In:  monitor.db and the call ledgers next to the chats, evaluation/component_report.json
Out: a page in the browser. It only reads.
"""
import inspect
import json
import math
import re
import sqlite3
import statistics
import sys
import time
from contextlib import closing
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

ROOT, CHATS = (Path(p) for p in sys.argv[1:3])
WIDE = dict(width="stretch") if "width" in inspect.signature(st.altair_chart).parameters else dict(use_container_width=True)      # the older word for the same thing
BLUE, GREY = "#257de0", "#8a8a8a"
OUTCOMES = {"answered": "Answered", "partial": "Answered in part", "not_found": "Said: not in the PDFs", "not_proven": "Could not prove it", "question": "Asked back", "outside": "Not about the PDFs", "technical": "Broke", "message": "Fixed message", "needs_approval": "No calls approved"}
ROUTES = {"numbers": "Number engine", "langgraph": "Research agent", "summary": "Summary agent", "message": "Fixed message", "none": "Nobody, it broke"}
SIGNALS = {"broken": "App: a step broke", "fallback": "Research: broke, the older agent answered", "reading": "Reading: a scan could not be used", "search": "Search: first search was not enough", "checker": "Checker: threw a sentence out", "partial": "Answer: only a part was found",
           "slow": "Speed: over 30 seconds", "expensive": "Cost: over 5 cents"}
STEPS = {"read_pdf": "Open the PDFs", "understand": "Understand", "search": "Search", "qdrant": "Order by meaning: Qdrant", "numpy": "Order by meaning: NumPy", "look_further": "Search again", "write": "Write", "check": "Check", "repair": "Repair", "finish": "Finish", "numbers": "Number engine", "summary": "Summary agent"}


def rows(folder):
    path = folder / "monitor.db"
    if not path.is_file():
        return [], {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return [json.loads(b) for b, in db.execute("SELECT body FROM runs ORDER BY at")], {i: bool(g) for i, g in db.execute("SELECT id, good FROM feedback")}


def spending(folder):
    """Every paid call since the first day, summaries and new PDFs too. A ledger is one start of the app, so its calls count for that day."""
    out = []
    for f in sorted(folder.glob("provider_ledger_app_*.json")):
        day = re.search(r"_(\d{4})(\d\d)(\d\d)_", f.name)
        try:
            calls = json.loads(f.read_text(encoding="utf-8"))["attempts"]
        except (OSError, ValueError, KeyError):
            continue
        usd = sum((c.get("input_tokens") or 0) * (1 if c["endpoint"] == "llm" else .02) + (c.get("output_tokens") or 0) * 5 for c in calls) / 1e6
        if day and calls:
            out.append(dict(day="-".join(day.groups()), usd=usd, calls=len(calls), tokens=sum(c.get("total_tokens") or 0 for c in calls), failed=sum(c.get("status") == "failed" for c in calls)))
    return out


def late(times, q):
    times = sorted(times)
    return times[max(0, math.ceil(len(times) * q) - 1)]


def bars(data, x, y, title, tip, form=",.0f", height=None, extra=()):
    """Lying bars with the number at the end."""
    base = alt.Chart(pd.DataFrame(data)).encode(y=alt.Y(y, sort=None, title=None, axis=alt.Axis(labelLimit=300, ticks=False, domain=False)), x=alt.X(x, title=title, axis=None),
                                                tooltip=[alt.Tooltip(y, title=" "), alt.Tooltip(x, title=tip, format=form), *extra])
    chart = base.mark_bar(color=BLUE, size=16, cornerRadiusEnd=4) + base.mark_text(align="left", dx=6, color=GREY).encode(text=alt.Text(x, format=form))
    st.altair_chart(chart.properties(height=height or 34 * len(data) + 10), **WIDE)


def counted(some, names):
    """-> bars for a list of words, most frequent first"""
    found = {}
    for x in some:
        found[x] = found.get(x, 0) + 1
    return [dict(what=names.get(k, k or "other"), count=n) for k, n in sorted(found.items(), key=lambda x: -x[1])]


def live(folder):
    runs, thumbs = rows(folder)
    paid = spending(folder)
    days = st.segmented_control("Time", ["Today", "7 days", "30 days", "All"], default="All", label_visibility="collapsed") or "All"
    first = {"Today": time.mktime(time.strptime(time.strftime("%Y-%m-%d"), "%Y-%m-%d")), "7 days": time.time() - 7 * 86400, "30 days": time.time() - 30 * 86400, "All": 0}[days]
    runs, paid = [r for r in runs if r["at"] >= first], [p for p in paid if p["day"] >= time.strftime("%Y-%m-%d", time.localtime(first))]
    top = st.columns(4)
    top[0].metric("Spent on AI", f"${sum(p['usd'] for p in paid):.2f}", help="Estimate from the token counts and list prices. Everything: questions, summaries, new PDFs. Your OpenAI bill is the final word.")
    top[1].metric("Paid AI calls", f"{sum(p['calls'] for p in paid):,}", help=f"{sum(p['tokens'] for p in paid):,} tokens. Failed calls: {sum(p['failed'] for p in paid)}")
    top[2].metric("Questions recorded", len(runs))
    voted = [thumbs[r["id"]] for r in runs if r["id"] in thumbs]
    top[3].metric("Thumbs up", f"{sum(voted)} of {len(voted)}" if voted else "no votes yet")
    if paid:
        per = pd.DataFrame(paid).groupby("day", as_index=False).sum(numeric_only=True)
        st.markdown("**Spent per day**")
        chart = alt.Chart(per).mark_bar(color=BLUE, size=22, cornerRadiusEnd=4).encode(x=alt.X("day:O", title=None, axis=alt.Axis(labelAngle=0, labelOverlap=True)), y=alt.Y("usd:Q", title="dollars", axis=alt.Axis(format="$.2f", tickCount=4, domain=False)),
                                                                                     tooltip=[alt.Tooltip("day:O", title="Day"), alt.Tooltip("usd:Q", title="Dollars", format="$.3f"), alt.Tooltip("calls:Q", title="AI calls"), alt.Tooltip("tokens:Q", title="Tokens", format=",")])
        st.altair_chart(chart.properties(height=200), **WIDE)
    if not runs:
        st.info("No question has been recorded here yet. Ask the app something, then press R. Questions from before this version were not recorded, only their cost.")
        return
    about = [r for r in runs if r["outcome"] not in ("outside", "message")]
    seconds = [r["seconds"] for r in runs if r["route"] != "message"] or [0]      # a greeting would make the app look fast
    top = st.columns(4)
    top[0].metric("Typical time (p50)", f"{statistics.median(seconds):.1f} s", help="Half of the questions were faster")
    top[1].metric("Slow end (p95)", f"{late(seconds, .95):.1f} s", help="Only 1 of 20 questions was slower")
    top[2].metric("Cost of a question", f"${statistics.mean(r['usd'] for r in runs):.4f}")
    top[3].metric("Answered in full", f"{sum(r['outcome'] == 'answered' for r in about) / len(about):.0%}" if about else "-", help=f"{sum(r['outcome'] == 'answered' for r in about)} of {len(about)} questions about the PDFs. Answered, not: answered rightly. Whether an answer is right is measured on the Quality page.")
    a, b = st.columns(2, gap="large")
    with a:
        st.markdown("**How questions ended**")
        bars(counted([r["outcome"] for r in runs], OUTCOMES), "count:Q", "what:N", None, "Questions")
        st.markdown("**Who answered**")
        bars(counted([r["route"] for r in runs], ROUTES), "count:Q", "what:N", None, "Questions")
    with b:
        st.markdown("**Where to look first**", help="Marks set by code. They point at a part of the app, they do not prove that the answer is wrong.")
        marks = counted([s for r in runs for s in r["signals"]], SIGNALS)
        if marks:
            bars(marks, "count:Q", "what:N", None, "Questions")
        else:
            st.caption("No marks.")
        spent = {}
        for r in runs:
            for s in r["steps"]:
                spent.setdefault(s["name"], []).append(s)
        st.markdown("**Average seconds of each step**")
        bars([dict(what=STEPS.get(n, n), seconds=statistics.mean(s["seconds"] for s in v), usd=statistics.mean(s.get("usd", 0) for s in v), times=len(v)) for n, v in sorted(spent.items(), key=lambda x: -statistics.mean(s["seconds"] for s in x[1]))],
             "seconds:Q", "what:N", None, "Seconds", ".1f", extra=[alt.Tooltip("usd:Q", title="Dollars", format="$.4f"), alt.Tooltip("times:Q", title="Times used")])
    one_question(runs, thumbs)


def one_question(runs, thumbs):
    st.divider()
    st.markdown("**Look inside one question**")
    newest = runs[::-1][:500]
    table = pd.DataFrame([dict(When=time.strftime("%d %b %H:%M", time.localtime(r["at"])), Question=r["question"], Ended=OUTCOMES.get(r["outcome"], r["outcome"]), Seconds=r["seconds"], Dollars=r["usd"],
                              Thumb={True: "👍", False: "👎"}.get(thumbs.get(r["id"]), ""), Answered_by=ROUTES.get(r["route"], r["route"]), Marks=", ".join(r["signals"]), Company=r["company"]) for r in newest])
    chosen = st.dataframe(table, hide_index=True, **WIDE, height=min(380, 38 + 35 * len(newest)), on_select="rerun", selection_mode="single-row",
                          column_config={"Company": st.column_config.TextColumn(width="medium"), "Dollars": st.column_config.NumberColumn(format="$%.4f"), "Seconds": st.column_config.NumberColumn(format="%.1f"), "Answered_by": "Answered by", "Question": st.column_config.TextColumn(width="large")}).selection.rows
    st.caption("Click the box left of a question to see its steps." if not chosen else "")
    if not chosen:
        return
    r = newest[chosen[0]]
    st.markdown("#### " + safe(r["question"]))
    st.write(safe(" ".join(r["answer"]) or r["message"] or "No text."))
    if r.get("error"):
        st.error(f"Something broke here: {r['error']}")
    if r["steps"]:
        data = [dict(what=f"{n}. {STEPS.get(s['name'], s['name'])}", start=s["start"] - r["at"], end=s["start"] - r["at"] + s["seconds"], seconds=s["seconds"], calls=s.get("calls", 0), usd=s.get("usd", 0)) for n, s in enumerate(r["steps"], 1)]
        base = alt.Chart(pd.DataFrame(data)).encode(y=alt.Y("what:N", sort=None, title=None, axis=alt.Axis(ticks=False, domain=False)), tooltip=[alt.Tooltip("what:N", title="Step"), alt.Tooltip("seconds:Q", title="Seconds", format=".2f"), alt.Tooltip("calls:Q", title="AI calls"), alt.Tooltip("usd:Q", title="Dollars", format="$.4f")])
        chart = base.mark_bar(color=BLUE, size=16, cornerRadius=4).encode(x=alt.X("start:Q", title="seconds since the question"), x2="end:Q") + base.mark_text(align="left", dx=6, color=GREY).encode(x="end:Q", text=alt.Text("seconds:Q", format=".1f"))
        st.altair_chart(chart.properties(height=30 * len(data) + 50), **WIDE)
    for s in r["steps"]:
        f = s["facts"]
        if s.get("error"):
            st.error(f"{STEPS.get(s['name'], s['name'])} broke: {s['error']}")
        if f.get("found") is not None:
            with st.expander(f"{STEPS[s['name']]}: {len(f['found'])} pieces"):
                st.dataframe(pd.DataFrame(f["found"], columns=["document", "page", "text"]), hide_index=True, **WIDE)
        for c in f.get("thrown_out") or []:
            st.warning(f"The checker threw out: {safe(c['claim'])}\n\nWhy: {safe(c['why'])}")


def safe(text):
    return re.sub(r"([\\`*_{}\[\]<>$#~|])", r"\\\1", str(text))


def quality():
    path = ROOT / "evaluation" / "component_report.json"
    if not path.is_file():
        st.info("Run this first, it is free: python evaluation/component_report.py")
        return
    d = json.loads(path.read_text(encoding="utf-8"))
    c, s = d["components"], d["search"]["all"]
    app = c["speed"]["all"]
    pick = {x["asks"]: x for x in c["lines"]}
    st.caption(f"{c['questions']} questions on companies the app had never seen, run once ({c['when'] or ''}). Search ranking: {s['questions']} questions on development PDFs.")
    top = st.columns(5)
    for box, name, asks in zip(top, ("Right answers", "Right figures", "Right page found", "Sentences proven"), ("Is the answer right?", "Questions that ask for one figure: is it right in every way?", "Is a right page among the pieces? (hit rate)", "Is each sentence proven by its page? (faithfulness)")):
        x = pick[asks]
        box.metric(name, f"{x['share']:.0%}", help=f"{x['right']} of {x['whole']}. 95% range: {x['low']:.0%} to {x['high']:.0%}. {x['note']}")
    top[4].metric("Wrong answers", f"{c['wrong_answers']} of {c['questions']}", help="The other misses were silent or incomplete, not wrong")
    a, b = st.columns(2, gap="large")
    with a:
        st.markdown("**Which part caused the errors**")
        bars([dict(what=n, count=len(v)) for n, v in sorted(c["causes"].items(), key=lambda x: -len(x[1]))], "count:Q", "what:N", None, "Questions")
        with st.expander("Each error and its cause"):
            st.dataframe(pd.DataFrame([dict(Question=q, Part=n, Cause=why) for n, v in c["causes"].items() for q, why in v.items()]), hide_index=True, **WIDE)
        if d.get("repair"):
            st.caption(f"After the repairs, {d['repair']['right']} of {d['repair']['asked']} of these known questions are right. That checks the repairs, it is not a new score.")
    with b:
        st.markdown("**Recall@5: three ways to search**", help="Of the facts an answer needs, how many are in the first five pieces?")
        names = dict(words="Words only (BM25)", meaning="Meaning only (embeddings)", both="Both (the app)")
        bars([dict(what=names[w], share=v["5"]["recall"]) for w, v in s["ways"].items()], "share:Q", "what:N", None, "Recall@5", ".0%")
        st.dataframe(pd.DataFrame([{"Search": names[w], "Recall@10": f"{v['10']['recall']:.0%}", "Precision@5": f"{v['5']['precision']:.0%}", "MRR@10": f"{v['10']['mrr']:.2f}", "nDCG@10": f"{v['10']['ndcg']:.2f}"} for w, v in s["ways"].items()]), hide_index=True, **WIDE)
        st.caption(f"Precision@5 cannot pass {s['best_precision5']:.0%} here: most questions have only one right piece.")
    st.markdown("**Every part**")
    st.dataframe(pd.DataFrame([{"Part": x["part"], "Question it answers": x["asks"], "Score": f"{x['right']} of {x['whole']}", "Share": x["share"] * 100, "95% range": f"{x['low']:.0%} to {x['high']:.0%}"} for x in c["lines"]]), hide_index=True, **WIDE,
                 height=38 + 35 * len(c["lines"]), column_config={"Share": st.column_config.ProgressColumn(format="%.0f%%", min_value=0, max_value=100)})
    st.caption(f"Speed in that run: p50 {app['p50']:.0f} s, p95 {app['p95']:.0f} s. Cost: ${app['usd']:.4f} a question.")


st.set_page_config(page_title="FilingTrace dashboard", page_icon="📈", layout="wide")
st.markdown("<style>.block-container{max-width:1180px;padding-top:3.2rem}</style>", unsafe_allow_html=True)
st.title("FilingTrace dashboard")
use, good = st.tabs(["Use, cost and speed", "Quality"])
with use:
    tests = ROOT / "data" / "evaluation" / "chats"
    where = st.radio("Which chats", ["My chats", "Test runs"], horizontal=True, label_visibility="collapsed") if tests.is_dir() else "My chats"
    live(tests if where == "Test runs" else CHATS)
with good:
    quality()
