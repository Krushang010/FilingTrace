"""Single document research dispatcher: use existing verified evidence, retrieval and storage.
No provider, vector-store or upload implementation is replaced.
"""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
from functools import wraps
from hashlib import sha256
import re, logging
from fastapi import HTTPException
from app.report_dialogue_final import question_plan as old_plan
from app.report_dialogue_v2 import answer_financial
from app.report_native_facts import extract_native, flat, MONEY, NUM, amount, unit, fiscal_key, period_label
from app.research_report_v2 import derive_report, cache_valid, reuse_verified_actuals
from app.research_report_backend_v2 import authorized_pdf
from app.storage.frozen_data import evidence_hash
from app.orchestration.intent_router import FinancialIntentRouter
from app.observability_v2 import timed_call

LOG=logging.getLogger(__name__)
VERSION="document_research_quality_v1"
SUMMARY=re.compile(r"^(?:(?:please )?(?:summari[sz]e|summaries)(?: (?:this|the|attached|this document|the document|this pdf|the pdf|it|attached pdf|the attached document))?|(?:please )?(?:regenerate|refresh|rebuild) (?:the )?(?:financial |research )?(?:report|summary)|(?:financial |research )?(?:report|summary))[.!? ]*$",re.I)
TOPICS={
 "orders":r"\b(?:order book|orderbook|contracts? under negotiation|confirmed orders?|order pipeline|pipeline opportunities)\b",
 "gross_margin":r"\bgross margins?\b",
 "outlook":r"\b(?:outlook|guidance|expect(?:s|ed|ations?)?|forecast|target)\b",
 "risk":r"\b(?:risks?|challenges?|uncertaint(?:y|ies)|headwinds?)\b",
 "growth":r"\b(?:growth drivers?|catalysts?|growth opportunities|key drivers?)\b",
 "business":r"\b(?:business model|what does .* do|business segments?|products?)\b",
 "highlights":r"\b(?:takeaways?|highlights?)\b",
}
CATEGORIES={"orders":{"orders_and_demand"},"gross_margin":{"margins_and_cash_flow","financial_performance"},
            "outlook":{"management_outlook"},"risk":{"risks_and_uncertainties"},
            "growth":{"growth_and_investment","orders_and_demand","management_outlook"},
            "business":{"business_and_segments"},"highlights":set()}
WORDS={"one":1,"two":2,"three":3,"four":4,"five":5,"six":6,"seven":7,"eight":8,"nine":9,"ten":10}

def count_requested(q):
    m=re.search(r"\b(?:exactly\s+|top\s+|(?:give|list|identify)\s+(?:me\s+)?(?:the\s+)?|(?:what are|what is)\s+(?:the\s+)?)(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:(?:most important|key|biggest|main|major|top|investor|business|financial)\s+)*(?:takeaways?|highlights?|growth drivers?|drivers?|risks?|challenges?|reasons?|points?|catalysts?|products?)\b",q,re.I)
    if not m:return None
    return max(1,min(10,int(m[1]) if m[1].isdigit() else WORDS[m[1].lower()]))

def previous_topic(history,package):
    for question,turn in reversed(history):
        r=turn.get("response") or {}
        scope=(r.get("document_research") or {}).get("package_sha256")
        if scope and scope!=package:break
        if scope!=package or turn.get("status") not in {"complete","partial"}:continue
        if turn.get("intent")=="document_research":
            return (r.get("quality_context") or {}).get("topic"),turn.get("resolved_question",question)
    return None,None

