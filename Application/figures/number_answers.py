"""Answers number questions from the table of verified figures. No model, no cost.

In:  a question such as "What was the profit in Q2?"
Out: the figure, its growth and its page
"""
import logging
import re
from copy import deepcopy
from pathlib import Path

from app import research_quality_v1 as core
from app.research_report_backend_v2 import authorized_pdf

from figures import number_engine as engine
from reading import annual_report, pdf_reader, scanned_results
from shared import ask_model, live, text_tools
from shared.budget import Calls, NeedCalls
from shared.chat_pdfs import KINDS, calls_here, same_company, saved_summaries
from summaries import call_summary, document_summary

LOG = logging.getLogger(__name__)


class Cites:
    """Ties a number to the app's own evidence passage on the same page. A number that cannot be found there is not used."""

    def __init__(self):
        self.ids, self.evidence, self.package = {}, [], {}

    def add(self, chunk, package):
        key = (package, chunk["chunk_id"])
        if key not in self.ids:
            self.ids[key] = f"E{len(self.ids) + 1}"
            self.evidence.append(dict(deepcopy(chunk), evidence_id=self.ids[key]))
            self.package[self.ids[key]] = package
        return self.ids[key]

    def find(self, snapshot, pages, value, line=None):
        if line:                                 # a scan: the row as read from the picture, not the machine text under it
            c = next((c for c in snapshot["chunks"] if c["metadata"].get("page") in pages), None)
            return [self.add(dict(c, chunk_id=f"{c['chunk_id']}#{len(line)}{line[-60:]}", text=line + "\n(Read from the picture of this page. A ? could not be read safely.)"), snapshot["package_sha256"])] if c else []
        want = {round(abs(value) * f, 4) for f in (1, 100, 10)}          # printed in crore, lakh or million
        for c in snapshot["chunks"]:
            if c["metadata"].get("page") in pages and any(round(n, 4) in want for n in text_tools.numbers(c["text"])):
                return [self.add(c, snapshot["package_sha256"])]
        return []


def numbers_of(b, passages, quarter):
    """The verified figures of one PDF: from its saved summary, plus total revenue as spoken in the call. (figures, period, name)"""
    if passages is not None:
        metrics = list((b or {}).get("metrics") or [])
        metrics = [dict(m) for m in text_tools.settled(metrics + call_summary.spoken_revenue(passages, engine.label(quarter), metrics))]
        for m in metrics:                # a second growth rate next to the same figure must never stay hidden
            m["rates"] = [] if m.get("calculated") or m.get("unit") == "%" else engine.other_rates(m["metric"], m["value"], m.get("yoy_pct"), m.get("prior"), passages, m["pages"])
        return metrics
    if not b:
        return []
    if b.get("kind") == "annual_report":
        return annual_report.statement_metrics(b)
    return scanned_results.add_eps(b) if b.get("kind") == "results" else b.get("metrics") and "net_sales" in {m["metric"] for m in b["metrics"]} and text_tools.settled(b["metrics"]) or document_summary.table_metrics(b.get("tables") or [])


