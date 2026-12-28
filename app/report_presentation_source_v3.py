"""Streamlit research report and source-page links."""
import re
import os
from urllib.parse import quote
import streamlit as st

SECTIONS={
 "financial_performance":"Financial performance",
 "margins_and_cash_flow":"Profitability and cash flow",
 "business_and_segments":"Business and segments",
 "new_developments":"New developments",
 "orders_and_demand":"Orders, customers and demand",
 "growth_and_investment":"Expansion and capital allocation",
 "management_outlook":"Management outlook and guidance",
 "risks_and_uncertainties":"Risks and execution challenges",
 "watchpoints":"What to monitor next",
 "other":"Other material disclosures",
}
METRICS={"sales":"Sales","total_revenue":"Total revenue","adjusted_ebitda":"Adjusted EBITDA","adjusted_ebitda_margin":"Adjusted EBITDA margin","operational_ebitda":"Operational EBITDA","operational_ebitda_margin":"Operational EBITDA margin","revenue":"Revenue","ebitda":"EBITDA","pat":"PAT","gross_profit":"Gross profit",
         "ebitda_margin":"EBITDA margin","gross_margin":"Gross margin","pat_margin":"PAT margin",
         "operating_cash_flow":"Operating cash flow","free_cash_flow":"Free cash flow",
         "net_debt":"Net debt","order_book":"Order book","eps":"EPS"}

def literal(value):
    return re.sub(r"([\\`*_{}\[\]()<>#+.!|$])",r"\\\1",str(value)).replace("\n"," ")

def source_link(base,chat_id,package,page=None):
    if package==os.environ.get("RAG_UNAVAILABLE_SOURCE_PACKAGE"): return None
    if not re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}",base): return None
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}",str(chat_id)) or not re.fullmatch(r"[0-9a-f]{64}",str(package)): return None
    url=f"{base}/research/chats/{quote(chat_id,safe='')}/documents/{package}/source"
    return url+f"#page={page}" if type(page) is int and page>0 else url

def citation_links(citations,evidence,base,chat,package):
    links=[]
    for eid in citations:
        item=evidence.get(eid)
        if not item: continue
        page=(item.get("metadata") or {}).get("page")
        url=source_link(base,chat,package,page)
        label=literal(f"{eid} · p. {page}") if type(page) is int else literal(eid)
        links.append(f"[{label}]({url})" if url else label)
    return " · ".join(links)

def report_for_turn(turn):
    if not isinstance(turn,dict): return {}
    response=turn.get("response") or {}
    report=response.get("research_report") or {}
    if response.get("verification_status") not in {"synthesis_claims_verified","source_quotes_matched"} or report.get("version") not in {"financial_report_v1","financial_report_v2"}:
        return {}
    # Present only one canonical row for a repeated undated metric; the original
    # response remains untouched, and unresolved figures are explicitly visible.
    from copy import deepcopy
    from app.report_native_facts import fiscal_key
    report=deepcopy(report)
    rows=report.get("comparisons",[])
    dated=[r for r in rows if fiscal_key(r["current_period"],r["period_kind"],report.get("india_fiscal_calendar",False))[0]!="literal"]
    kept=[]; unresolved=[]
    for row in rows:
        label=str(row["current_period"]).casefold().strip()
        if not re.fullmatch(r"[hq][1-4]|(?:this|current) (?:quarter|half.year)",label):
            kept.append(row); continue
        candidates=[x for x in dated if x["metric"]==row["metric"] and x["basis"]==row["basis"] and x["unit"]==row["unit"] and x["period_kind"]==row["period_kind"] and (not re.fullmatch(r"[hq][1-4]",label) or x["current_period"].lower().startswith(label+" "))]
        if len(candidates)==1 and candidates[0]["current_value"]==row["current_value"]:
            continue
        unresolved.append(row)
    report["comparisons"]=kept
    report["unresolved_period_rows"]=unresolved
    return report

def period_key(label,india=False):
    if india:
        from app.report_native_facts import fiscal_key
        key=fiscal_key(label,"quarter",True)
        if key[0].startswith("Q"): return ("fiscal",key[1],int(key[0][1]))
    text=" ".join(str(label).casefold().replace(","," ").split())
    match=re.search(r"\bq([1-4])\s*(?:fy|fiscal year)\s*(20\d{2}|\d{2})\b",text)
    if match:
        year=int(match[2]); year=year+2000 if year<100 else year
        return ("fiscal",year,int(match[1]))
    from datetime import datetime
    for pattern,formats in (
        (r"\b\d{1,2}\s+[a-z]+\s+20\d{2}\b",("%d %B %Y","%d %b %Y")),
        (r"\b[a-z]+\s+\d{1,2}\s+20\d{2}\b",("%B %d %Y","%b %d %Y")),
        (r"\b20\d{2}-\d{2}-\d{2}\b",("%Y-%m-%d",))):
        m=re.search(pattern,text)
        if m:
            for fmt in formats:
                try:
                    date=datetime.strptime(m.group(),fmt)
                    return ("date",date.year,date.month,date.day)
                except ValueError: pass
    return ("literal",text)