def route_question(question,history,package,company,summarize=False):
    q=flat(question).lower().rstrip("?! .")
    # Keep scope and known external capabilities. No semantic classifier in this path.
    if re.search(r"\b(?:stock(?: exchange)? price|share price|market price|market cap(?:italization)?)\b",q) and re.search(r"\b(?:current|latest|today|live|now|currently)\b",q):
        return {"action":"message","status":"unavailable","message":"Live market data and web search are not available. I can research the uploaded PDF."}
    guard=FinancialIntentRouter().route(question,attachment_status="ready",has_context=bool(history))
    if guard.route in {"external_unavailable","out_of_scope"}:
        return {"action":"message","status":"unavailable","message":guard.message}
    normalized=re.sub(r"\bwhat (was|is) its actual amount\b",r"what \1 the actual amount",question,flags=re.I)
    old=old_plan(normalized,history,package,company)
    if old["action"]=="conversation":return {"action":"message","status":"non_research","message":old["message"]}
    if old["action"]=="clarify":return {"action":"message","status":"clarification","message":old["message"]}
    if re.search(r"\b(?:compare|versus|vs\.?)\b.*\b(?:companies|company|other company|peer|peers)\b",q):
        return {"action":"message","status":"clarification","message":"Select the relevant company document first. This question endpoint researches only the active PDF."}
    # Explicit page restrictions are executed by the existing retrieval service.
    if re.search(r"\bpages?\s+\d+\b",q):return {"action":"retrieve","question":question}
    n=count_requested(q)
    if n is None and (summarize or guard.route=="document_summary" or SUMMARY.fullmatch(q) or old["action"]=="summary"):return {"action":"summary","question":question}
    # Multi-period comparisons must be table-shaped, not mistaken for single-metric follow-ups.
    periods=re.findall(r"\b([qh][1-4])(?:\s*fy\s*(20\d{2}|\d{2}))?\b",q)
    if len(periods)>=2 and re.search(r"\b(?:compare|table|versus|vs|difference)\b",q):
        return {"action":"table","periods":periods,"question":question}
    if old["action"]=="financial" and n is None:return old
    topic=next((k for k,p in TOPICS.items() if re.search(p,q)),None)
    if re.search(r"\b(?:business model|explain what .* does|how does .* make money)\b",q):topic="business"
    if old["action"] in {"overview","segments"}:topic="business"
    prev,prev_q=previous_topic(history,package)
    is_reference=bool(re.match(r"^(?:does|did|is|was|will|can|could|how|what)\s+(?:that|it|this|those|these)\b",q))
    if is_reference and not prev:return {"action":"message","status":"clarification","message":"Which item in this document do you mean?"}
    if is_reference and prev:
        topic=topic or prev
        resolved=f"{question} The preceding question referred to: {prev_q}."
    else:resolved=question
    if topic:
        return {"action":"topic","topic":topic,"question":resolved,"requested_count":n,"overview":old["action"]=="overview" or "business model" in q}
    # Any other question addressed to the attached PDF goes to grounded retrieval.
    # No reclassification by the older generic intent router.
    return {"action":"retrieve","question":resolved,"requested_count":n}

def remap_ids(ids,index):
    if not ids or not all(i in index for i in ids):return None
    return list(dict.fromkeys(index[i] for i in ids))

def archive_index(response,current):
    index={}
    for e in response.get("evidence") or []:
        c=current.get(e.get("chunk_id"))
        if c and evidence_hash(e)==evidence_hash(c):index[e["evidence_id"]]=c["evidence_id"]
    return index

def native_extra(raw,evidence,native):
    # Extract explicit first/second quarter revenue prose and gross-profit/margin
    # reported in an anchored financial review, never numbers from analyst questions.
    import pymupdf
    qkey=native["context"].get("quarter")
    if not qkey:return
    year=qkey[1]
    bypage={}
    for e in evidence:bypage.setdefault(e["metadata"].get("page"),[]).append(e)
    def add(metric,period,value,u,quote,page,prior=None,prior_period=None):
        hits=[e["evidence_id"] for e in bypage.get(page,[]) if any(" ".join(quote.split()[i:i+8]) in flat(e["text"]) for i in range(max(0,len(quote.split())-7)))]
        if not hits:return
        native["rows"].append(dict(kind="actual",metric=metric,current_period=period,prior_period=prior_period,period_kind="quarter" if period.startswith("Q") else "half_year",
          current_value=value,prior_value=prior,reported_growth=None,unit=u,basis="unspecified",citations=hits,
          quote=quote,claim=f"{metric} {period}: {value} {u}",category="financial_performance",method="exact_native_prose"))
    with pymupdf.open(stream=raw,filetype="pdf") as pdf:
        for page,p in enumerate(pdf,1):
            t=flat(p.get_text())
            anchor=re.search(r"financial highlights for the first half of financial year\s+(20\d{2})",t,re.I)
            if not anchor or int(anchor[1])!=year:continue
            section=t[anchor.start():]
            for m in re.finditer(r"\b(first|second) quarter had revenues? of (?:only\s+)?"+MONEY,section,re.I):
                q="Q1" if m[1].lower()=="first" else "Q2"
                add("revenue",f"{q} FY{year%100:02d}",amount(m),unit(m),m[0]+" "+section[m.end():m.end()+90],page)
            m=re.search(r"\bgross margin was "+MONEY+r" in the first half,?[^.]{0,120}? compared to the (?:INR|Rs\.?|₹)\s*("+NUM+r")\s*(crores?|millions?|lakhs?)\s+that we saw in H1 FY(\d{2})",section,re.I)
            if m:
                prior=None
                # Current amount is independently supported; prior follows explicit period and matching unit.
                groups=m.groups()
                pv=groups[2];pu=groups[3];py=groups[4]
                if unit(m)=="INR crore" and pu.lower().startswith("cr") and int(py)==(year-1)%100:
                    prior=str(Decimal(pv.replace(",","")))
                add("gross_profit",f"H1 FY{year%100:02d}",amount(m),unit(m),m[0],page,prior,f"H1 FY{py}" if prior is not None else None)
            m=re.search(r"\bgross margin percentage was ("+NUM+r")% in H1\b",section,re.I)
            if m:add("gross_margin",f"H1 FY{year%100:02d}",m[1].replace(",",""),"%",m[0],page)
            break