def fair_calls(briefs, known):
    """A call can compare a consolidated figure with last year's standalone one. When the results PDF of that company is in the chat,
    the call's summary also shows the like-for-like growth. The spoken words stay as they are. Free, by code."""
    for b in briefs:
        sheets = [x for x in known.values() if x.get("kind") == "results" and same_company(x.get("company"), b.get("company"))]
        proof = [(e["basis"], engine.period(e["period"]), e["with"], e["without"], []) for x in sheets for e in x.get("ebitda") or []]
        line = lambda m, sheet: dict(metric=m["metric"], period=engine.period(m["period"]), basis=m["basis"], value=m["value"], prior=m.get("prior"), stated=m.get("yoy_pct"), sheet=sheet, conflict="")
        mine = [m for m in b.get("metrics") or [] if engine.period(m["period"]) and not m.get("calculated") and m.get("unit") != "%"]
        rows = [line(m, False) for m in mine]
        engine.match_basis(rows + [line(m, True) for x in sheets for m in scanned_results.add_eps(x) if engine.period(m["period"])], proof)
        found = False
        for m, f in zip(mine, rows):
            m.pop("fair", None)
            if f["found"]:
                old = next((e[2] for e in proof if m["metric"] == "ebitda" and e[0] == f["basis"] and e[1] == (f["period"][0], f["period"][1] - 1)), None)
                old = old or next((x["prior"] for s in sheets for x in scanned_results.add_eps(s) if (x["metric"], engine.period(x["period"]), x["basis"]) == (m["metric"], f["period"], f["basis"])), None)
                said = text_tools.growth(m)
                if old and said is None and m.get("priors"):      # the call gives two figures for last year, the results PDF settles it
                    m["fair"], found = dict(prior=old, note=f"Like for like ({f['basis']}, from the results PDF): against {old:,.2f}."), True
                elif old and said is not None and abs((m["value"] / old - 1) * 100 - said) >= .05:
                    m["fair"], found = dict(prior=old, note=f"Like for like ({f['basis']}, from the results PDF): against {old:,.2f}. In the call it is {said:+.1f}%, because last year's {m['prior']:,.2f} is on another basis." if m.get("prior") else f"Like for like ({f['basis']}, from the results PDF): against {old:,.2f}. The call says {said:+.1f}%."), True
            elif f["conflict"]:
                m["fair"] = dict(note=f["conflict"] + ".")
        if found:                                # the quality label must use the fair growth too
            copy = [dict(m, prior=(m.get("fair") or {}).get("prior") or m.get("prior"), yoy_pct=None if (m.get("fair") or {}).get("prior") else m.get("yoy_pct"), priors=None if (m.get("fair") or {}).get("prior") else m.get("priors")) for m in b["metrics"] if not m.get("calculated")]
            call_summary.add_margins(copy)
            for m in b["metrics"]:
                new = next((x for x in copy if m.get("calculated") and (x["metric"], x["period"], x["basis"]) == (m["metric"], m["period"], m["basis"])), None)
                if new and text_tools.growth(new) is not None:
                    m["fair"] = dict(gap=text_tools.growth(new))
            label = call_summary.result_quality(copy, b["quarter"])
            if label["label"] != "Not assessed":
                b["result"] = dict(label, why=label["why"].rstrip(". ") + ". Profit and EBITDA are compared on the same basis, from the results PDF")


def explain(facts, ebitda=()):
    """Adds to each figure why the company gives a second growth rate for it, or that this is not clear."""
    for f in facts:
        rates, f["rates"] = f.get("rates") or [], []
        if rates:
            others = [(x["metric"], x["period"], float(x["value"]), x["basis"]) for x in facts]
            f["conflict"] = ". ".join([f["conflict"]] * bool(f["conflict"]) + engine.rate_notes(f["metric"], f["period"], float(f["value"]), rates, others, f["basis"], ebitda))
    return facts


def ebitda_proof(cites, snap, b, basis):
    """The rows of the results PDF that EBITDA is made of, as one source passage."""
    table = next((t for t in b.get("tables") or [] if t["title"] == f"Results ({basis})" and t["rows"]), None)
    if not table:
        return []
    rows = [r for r in table["rows"] if re.search(r"before (?:exceptional|tax)|finance costs?|depreciation|other income|revenue from", r["label"], re.I) and not re.search("comprehensive", r["label"], re.I)]
    line = f"Results ({basis}, {table['unit']})\n" + "\n".join(f"{r['label']}: " + ", ".join(f"{c} {v}" for c, v in zip(table["columns"], r["values"])) for r in rows)
    return cites.find(snap, table["rows"][0]["pages"], 0, line)


def swapped_headings(snapshot, m):
    """The directors' report repeats the profit of the group and of the company side by side. If the audited group profit stands under the
    heading of the other one, the reader must know. By code, free. -> a sentence, or "" """
    other, want = {"consolidated": "standalone", "standalone": "consolidated"}.get(m["basis"]), [m["value"], m.get("prior")]
    for c in snapshot["chunks"] if other and None not in want else ():
        text = " ".join(c["text"].split())
        heads = {b: text.lower().find(b) for b in (m["basis"], other)}
        row = re.search(r"profit(?:/\(loss\))? after tax\s+((?:[\d,]+\.\d+\s+){3}[\d,]+\.\d+)", text, re.I)
        if not row or min(heads.values()) < 0 or max(heads.values()) > row.start():
            continue
        v = [float(x.replace(",", "")) for x in row[1].split()]
        side = {b: v[2 * n:2 * n + 2] for n, b in enumerate(sorted(heads, key=heads.get))}
        if side[other] == want != side[m["basis"]]:
            return f"The directors' table on p. {c['metadata'].get('page')} has the headings the other way round: it prints {side[m['basis']][0]:,.2f} as {m['basis']} and {m['value']:,.2f} as {other}. This is the figure of the audited {m['basis']} statement"
    return ""