def current_quality(report):
    periods=[p for p in report.get("periods",[]) if p.get("period_kind")=="quarter"]
    if not periods: return []
    keys={period_key(p["period_label"],report.get("india_fiscal_calendar",False)) for p in periods}
    if len(keys)!=1: return []
    return [q for q in report.get("quality",[]) if q.get("period_kind")=="quarter"
            and period_key(q["period"],report.get("india_fiscal_calendar",False)) in keys]

def show_report(result,base,chat_id):
    report=report_for_turn(result)
    if not report: return False
    response=result["response"]
    evidence={e["evidence_id"]:e for e in response.get("evidence",[])}
    package=report["package_sha256"]
    def links(row):
        return citation_links(row.get("citations",[]),evidence,base,chat_id,package)
    def bullet(row):
        loc=links(row)
        if loc: st.markdown("- "+literal(row["claim"])+"  ·  "+loc)
    st.subheader("Financial research brief")
    st.markdown("**"+literal(report.get("company") or report["source"])+"**")
    periods=[p for p in report.get("periods",[]) if p.get("period_kind")=="quarter"]
    if not periods: periods=report.get("periods",[])
    if periods:
        st.markdown(" · ".join(literal(p["period_label"])+" "+links(p) for p in periods[:2]))
    source=source_link(base,chat_id,package)
    if source: st.markdown("[Open original PDF]("+source+")")
    elif package==os.environ.get("RAG_UNAVAILABLE_SOURCE_PACKAGE"): st.caption("Original PDF unavailable; saved source passages and page labels are retained.")
    if result.get("status")=="partial" or (response.get("answer") or {}).get("status")=="partial":
        st.warning("Verified report available. Some source details or proposed claims could not be verified.")
    cols=st.columns(3)
    quality=report.get("quality",[])
    current=current_quality(report)
    q=current[0] if len({x["label"] for x in current})==1 else None
    if q is None and not current and quality:
        q=quality[0]  # The displayed period and basis are explicit; never label H1 as Q2.
    # A single selected assessed period, clearly labelled; full breakdown below.
    cols[0].metric("Results assessment",q["label"] if q else "Not assessed")
    if q: cols[0].caption(q["period"]+" · "+q["basis"])
    sentiment=report.get("sentiment",{})
    cols[1].metric("Management outlook",sentiment.get("label","Not assessed"))
    cols[1].caption("Evidence-based tone, not a prediction")
    congrats=report.get("congratulations")
    cols[2].metric("Congrats mentions",str(congrats["count"]) if congrats is not None else "N/A")
    cols[2].caption("Literal transcript words only")
    if sentiment.get("citations"):
        st.markdown("Management outlook evidence: "+links(sentiment))
        for reason in sentiment.get("reasons",[])[:3]: bullet(reason)
    if congrats and congrats["pages"]:
        st.markdown("Congratulations mentions: "+" · ".join(
            f"[p. {x['page']} ({x['count']})]({source_link(base,chat_id,package,x['page'])})"
            for x in congrats["pages"] if source))
    highlights=report.get("highlights",[]) or report.get("comparisons",[])[:4]
    if highlights:
        st.markdown("### Key takeaways")
        for row in highlights: bullet(row)
    rows=report.get("comparisons",[])
    st.markdown("### Financial comparisons")
    if rows:
        # Group by duration, periods and basis to keep unrelated figures apart.
        groups={}
        for row in rows:
            key=(row["current_period"],row["period_kind"],row["basis"])
            groups.setdefault(key,[]).append(row)
        for (cur,kind,basis),items in groups.items():
            st.markdown("**"+literal(basis.title())+" · "+literal(cur)+"**")
            table=["| Metric | "+literal(cur)+" | "+"Prior-year amount | Unit | YoY / pp | Evidence |",
                   "|---|---:|---:|---|---:|---|"]
            for row in items:
                table.append("| "+" | ".join([literal(METRICS.get(row["metric"],row["metric"])),
                    literal(row["current_value"]),literal(row["prior_value"] if row["prior_value"] is not None else "—"),literal(row["unit"]),literal((row.get("change") or "—")+(" ("+row["change_method"]+")" if row.get("change_method") else "")),links(row)])+" |")
            st.markdown("\n".join(table))
        st.caption("Reported YoY changes are distinguished from calculated changes. A dash means unavailable, not zero. Margins use percentage-point differences.")
    else:
        st.info("No source-supported numerical actuals passed verification.")
    if report.get("unresolved_period_rows"):
        with st.expander("Other figures with unresolved reporting periods"):
            st.caption("These amounts are not assigned to a fiscal year or used for comparisons.")
            for row in report["unresolved_period_rows"]: bullet(row)
    if quality:
        with st.expander("How the results assessment was derived"):
            st.caption("Directional change in at least two comparable revenue/profit/margin metrics. Not an audit or investment rating.")
            for row in quality:
                st.markdown(literal(row["period"]+" · "+row["basis"]+": "+row["label"]+" ("+", ".join(row["metrics"])+")")+"  "+links(row))
    topics=report.get("insights",[])
    for category,label in SECTIONS.items():
        selected=[x for x in topics if x["category"]==category and (category=="new_developments" or x["claim"] not in {h["claim"] for h in highlights})]
        if selected:
            st.markdown("### "+label)
            for item in selected: bullet(item)
    if not any(x.get("category")=="management_outlook" for x in topics):
        st.caption("No independently checked management guidance in the available report evidence. Upload the earnings call for commentary.")
    with st.expander("Coverage and limitations"):
        coverage=response.get("summary_coverage") or {}
        st.write(f"Readable chunks processed: {coverage.get('processed_chunks','?')} / {coverage.get('indexed_chunks','?')}")
        st.write(f"Verified evidence batches represented: {coverage.get('represented_batches','?')} / {coverage.get('batches','?')}")
        for limitation in (response.get("answer") or {}).get("missing",[]): st.write("• "+str(limitation))
        st.caption("Native PDF text only; page layout, unreadable OCR and full original-document completeness have not been independently verified.")
    with st.expander("Supporting source passages"):
        for eid,item in evidence.items():
            st.markdown(citation_links([eid],evidence,base,chat_id,package))
            st.text(item["text"])
    return True