def native_commentary(raw,evidence):
    """Exact, first-person reported order and margin statements.
    Restrict native evidence to explicit management/financial-review wording.
    """
    import pymupdf
    items=[]
    with pymupdf.open(stream=raw,filetype="pdf") as pdf:
        for page,p in enumerate(pdf,1):
            t=flat(p.get_text())
            candidates=[]
            pattern=r"\b(?:our|the company.s) current order book of (?:about |approximately )?"+MONEY+r",? together with contracts under negotiation of (?:about |approximately )?(?:INR|Rs\.?|₹)\s*("+NUM+r")\s*(crores?|millions?|lakhs?)"
            for m in re.finditer(pattern,t,re.I):
                u2=m[4].lower()
                u2="INR crore" if u2.startswith("cr") else "INR million" if u2.startswith("million") else "INR lakh"
                candidates.append((m[0],f"The reported current order book was about INR {amount(m)} {unit(m).removeprefix('INR ')}. Separately, contracts under negotiation were about INR {m[3]} {u2.removeprefix('INR ')}; those negotiations are not presented as confirmed orders.","orders_and_demand"))
            # Use statements anchored by the explicit management financial review;
            # do not infer analyst questions or compare different timeframes.
            if re.search(r"financial highlights for the first half of financial year",t,re.I):
                for m in re.finditer(r"gross margin percentage was ("+NUM+r")% in (H[12])\. It was lower than the ("+NUM+r")% seen in (FY\s*\d{2,4}) due to ([^.]{3,100})\.",t,re.I):
                    candidates.append((m[0],f"Management attributed the lower gross margin to {m[5]}. The reported margin was {m[1]}% in {m[2]} versus {m[3]}% in {m[4]}.","margins_and_cash_flow"))
                for m in re.finditer(r"while we are not giving (?:a )?revenue guidance at this stage, we believe that (H[12]) revenues for this financial year are likely to be materially better than (H[12])\.",t,re.I):
                    candidates.append((m[0],f"Management expects {m[1]} revenue to be materially better than {m[2]}, but did not provide numerical revenue guidance.","management_outlook"))
            for quote,claim,category in candidates:
                ids=[];parts=quote.split()
                for c in evidence:
                    if c["metadata"].get("page")!=page:continue
                    ctxt=flat(c["text"])
                    if quote in ctxt or any(" ".join(parts[i:i+7]) in ctxt for i in range(max(0,len(parts)-6))):ids.append(c["evidence_id"])
                if ids:
                    items.append(dict(kind="insight",claim=claim,category=category,citations=ids,method="exact_native_prose"))
    return items