def number_answer(research, store, chat, pkg, question, snapshot, asked, more=None):
    """Exact figures from every PDF of this company in the chat. Free when the PDFs were summarised before.
    more: summaries made a moment ago, not yet part of the chat. Then no call is ever paid here."""
    saved, snapshots = store.load(chat), {pkg: snapshot}
    documents = [d for d in saved["documents"] if d.get("research_ready") is True and d.get("package_sha256")]
    company = snapshot["document"].get("company")
    calls, known = calls_here(research, chat, documents, snapshots, company, pkg), {**saved_summaries(saved["history"]), **(more or {})}
    cites, facts = Cites(), []
    ours = lambda p: bool(snapshots.get(p)) and (p == pkg or same_company(snapshots[p]["document"].get("company"), company))

    def add(p, metrics, quarter, source):
        start = len(facts)
        for m in metrics:
            when = engine.period(m.get("period"))
            ids = cites.find(snapshots[p], m["pages"], m.get("seen", m["value"]), m.get("line")) if when and not m.get("calculated") else []
            if ids:
                text = next(e["text"] for e in cites.evidence if e["evidence_id"] == ids[0])
                special = engine.own_name(m["metric"], m["value"], text)
                if m["metric"].endswith("_margin") and re.search(rf"(?<![\d.]){m['value']:g}\s*(?:%|per ?cent)\s+(?:of|on)\s+total\s+income", text, re.I):
                    m = dict(m, conflict=". ".join(x for x in ((m.get("conflict") or "").rstrip("."), "The company measures it against total income, not against revenue") if x))
                old = ids if "seen" in m else cites.find(snapshots[p], m["pages"], m["prior"], m.get("line")) if m.get("prior") is not None else []
                facts.append(dict(metric=m["metric"], basis=m["basis"], period=when, value=m["value"], unit=m.get("unit") or "", prior=m["prior"] if old else None, prior_ids=old,
                                  stated=m.get("yoy_pct"), source=source, quarter=quarter, ids=ids, special=special, page=m["pages"][0], sheet=bool(b and b.get("kind") == "results"), conflict=(m.get("conflict") or "").rstrip("."), rates=m.get("rates") or []))
        for f in facts[start:]:
            f.update(spoken=p in calls, filed=bool(b and b.get("kind") in ("results", "annual_report")))
    unread, unseen, ebitda, own_way = {}, False, [], {}

    def code_read(p, quarter, source):
        """The plain tables of a presentation, by code. Only what its summary did not bring."""
        if snapshots[p]["document"].get("document_type") != "investor_presentation":
            return
        have = {(f["metric"], f["period"], f["basis"]) for f in facts if not f.get("spoken")}
        found = document_summary.printed_metrics([(c["metadata"].get("page"), c["text"]) for c in snapshots[p]["chunks"]])
        add(p, [m for m in found if (m["metric"], engine.period(m["period"]), m["basis"]) not in have], quarter, source)
    for d in documents:
        p = d["package_sha256"]
        b = known.get(p)
        if p in calls:
            quarter, passages, raw = calls[p]
            add(p, numbers_of(b, passages, quarter), quarter, f"{engine.label(quarter)} call")
            if b is None and more is None:
                unread[p] = quarter
        elif b and ours(p):
            kind = "results PDF" if b.get("kind") == "results" else KINDS.get(snapshots[p]["document"].get("document_type"), "document")
            ebitda += [(e["basis"], engine.period(e["period"]), e["with"], e["without"], ebitda_proof(cites, snapshots[p], b, e["basis"])) for e in b.get("ebitda") or []]
            if b.get("ebitda"):                      # does the company print its EBITDA in the same PDF, and with or without other income?
                named = [(c, text_tools.numbers(c["text"])) for c in snapshots[p]["chunks"] if "ebitda" in c["text"].lower()]
                for e in b["ebitda"]:
                    for c, printed in named:
                        if {round(e["with"], 2), round(e["without"], 2)} & printed == {round(e["without"], 2)} != {round(e["with"], 2)}:
                            own_way.setdefault((e["basis"], engine.period(e["period"])), (p, c))
            found = numbers_of(b, None, None)
            if b.get("kind") == "annual_report" and "pat" in asked["metrics"]:
                found = [dict(m, conflict=swapped_headings(snapshots[p], m) or m.get("conflict")) if m["metric"] == "pat" else m for m in found]
            add(p, found, engine.period(b.get("period")), f"{b.get('period') or ''} {kind}".strip())
            code_read(p, engine.period(b.get("period")), f"{b.get('period') or ''} {kind}".strip())
        else:
            unseen = True
            if ours(p):
                code_read(p, None, KINDS.get(snapshots[p]["document"].get("document_type"), "document"))
    own = engine.period((known.get(pkg) or {}).get("period") or "") if pkg not in calls else calls[pkg][0]
    active = own if own and own[0][0] == "Q" else None
    quarters = [c[0] for c in calls.values()] or sorted({f["quarter"] for f in facts if f["quarter"] and f["quarter"][0][0] == "Q"}, key=engine.order)      # a chat with only a results PDF
    explain(engine.match_basis(facts, ebitda), ebitda)
    have = {(f["period"], f["basis"]) for f in facts if f["metric"] == "ebitda"}
    for basis, when, full, bare, ids in ebitda:      # no call gives EBITDA for this period and these accounts: the results PDF is enough to work it out
        if ids and when and not {(when, basis), (when, "unspecified")} & have or ids and when and basis == asked["basis"] and (when, basis) not in have:
            old = next((x for x in ebitda if x[0] == basis and x[1] == (when[0], when[1] - 1)), None)
            if own_way:                              # the company prints its own EBITDA, without other income: use its way
                at = own_way.get((basis, when))
                facts.append(dict(metric="ebitda", basis=basis, period=when, value=bare, unit="INR crore", prior=old and old[3], prior_ids=ids if old else [], stated=None, source="results PDF", quarter=when if when[0][0] == "Q" else None,
                                  ids=[cites.add(at[1], at[0]), *ids] if at else ids, special="", sheet=True, filed=True, rates=[],
                                  conflict=("The company prints this EBITDA itself, without" if at else "Worked out the way the company does it, without") + f" other income. With other income it is {full:,.2f} crore ({basis})"))
                continue
            facts.append(dict(metric="ebitda", basis=basis, period=when, value=full, unit="INR crore", prior=old and old[2], prior_ids=ids if old else [], stated=None, source="results PDF", quarter=when if when[0][0] == "Q" else None, ids=ids, special="", sheet=True, rates=[],
                              conflict=f"The filing does not print EBITDA. It is worked out from its rows and includes other income. Without it: {bare:,.2f} crore" + (f" against {old[3]:,.2f} a year earlier" if old else "") + f" ({basis})"))
    if "net_sales" in asked["metrics"] and not any(f["metric"] == "net_sales" for f in facts):
        asked = dict(asked, metrics=[m if m != "net_sales" else "revenue" for m in asked["metrics"]], other_name="net sales")
    out, usage = engine.answer(asked, facts, active, quarters), None
    if unread and not (out and out["complete"]):     # a call nobody has summarised yet: read only its numbers, once
        rank = lambda x: engine.order(x)[0]
        todo = []
        for when in engine.resolve(asked, active, quarters):
            exact = [p for p, x in unread.items() if rank(x) == rank(when)]
            todo += exact or [p for p, x in unread.items() if rank(x) - rank(when) in (1, 4) and when not in quarters]
        todo = list(dict.fromkeys(todo))
        if todo:
            paid = Calls(research.app, 2 * len(todo))
            for p in todo:
                quarter, passages, raw = calls[p]
                try:
                    add(p, call_summary.read_numbers(raw, ask_model.Model(paid, 2, research.evidence._directory(chat) / "summary_cache")), quarter, f"{engine.label(quarter)} call")
                except NeedCalls:
                    raise
                except Exception as error:
                    LOG.info("The numbers of one call could not be read: %s", type(error).__name__)
            explain(engine.match_basis(facts, ebitda), ebitda)
            out, usage = engine.answer(asked, facts, active, quarters), paid.account()
    if not out:
        newest = max(quarters + [f["period"] for f in facts], key=lambda x: (engine.order(x)[0], x[0][0] == "Q"), default=None)
        wanted = engine.resolve(asked, active, quarters)
        if newest and wanted and not unseen and all(engine.order(x)[0] > engine.order(newest)[0] for x in wanted):      # no need to pay for a search
            r = core.cited_response(snapshot, question, [], [])
            r.update(usage or {}, answered_by="numbers", message=f"No PDF in this chat covers {' and '.join(map(engine.label, wanted))} yet. The newest period here is {engine.label(newest)}.")
            return r, usage
        return None, usage
    shown = {i for c in out["claims"] for i in c["ids"]}
    if any(f.get("spoken") and f["basis"] in ("unspecified", "not stated") and f["prior"] not in (None, "") and f["metric"] in asked["metrics"] and shown & set(f["ids"]) for f in facts):
        filed = any(d.get("package_sha256") not in known and (snapshots.get(d["package_sha256"]) or {}).get("document", {}).get("document_type") == "quarterly_results" for d in documents)
        out["notes"].append("The call does not say if this is consolidated or standalone, so last year's figure may be on another basis. " + ("The results PDF of this chat can settle it: ask me to summarise it." if filed else "With the results PDF in this chat I can check it."))
    r = core.cited_response(snapshot, question, cites.evidence, [dict(claim=c["claim"], citations=c["ids"], category="financial_performance") for c in out["claims"]], out["missing"],
                            number_table=out["table"], number_frame=out["frame"], number_notes=out["notes"])
    r.update(usage or {}, answered_by="numbers", evidence_packages={e["evidence_id"]: cites.package[e["evidence_id"]] for e in r["evidence"]})
    r["answer_packages"] = list(dict.fromkeys(r["evidence_packages"].values()))
    if len(asked["metrics"]) == len(out["periods"]) == 1:        # the older parts of the app remember a figure this way
        r["financial_frame"] = dict(metric=asked["metrics"][0], period=engine.label(out["periods"][0]), operation="growth" if asked["growth"] else "amount", basis=asked["basis"])
    return r, usage