def render_quarter_history(history,documents,active,base,chat_id):
    # Only reports already generated inside this durable chat; no paid calls.
    active_meta=(active or {}).get("identified_metadata") or {}
    package_set={d.get("package_sha256") for d in documents}
    reports={}
    for _,turn in reversed(history):
        r=report_for_turn(turn)
        if r and r.get("package_sha256") in package_set:
            reports.setdefault(r["package_sha256"],r)
    company=active_meta.get("company")
    key=(active or {}).get("package_sha256")
    if not company and key in reports: company=reports[key].get("company")
    if not reports or not company: return
    def company_key(name): return " ".join(re.sub(r"[^a-z0-9 ]"," ",str(name).casefold()).split()).removesuffix(" limited").removesuffix(" ltd")
    rows=[]
    for r in reports.values():
        if company_key(r.get("company"))!=company_key(company): continue
        # Use only explicitly verified current quarter labels.
        qperiods=[p for p in r.get("periods",[]) if p.get("period_kind")=="quarter"]
        if not qperiods or len({period_key(p["period_label"],r.get("india_fiscal_calendar",False)) for p in qperiods})!=1: continue
        period=qperiods[0]["period_label"]
        quality=current_quality(r)
        labels={x["label"] for x in quality}
        grade=next(iter(labels)) if len(labels)==1 else "Not assessed / mixed bases"
        if not quality: grade="Not assessed"
        rows.append({"Quarter":period,"Results":grade,"Management":r.get("sentiment",{}).get("label","Not assessed"),
                     "Source":r["source"],"Package":r["package_sha256"]})
    with st.expander("Quarter history",expanded=True):
        st.caption("Only verified reports in this chat. One row per uploaded source; no outside data.")
        if not rows:
            st.write("No explicitly identified reporting quarter has been verified yet.")
        if rows:
            table=["| Quarter | Results | Tone |", "|---|---|---|"]
            for row in sorted(rows,key=lambda r:period_key(r["Quarter"]),reverse=True):
                url=source_link(base,chat_id,row["Package"])
                label=literal(row["Quarter"])
                if url: label=f"[{label}]({url})"
                table.append("| "+" | ".join([label,literal(row["Results"]),literal(row["Management"])])+" |")
            st.markdown("\n".join(table))
            for row in rows:
                url=source_link(base,chat_id,row["Package"])
                if url: st.markdown("["+literal(row["Source"])+"]("+url+")")
        if len(rows)<2: st.caption("Upload and summarize another call/results PDF to start a history.")