def assemble_view(research,snapshot,history,chat):
    info,groups=research._plan_summary(snapshot)
    if not groups:return None
    evidence=[x for b in groups for x in b]
    current={e["chunk_id"]:e for e in evidence}
    try:
        raw=authorized_pdf(research,chat,snapshot)
        native=extract_native(raw,evidence)
        native_extra(raw,evidence,native)
        native_insights=native_commentary(raw,evidence)
    except (KeyError,ValueError,OSError,RuntimeError):
        # Legacy saved report can be read even when original PDF can't be opened.
        native_insights=[]
        native={"rows":[],"periods":[],"business":[],"notices":["Original PDF could not be reopened; existing verified evidence retained."],
                "context":{"india":False,"quarter":None,"transcript":False},"congratulations":None}
    reuse_verified_actuals(history,snapshot,evidence,native)
    archived=[];summary_claims=[];summary_meta=None;best=None;seen=set();report_missing=[];selected_summary=False
    pkg=snapshot["package_sha256"]
    for _,turn in reversed(history):
        resp=turn.get("response") or {}
        if turn.get("status") not in {"complete","partial"}:continue
        if (resp.get("document_research") or {}).get("package_sha256")!=pkg:continue
        lookup=archive_index(resp,current)
        if not lookup:continue
        if turn.get("intent")=="document_summary" and best is None and cache_valid(resp,snapshot):
            # Reuse the best existing model-verified structured report, remapped to today's evidence IDs.
            best=deepcopy(resp)
        presented=resp.get("verified_presentation") or {}
        verified=resp.get("verification_status")=="synthesis_claims_verified"
        claims=(resp.get("answer") or {}).get("claims",[]) if verified else (presented.get("claims",[]) if presented.get("verification_status")=="synthesis_claims_verified" else [])
        candidate_summary=turn.get("intent")=="document_summary" and verified and not selected_summary
        structured=resp.get("research_report") or {}
        actual_text={flat(x.get("claim","")).casefold() for x in structured.get("comparisons",[])+structured.get("periods",[])}
        for c in claims:
            ids=remap_ids(c.get("citations"),lookup)
            text=c.get("claim")
            if not ids or not isinstance(text,str) or not text.strip():continue
            item={"claim":text,"citations":ids,"category":c.get("category","other")}
            if candidate_summary and flat(text).casefold() not in actual_text and item not in summary_claims:summary_claims.append(item)
            key=flat(text).casefold()
            if key not in seen:archived.append(item);seen.add(key)
        if candidate_summary and (summary_claims or best):
            selected_summary=True
            summary_meta=deepcopy(resp.get("summary_coverage") or {})
            report_missing.extend((resp.get("answer") or {}).get("missing") or [])
    if best:
        mapping=archive_index(best,current)
        old=best["research_report"]
        # Preserve only independently verified, same-package report rows.
        for r in old.get("comparisons",[]):
            ids=remap_ids(r.get("citations"),mapping)
            if ids:native["rows"].append(dict(r,citations=ids))
        for r in old.get("periods",[]):
            ids=remap_ids(r.get("citations"),mapping)
            if ids:native["periods"].append(dict(r,citations=ids))
        for r in old.get("insights",[]):
            ids=remap_ids(r.get("citations"),mapping)
            if ids:
                item=dict(r,citations=ids)
                if not any(flat(x["claim"]).casefold()==flat(item["claim"]).casefold() for x in summary_claims):summary_claims.append(item)
    if any("labels a PAT figure H2 within the H1 review" in n for n in native["notices"]):
        native["rows"]=[r for r in native["rows"] if not (r["metric"] in {"pat","pat_margin"} and r["current_period"].startswith("H1"))]
    report=derive_report([],snapshot,native)
    # Preserve verified narrative without pretending it was freshly verified.
    insights=report["insights"]
    insights.extend(native_insights)
    # Prefer richer, verified report sections rather than repeating numeric native rows.
    existing={flat(i["claim"]).casefold() for i in insights}
    for x in summary_claims:
        if flat(x["claim"]).casefold() not in existing:
            insights.append(dict(x,kind="insight"));existing.add(flat(x["claim"]).casefold())
    if best:
        old=best["research_report"];mapping=archive_index(best,current)
        sent=deepcopy(old.get("sentiment") or {})
        ids=remap_ids(sent.get("citations"),mapping)
        if ids:
            sent["citations"]=ids
            sent["reasons"]=[dict(r,citations=remap_ids(r.get("citations"),mapping)) for r in sent.get("reasons",[]) if remap_ids(r.get("citations"),mapping)]
            report["sentiment"]=sent
    report["highlights"]=[]
    for cat in ("financial_performance","management_outlook","orders_and_demand","growth_and_investment","risks_and_uncertainties"):
        item=next((x for x in insights if x.get("category")==cat),None)
        if item:report["highlights"].append(item)
    if not report["highlights"]:report["highlights"]=report["comparisons"][:5]
    return dict(evidence=evidence,native=native,report=report,archived=archived,summary_meta=summary_meta,
                report_missing=list(dict.fromkeys(report_missing+native["notices"])),info=info,has_summary=bool(summary_claims or best))

def cited_response(snapshot,question,evidence,claims,missing=(),verification="source_quotes_matched",**extra):
    ids={e["evidence_id"] for e in evidence}
    accepted=[c for c in claims if isinstance(c.get("claim"),str) and c.get("citations") and set(c["citations"])<=ids]
    cited={i for c in accepted for i in c["citations"]}
    limitations=list(dict.fromkeys(missing))
    status="partial" if accepted and limitations else "sufficient" if accepted else "insufficient"
    return dict(question=question,answer={"status":status,"claims":accepted,"missing":limitations} if accepted else None,
        evidence=[e for e in evidence if e["evidence_id"] in cited],
        final_action="return_partial_answer" if status=="partial" else "return_answer" if accepted else "stop_review_required",
        verification_status=verification if accepted else "review_required",llm_tokens=0,embedding_tokens=0,
        provider_attempts=0,unknown_usage_attempts=0,cache={},
        document_research={"package_sha256":snapshot["package_sha256"],"source":snapshot["document"]["source"],"native_text_only":True,
        "global_activation_authorized":False,"financial_facts_authorized":False},**extra)