def exact_rows(research, store, chat, pkg, question, snapshot, old):
    """The existing Release 1 resolver: a row exactly as the open PDF prints it, such as sales or operational EBITDA. Free."""
    if (old or {}).get("action") not in ("financial", "table"):
        return None
    try:
        r = live.prior(research, store, chat, pkg, question, deepcopy(old), None, snapshot, allow_provider=False)
    except Exception as error:                   # without a view the oldest path cannot answer, and must not
        LOG.info("No exact row: %s", type(error).__name__)
        return None
    if not r.get("financial_resolution") or r.get("final_action") not in ("return_answer", "return_partial_answer"):
        return None
    r["answer"] = dict(r["answer"], claims=engine.readable(r["answer"]["claims"]))
    r["answered_by"] = "numbers"
    return r


def headline(research, store, chat, pkg, question, snapshot, when, known):
    """The verified, like-for-like figures of one period from all PDFs. Every route that shows headline figures takes them from here. Free."""
    asked = dict(metrics=[*engine.KEY, "eps"], basis=None, growth=False, headline=True, other_name="", periods=[when], prev=False, last_year=False, each=None)
    for basis in ("consolidated", None):             # the group first. Only if nobody says "consolidated": as printed
        r, _ = number_answer(research, store, chat, pkg, question, snapshot, dict(asked, basis=basis), dict(known))
        if len(((r or {}).get("number_table") or {}).get("rows") or []) > 1:
            return r
    return None