def format_report(snapshot,q,view):
    report=view["report"]
    claims=[{"claim":x["claim"],"category":x["category"],"citations":x["citations"]} for x in report["comparisons"]+report["insights"]+report["periods"]]
    limits=list(view["report_missing"])
    if not view["has_summary"]:limits.append("Only native-text facts are available; a full semantic report has not been verified.")
    if report.get("conflicting_comparisons"):limits.append("Conflicting financial values were withheld.")
    if snapshot.get("unreadable_text_pages"):limits.append("Some PDF pages do not have readable text.")
    if not report["comparisons"]:limits.append("No comparable financial actuals were verified.")
    if report["sentiment"]["label"]=="Not assessed":limits.append("Management tone has not been independently classified.")
    coverage=dict(view["summary_meta"] or view["info"])
    coverage["report_cache_hit"]=view["has_summary"];coverage["released_claims"]=len(claims)
    return cited_response(snapshot,q,view["evidence"],claims,limits,
        "synthesis_claims_verified" if view["has_summary"] else "source_quotes_matched",
        research_report=report,summary_coverage=coverage,package_cache_hit=view["has_summary"])

def financial_answer(snapshot,q,view,frame):
    if not view:return None
    rows=view["report"]["comparisons"]
    # A known contradictory period is not an invitation to guess.
    if frame["metric"] in {"pat","pat_margin"} and frame["period"].startswith("H1") and any("labels a PAT figure H2 within the H1 review" in n for n in view["native"]["notices"]):
        matches=[e for e in view["evidence"] if re.search(r"profit after tax was\s+"+MONEY+r"\s+for H2",flat(e["text"]),re.I)]
        if matches:
            return cited_response(snapshot,q,view["evidence"],[{"claim":"The transcript labels the PAT figure as H2 within its H1 financial review. The H1 PAT cannot be confirmed from this source; the reporting period should be verified against the results filing.","citations":[e["evidence_id"] for e in matches],"category":"financial_performance"}],["The source contains an ambiguous reporting-period label."],financial_frame=frame)
    claim=answer_financial(frame,rows,view["report"].get("india_fiscal_calendar"))
    if not claim:return None
    extra={"financial_frame":frame}
    if frame["operation"]=="growth":
        matches=[r for r in rows if r["metric"]==frame["metric"] and r["current_period"]==frame["period"] and r.get("prior_value") is not None and Decimal(r["prior_value"])>0 and r["unit"]!="%" and (not frame.get("basis") or frame["basis"]==r["basis"]) and r.get("change_method")=="calculated"]
        if len(matches)==1:
            r=matches[0]
            rate=((Decimal(r["current_value"])-Decimal(r["prior_value"]))/Decimal(r["prior_value"])*100).quantize(Decimal(".01"),rounding=ROUND_HALF_UP)
            extra["document_calculation"]={"status":"calculated","metric":frame["metric"],"operation":"year_on_year_growth","current_period":r["current_period"],"previous_period":r["prior_period"],"current_value":r["current_value"],"previous_value":r["prior_value"],"unit":r["unit"],"growth_percent":str(rate),"citations":r["citations"],"method":"deterministic_calculation","financial_facts_authorized":False}
    return cited_response(snapshot,q,view["evidence"],[claim],[],**extra)

def comparison_answer(snapshot,q,view,plan):
    if not view:return None
    periods=[]
    year=(view["native"]["context"].get("quarter") or (None,None))[1]
    explicit={int(y)+(2000 if len(y)==2 else 0) for _,y in plan["periods"] if y}
    if len(explicit)==1:year=next(iter(explicit))
    for p,y in plan["periods"]:
        if y:yr=int(y)+(2000 if len(y)==2 else 0)
        elif year:yr=year
        else:return None
        label=f"{p.upper()} FY{yr%100:02d}"
        if label not in periods:periods.append(label)
    if len(periods)!=2:return None
    rows=view["report"]["comparisons"]
    selected_metrics=["revenue","gross_profit","gross_margin","ebitda","ebitda_margin","pat","pat_margin"]
    filters=[m for m,p in (("revenue",r"\brevenue\b|\bsales\b"),("ebitda",r"\bebitda\b"),("pat",r"\bpat\b|\bprofit after tax\b"),("gross_margin",r"\bgross margin\b")) if re.search(p,q,re.I)]
    if filters:selected_metrics=filters
    basis_filter=next((b for b in ("consolidated","standalone") if re.search(r"\b"+b+r"\b",q,re.I)),None)
    table=[];claims=[];limits=[]
    for metric in selected_metrics:
        for basis,u in sorted({(r["basis"],r["unit"]) for r in rows if r["metric"]==metric and r["current_period"] in periods and (basis_filter is None or r["basis"]==basis_filter)}):
            cells=[]
            for period in periods:
                rr=[r for r in rows if r["metric"]==metric and r["basis"]==basis and r["unit"]==u and r["current_period"]==period]
                if len(rr)==1:
                    r=rr[0];cells.append(dict(value=r["current_value"],citations=r["citations"],method="reported"))
                else:
                    # Derive Q1 from the same management-review H1 and Q2 amounts
                    # only when both operands are exact native facts from overlapping evidence.
                    if period.startswith("Q1") and u!="%" and metric in {"revenue","ebitda","gross_profit","pat"}:
                        h=[r for r in view["native"]["rows"] if r["metric"]==metric and r["current_period"]=="H1"+period[2:] and r["basis"]==basis and r["unit"]==u and r["method"]=="exact_native_prose"]
                        q2=[r for r in view["native"]["rows"] if r["metric"]==metric and r["current_period"]=="Q2"+period[2:] and r["basis"]==basis and r["unit"]==u and r["method"]=="exact_native_prose"]
                        hvalues={Decimal(r["current_value"]) for r in h};qvalues={Decimal(r["current_value"]) for r in q2}
                        hc=list(dict.fromkeys(i for r in h for i in r["citations"]));qc=list(dict.fromkeys(i for r in q2 for i in r["citations"]))
                        if len(hvalues)==len(qvalues)==1 and set(hc)&set(qc) and not (metric=="pat" and view["native"]["notices"]):
                            v=next(iter(hvalues))-next(iter(qvalues))
                            cells.append(dict(value=str(v),citations=list(dict.fromkeys(hc+qc)),method="calculated: H1 minus Q2"))
                            continue
                    cells.append(dict(value=None,citations=[],method="unavailable"))
            if not any(c["value"] is not None for c in cells):continue
            ids=list(dict.fromkeys(i for c in cells for i in c["citations"]))
            table.append({"metric":metric,"basis":basis,"unit":u,"cells":cells,"citations":ids})
            claims.append({"claim":metric.replace("_"," ").upper()+": "+"; ".join(p+" — "+(c["value"]+" "+u+(" (calculated)" if c["method"].startswith("calculated") else "") if c["value"] is not None else "not verified") for p,c in zip(periods,cells)),"citations":ids,"category":"financial_performance"})
            if any(c["value"] is None for c in cells):limits.append("Some period-specific values are not reported or could not be verified; they are not treated as zero.")
    if not table:return None
    if basis_filter is None and any(r["basis"]=="unspecified" for r in table):limits.append("Accounting basis is unspecified for some figures.")
    return cited_response(snapshot,q,view["evidence"],claims,limits,financial_comparison={"periods":periods,"rows":table,"method":"document_reported_or_deterministic"})

def simple_business(view,overview):
    rows=view["native"].get("business",[])
    primary=[x for x in rows if x.get("kind")==("overview" if overview else "segments")]
    if overview:primary+= [x for x in rows if x.get("kind")=="segments"]
    if not primary:return []
    out=[]
    for row in primary[:4]:
        t=row["claim"]
        # Conservative grammatical transformations, no new business facts.
        t=re.sub(r"^we design and build\b","The company designs and builds",t,flags=re.I)
        t=re.sub(r"^we manufacture\b","The company manufactures",t,flags=re.I)
        t=re.sub(r"\bso all our capital goes into\b","so it invests its capital in",t,flags=re.I)
        t=re.sub(r"^we report our business in two lines,\s*(?:our\s+)?","The company reports two business lines: ",t,flags=re.I)
        out.append({"claim":t,"citations":row["citations"],"category":"business_and_segments"})
    return out

def topic_candidates(view,plan,q):
    topic=plan["topic"];text=flat(q).lower();count=plan.get("requested_count")
    if topic=="business":return simple_business(view,plan.get("overview",False))
    archive=view["archived"]+view["report"].get("insights",[])
    selected=[];seen=set()
    for x in archive:
        claim=flat(x["claim"]);lc=claim.lower();cat=x.get("category")
        if topic=="orders":
            if not re.search(r"\border book\b|\borderbook\b",lc):continue
            if re.search(r"\b(?:include|negotiation|separate|pending)\b",text) and not (re.search(r"negotiat",lc) and re.search(r"separat|not included|not part|not in the order book",lc)):continue
            if not re.search(r"\b(?:INR|Rs\.?|₹)\s*\d",claim,re.I):continue
        elif topic=="gross_margin":
            if not re.search(r"\bgross margin",lc):continue
            if re.search(r"\bwhy\b|reason|declin|fall",text) and not re.search(r"\b(?:due to|attributed|because|driven by)\b",lc):continue
        elif topic=="outlook":
            if "guidance" in text:
                if not re.search(r"\b(?:did not|not giving|not provide|declined|no numerical|not give)\b[^.]{0,100}\bguidance\b",lc):continue
            elif not (cat=="management_outlook" and re.search(r"\b(?:expect|expects|expected|likely|outlook|target)\b",lc)):continue
            if re.search(r"\bh2\b",text) and not re.search(r"\bh2\b|second half",lc):continue
        elif topic=="risk":
            if cat!="risks_and_uncertainties":continue
        elif topic=="growth":
            if cat not in CATEGORIES["growth"] or not re.search(r"\b(?:growth|expand|expansion|demand|higher|increase|opportunities|pipeline|investment|capacity|orders?)\b",lc):continue
        elif topic=="highlights":
            if cat not in {"financial_performance","margins_and_cash_flow","orders_and_demand","management_outlook","growth_and_investment","risks_and_uncertainties"}:continue
            if cat in {c.get("category") for c in selected}:continue
        elif cat not in CATEGORIES.get(topic,set()):continue
        key=re.sub(r"[^a-z0-9]+"," ",lc)
        words=set(key.split())
        if key in seen or any(len(words&prior)/max(1,len(words|prior))>.76 for prior in [set(k.split()) for k in seen]):continue
        seen.add(key);selected.append({"claim":claim,"citations":x["citations"],"category":cat or "other","method":x.get("method","verified_archive")})
        if len(selected)>=(count or (1 if topic in {"orders","gross_margin","outlook"} else 3)):break
    return selected