def moved_numbers(b, kind, pkg, snapshot):
    """Revenue, EBITDA, margin and profit of this quarter against last year. By code, from this PDF's verified numbers."""
    when = engine.period(b.get("quarter") if kind == "call" else b.get("period"))
    if not when:
        return None
    cites, facts = Cites(), []
    for m in text_tools.settled(b.get("metrics") or document_summary.table_metrics(b.get("tables") or [])):
        p = engine.period(m.get("period"))
        ids = cites.find(snapshot, m["pages"], m["value"], m.get("line")) if p and not m.get("calculated") else []
        if ids:
            old = cites.find(snapshot, m["pages"], m["prior"], m.get("line")) if m.get("prior") is not None else []
            facts.append(dict(metric=m["metric"], basis=m["basis"], period=p, value=m["value"], unit=m.get("unit") or "", prior=m["prior"] if old else None, prior_ids=old, stated=m.get("yoy_pct"), source="", quarter=when, ids=ids,
                              special=engine.own_name(m["metric"], m["value"], next(e["text"] for e in cites.evidence if e["evidence_id"] == ids[0])), conflict=(m.get("conflict") or "") if m.get("priors") else ""))
    out = engine.answer(dict(metrics=list(engine.KEY), basis=None, growth=False, headline=True, other_name="", periods=[when], prev=False, last_year=False, each=None), facts, when, [when])
    rows = [r for r in (out or {}).get("table", {}).get("rows", []) if r["change"] is not None]
    if not rows:
        return None
    keep = {r["metric"] for r in rows}
    claims = [dict(claim=c["claim"], citations=c["ids"], category="financial_performance") for c in out["claims"] if c["metric"] in keep]
    return dict(claims=claims, evidence=cites.evidence, table=dict(out["table"], rows=rows))