def status_for(response):
    return {"return_answer":"complete","return_partial_answer":"partial","clarification_response":"clarification","execution_failed":"failed"}.get(response.get("final_action"),"unavailable")

def fetch_direct(research,chat,pkg,question,company):
    # Leave the old research service intact, including its Qdrant scope wrapper.
    return timed_call("document_research_total",research.research,chat,pkg,
        question+"\nAnswer only from the active uploaded document for "+str(company or "this company")+". Do not assume facts about another company. Distinguish reported results, estimates, and missing evidence.",summarize=False,k=8)

def enforce_count(response,n):
    if not n:return response
    r=deepcopy(response)
    answer=r.get("answer") or {}
    shown=r.get("verified_presentation") or {}
    claims=shown.get("claims") if shown.get("verification_status")=="synthesis_claims_verified" else answer.get("claims")
    if not isinstance(claims,list) or not claims:return r
    trimmed=[];seen=set()
    for x in claims:
        t=flat(x.get("claim","")).casefold()
        if t and t not in seen:trimmed.append(x);seen.add(t)
        if len(trimmed)>=n:break
    if shown.get("verification_status")=="synthesis_claims_verified":shown["claims"]=trimmed;r["verified_presentation"]=shown
    else:answer["claims"]=trimmed
    if len(trimmed)<n:
        answer.setdefault("missing",[]).append(f"Only {len(trimmed)} distinct supported items were found; {n} were requested.")
        answer["status"]="partial";r["final_action"]="return_partial_answer"
    return r

def execute(research,store,chat,pkg,question,plan,view,snapshot,allow_provider=True):
    action=plan["action"];q=plan.get("question",question);company=snapshot["document"].get("company")
    if action=="summary":
        if view and view["has_summary"] and not re.match(r"^(?:regenerate|refresh|rebuild)\b",question,re.I):
            return format_report(snapshot,q,view)
        if allow_provider:
            from app.research_quality_summary_v1 import direct_report
            result=timed_call("document_research_total",direct_report,research,store,chat,pkg,q)
            if result.get("research_report"):
                # Keep model accounting, enrich this report with additional exact native
                # financial rows and don't trigger a second model call.
                synthetic=list(store.load(chat)["history"])+[(q,{"status":status_for(result),"intent":"document_summary","response":result})]
                enriched=assemble_view(research,snapshot,synthetic,chat)
                if enriched and (enriched["has_summary"] or not result.get("answer")):
                    fresh=format_report(snapshot,q,enriched)
                    for key in ("llm_tokens","embedding_tokens","provider_attempts","unknown_usage_attempts","cache"):fresh[key]=result.get(key,fresh[key])
                    fresh["package_cache_hit"]=False
                    return fresh
                return result
            # Preserve actual model accounting if a usable native fallback exists.
            if view and view["report"]["comparisons"]:
                fallback=format_report(snapshot,q,view)
                for key in ("llm_tokens","embedding_tokens","provider_attempts","unknown_usage_attempts","cache"):fallback[key]=result.get(key,fallback[key])
                fallback["answer"]["missing"].append("New semantic report could not be verified; previously supported facts are shown.")
                fallback["answer"]["status"]="partial";fallback["final_action"]="return_partial_answer"
                return fallback
            return result
        if view:return format_report(snapshot,q,view)
    elif action=="financial":
        result=financial_answer(snapshot,q,view,plan["frame"])
        if result:return result
    elif action=="table":
        result=comparison_answer(snapshot,q,view,plan)
        if result:return result
    elif action=="topic" and view:
        items=topic_candidates(view,plan,question)
        n=plan.get("requested_count")
        if items and (not n or len(items)>=n or not allow_provider):
            missing=[f"Only {len(items)} distinct supported items were found; {n} were requested."] if n and len(items)<n else []
            return cited_response(snapshot,q,view["evidence"],items,missing,
                "source_quotes_matched" if plan["topic"]=="business" or all(x.get("method")=="exact_native_prose" for x in items) else "synthesis_claims_verified",
                quality_context={"topic":plan["topic"]})
    if not allow_provider:
        return {"answer":None,"evidence":[],"final_action":"stop_review_required","message":"Further grounded retrieval is required.","provider_attempts":0}
    # Try the existing verified research service once. No old intent classifier.
    direct=fetch_direct(research,chat,pkg,q,company)
    if direct.get("final_action")=="execution_failed":
        # Keep previously verified topical evidence instead of losing the answer.
        if action=="topic" and view:
            items=topic_candidates(view,plan,question)
            if items:
                missing=["Additional evidence retrieval did not complete. Only previously supported items are shown."]
                if plan.get("requested_count") and len(items)<plan["requested_count"]:missing.append(f"Only {len(items)} distinct supported items were found.")
                fallback=cited_response(snapshot,q,view["evidence"],items,missing,"synthesis_claims_verified",quality_context={"topic":plan["topic"]})
                for key in ("llm_tokens","embedding_tokens","provider_attempts","unknown_usage_attempts","cache"):fallback[key]=direct.get(key,fallback[key])
                return fallback
    if action=="financial" and status_for(direct) in {"complete","partial"}:
        direct["financial_frame"]=plan["frame"]
        if plan["frame"]["metric"]=="revenue" and plan["frame"]["operation"]=="growth":
            from app.financial.document_calculation_v2 import calculate_document_revenue_growth
            direct["document_calculation"]=calculate_document_revenue_growth(q,direct)
    if action=="topic":direct["quality_context"]={"topic":plan["topic"]}
    return enforce_count(direct,plan.get("requested_count"))

def bind_quality(api):
    """Replace only the active document-question callable; keep ASGI and leases."""
    research=api.state.document_research_service
    store=api.state.research_store
    registry=api.state.sessions
    routes=[r for r in api.routes if getattr(r,"path",None)=="/documents/ask" and "POST" in (getattr(r,"methods",None) or ())]
    if len(routes)!=1:raise RuntimeError("Document question route contract not unique")
    route=routes[0]
    old_endpoint,old_call=route.endpoint,route.dependant.call
    usage={"known_llm_tokens":0,"provider_attempts":0,"unknown_usage_attempts":0,"retries_used":0}
    @wraps(old_call)
    def ask(body,x_session_id):
        with registry.lease(x_session_id) as session:
            try:
                saved=store.load(x_session_id)
                if not any(d.get("package_sha256")==body.package_sha256 and d.get("research_ready") is True for d in saved["documents"]):raise KeyError()
                snapshot=research.evidence.load(x_session_id,body.package_sha256)
            except (KeyError,ValueError):
                raise HTTPException(404,"Session document unavailable") from None
            if snapshot["status"]!="text_evidence_ready":
                return {"status":"clarification","message":"This document is not readable yet.","response":None,"orchestration":dict(usage)}
            question=body.question.strip();company=snapshot["document"].get("company")
            plan=route_question(question,saved["history"],body.package_sha256,company,body.summarize)
            if plan["action"]=="message":
                return {"status":plan["status"],"message":plan["message"],"response":None,"orchestration":dict(usage)}
            session._clear_active()
            try:
                # Source-specific page requests go straight to page-scoped retrieval.
                view=assemble_view(research,snapshot,saved["history"],x_session_id) if plan["action"]!="retrieve" else None
                result=execute(research,store,x_session_id,body.package_sha256,question,plan,view,snapshot)
            except Exception:
                LOG.exception("Document research-quality dispatch failed")
                # Preserve telemetry via the existing middleware; do not retry an uncertain paid request.
                return {"status":"failed","intent":"document_research","message":"The research request could not complete. Your document remains saved; check the server log for the exact failure.","response":None,"orchestration":dict(usage)}
            status=status_for(result);summary=plan["action"]=="summary"
            if status in {"complete","partial"}:
                session._document_last={"package":body.package_sha256,"question":plan.get("question",question),"summarize":summary}
            return {"status":status,"intent":"document_summary" if summary else "document_research",
                    "resolved_question":plan.get("question",question),"companies":[company],"response":result,"orchestration":dict(usage)}
    route.endpoint=route.dependant.call=ask
    def rollback():
        route.endpoint,route.dependant.call=old_endpoint,old_call
    return rollback