def all_numbers(to=None):
    """Every verified number of every chat, one line each, in a file for Excel. Free. This is the table that number answers use."""
    import csv
    rows, seen, by, ebitda = [], set(), {}, {}
    for chat in [x["chat_id"] for x in live.q.store.list_chats()]:
        saved = live.q.store.load(chat)
        known = saved_summaries(saved["history"])
        for d in saved["documents"]:
            p = d.get("package_sha256")
            if d.get("research_ready") is not True or not p:
                continue
            try:
                snap, passages, quarter = live.q.research.evidence.load(chat, p), None, None
                if snap["document"].get("document_type") in (None, "earnings_transcript"):
                    try:
                        c = pdf_reader.read_call(authorized_pdf(live.q.research, chat, snap))
                        passages, quarter = c["passages"], engine.period(c["quarter"])
                    except Exception:
                        pass
                cites, kind = Cites(), KINDS.get(snap["document"].get("document_type"), "document")
                if (known.get(p) or {}).get("kind") == "results":
                    kind = "results PDF"
                company = snap["document"].get("company") or f"Unknown ({d.get('name') or p[:8]})"      # a missing name is never put together with another PDF
                ebitda.setdefault(company, []).extend((e["basis"], engine.period(e["period"]), e["with"], e["without"], []) for e in (known.get(p) or {}).get("ebitda") or [])
                for m in numbers_of(known.get(p), passages, quarter):
                    key = (snap["document"].get("source_sha256"), m["metric"], m["period"], m["basis"], round(m["value"], 4))
                    if key in seen or m.get("calculated"):
                        continue
                    seen.add(key)
                    ids = cites.find(snap, m["pages"], m.get("seen", m["value"]), m.get("line"))
                    text = next((e["text"] for e in cites.evidence if ids and e["evidence_id"] == ids[0]), "")
                    rows.append(dict(company=company, document=f"{engine.label(quarter)} call" if quarter else kind, file=d.get("name") or snap["document"].get("source"), period=m["period"], metric=engine.NAMES.get(m["metric"], m["metric"]),
                                     qualifier=engine.own_name(m["metric"], m["value"], text) if text else "", basis="not stated" if m["basis"] == "unspecified" else m["basis"], value=round(m["value"], 4), unit=m.get("unit") or "", last_year="" if m.get("prior") is None else m["prior"],
                                     growth_said_by_company="" if m.get("yoy_pct") is None else m["yoy_pct"], page=" ".join(map(str, m["pages"])), printed_on_that_page="NO, so it is not used" if not ids else "no, calculated from rows printed on this page" if "seen" in m else "yes", conflict=m.get("conflict") or "", rates=[(a, b) for a, b in m.get("rates") or []], sheet=kind == "results PDF"))
            except Exception as error:
                LOG.info("One PDF was skipped: %s", type(error).__name__)
    rows.sort(key=lambda r: (r["company"] or "", engine.order(engine.period(r["period"])) if engine.period(r["period"]) else (0, False), r["metric"], r["document"]))
    for r in rows:
        by.setdefault((r["company"], r["period"], r["metric"], r["qualifier"], r["basis"], r["unit"]), []).append(r)
    for name in {r["company"] for r in rows}:        # is the figure said in a call consolidated or standalone? The results PDF knows
        mine = [r for r in rows if r["company"] == name]
        facts = [dict(metric=next((k for k, x in engine.NAMES.items() if x == r["metric"]), r["metric"]), period=engine.period(r["period"]), basis=r["basis"], value=r["value"], prior=r["last_year"], stated=None, sheet=r.pop("sheet"), conflict=r["conflict"]) for r in mine]
        for r, f in zip(mine, engine.match_basis(facts, ebitda.get(name) or [])):
            r.update(basis=f["basis"], conflict=f["conflict"], basis_found_in=f["found"])
            sheet = [x for x in facts if x["sheet"] and f["found"] and (x["metric"], x["period"], x["basis"]) == (f["metric"], f["period"], f["basis"])]
            fair = next((e[2] for e in ebitda.get(name) or [] if f["found"] and f["metric"] == "ebitda" and e[0] == f["basis"] and e[1] == (f["period"][0], f["period"][1] - 1)), None) or next((x["prior"] for x in sheet if x["prior"] not in (None, "")), None)
            fair = fair if fair is not None else f["prior"] if not f["found"] else None
            r["last_year_same_basis"] = "" if fair in (None, "") else fair
            r["growth_same_basis"] = round((float(f["value"]) / float(fair) - 1) * 100, 2) if fair not in (None, "") and float(fair) > 0 and r["unit"] != "%" else ""
    for r in rows:                                   # two growth rates for one figure: explained, or marked as a conflict
        rates, when = r.pop("rates"), engine.period(r["period"])
        if rates and when:
            others = [(x["metric"], engine.period(x["period"]), x["value"], x["basis"]) for x in rows if x["company"] == r["company"]]
            r["conflict"] = ". ".join([r["conflict"]] * bool(r["conflict"]) + engine.rate_notes("ebitda" if r["metric"] == "EBITDA" else r["metric"], when, r["value"], rates, [("ebitda" if a == "EBITDA" else a, b, c, d) for a, b, c, d in others], r["basis"], ebitda.get(r["company"]) or []))
    by = {}
    for r in rows:
        by.setdefault((r["company"], r["period"], r["metric"], r["qualifier"], r["basis"], r["unit"]), []).append(r)
    clash = [v for v in by.values() if any(not engine.same(engine.exact(x["value"]), engine.exact(v[0]["value"])) for x in v)]
    for v in clash:
        for r in v:
            r["conflict"] = ". ".join([r["conflict"]] * bool(r["conflict"]) + [f"Other PDF: {x['value']:g} ({x['document']}, p. {x['page']})" for x in v if x is not r and x["value"] != r["value"]])
    path = Path(to) if to else Path.home() / "Downloads" / "verified_numbers.csv"
    if rows:
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            out = csv.DictWriter(f, fieldnames=list(rows[0]))
            out.writeheader()
            out.writerows(rows)
    good, made = sum(r["printed_on_that_page"] == "yes" for r in rows), sum(r["printed_on_that_page"].startswith("no, calculated") for r in rows)
    print(f"{len(rows)} numbers from {len({(r['company'], r['file']) for r in rows})} PDFs of {len({r['company'] for r in rows})} companies. {good} are printed on their page"
          + (f", {made} are calculated from rows on their page" if made else "") + (f", {len(rows) - good - made} are not found there and are never used" if len(rows) > good + made else "") + ".")
    for v in clash:
        print(f"  Different numbers for {v[0]['company']}, {v[0]['metric']}, {v[0]['period']}: " + " and ".join(f"{x['value']:g} {x['unit']} ({x['document']}, p. {x['page']})" for x in v))
    print(f"Saved: {path}" if rows else "No summaries yet, so there are no numbers.")
    return rows
