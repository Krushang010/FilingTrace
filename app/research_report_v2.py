"""Add actual-only metrics without weakening existing quote verification."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from app import research_report as v1
from app.report_native_facts import fiscal_key, period_label
from app.storage.frozen_data import evidence_hash

VERSION="financial_report_v2"
MAP_PROMPT=v1.MAP_PROMPT+"""
Important revision: actual financial figures and reported YoY growth are mandatory
when available, even if no comparable prior absolute figure is disclosed.
For actuals use:
{"kind":"actual","category":"financial_performance","claim":"Reported actual using original units and period wording",
"evidence_id":"E1","quote":"exact source excerpt","metric":"revenue","current_period":"Q1 FY27",
"period_kind":"quarter","current_value":"100","prior_value":null,"prior_period":null,
"reported_growth":"38","unit":"INR crore","basis":"unspecified"}
The numbers above are examples only. prior_value and reported_growth may be null.
For growth, use only explicitly reported YoY percentages; do not infer prior
amount from rounded growth. Include EBITDA, PAT, margins, revenue as distinct
items. Prioritize current results ahead of auditor boilerplate. Cover explicit
management risks, business overview and segments, and watchpoints from evidence.
Use actual rather than comparison when the prior period is described relatively
(e.g. corresponding quarter last year). Preserve conflicts in source wording.
"""
VERIFY_PROMPT=v1.VERIFY_PROMPT+"""
For actual items the current amount, metric, unit, reporting period and basis
must be supported. A null prior amount or growth is allowed. If reported_growth
is non-null it must be the stated YoY growth for that exact metric and period,
not QoQ or guidance. If prior_value is non-null the quote must explicitly
associate it with the corresponding prior-year period. Fiscal labels may be
equivalent to expanded wording, but not guessed. A quoted H2 is not H1.
"""
def validate_items(raw,batch):
    if not isinstance(raw,dict) or raw.get("status") not in {"sufficient","partial","insufficient"} or not isinstance(raw.get("items"),list):
        return [],1,False
    if raw["status"]=="insufficient": return [],len(raw["items"]),False
    lookup={x["evidence_id"]:x for x in batch}; out=[]; bad=max(0,len(raw["items"])-8)
    for item in raw["items"][:8]:
        if not isinstance(item,dict) or item.get("kind")!="actual":
            rows,n,_=v1.validate_items({"status":"sufficient","items":[item]},batch);out.extend(rows);bad+=n;continue
        try:
            eid=item["evidence_id"]; quote=v1.normalize_text(item["quote"]); claim=item["claim"].strip()
            if eid not in lookup or not 15<=len(quote)<=1400 or not 10<=len(claim)<=700: raise ValueError()
            if quote not in v1.normalize_text(lookup[eid]["text"]): raise ValueError()
            if not v1.number_set(claim).issubset(v1.number_set(quote)): raise ValueError()
            metric,u,basis=item["metric"],item["unit"],item["basis"]
            pk,cp=item["period_kind"],item["current_period"]
            if metric not in v1.METRICS or u not in v1.UNITS or basis not in {"consolidated","standalone","unspecified"}: raise ValueError()
            if metric.endswith("_margin") != (u=="%"): raise ValueError()
            if pk not in {"quarter","half_year","year","other"} or not isinstance(cp,str) or not 2<=len(cp)<=100: raise ValueError()
            vals={}
            for name in ("current_value","prior_value","reported_growth"):
                val=item.get(name)
                if val is None and name!="current_value": vals[name]=None;continue
                d=v1.dec(val)
                if not v1.present(d,quote): raise ValueError()
                vals[name]=str(d)
            if vals["reported_growth"] is not None and "%" not in quote: raise ValueError()
            pp=item.get("prior_period")
            if vals["prior_value"] is not None and (not isinstance(pp,str) or not pp.strip() or pp==cp): raise ValueError()
            if pp is not None and (not isinstance(pp,str) or len(pp)>100): raise ValueError()
            out.append(dict(kind="actual",category="financial_performance",evidence_id=eid,quote=quote,claim=claim,
                            metric=metric,unit=u,basis=basis,period_kind=pk,current_period=cp,prior_period=pp,**vals))
        except (KeyError,ValueError,TypeError,AttributeError,ArithmeticError): bad+=1
    return out,bad,raw["status"]=="sufficient" and bad==0

def verified_items(gateway,candidates):
    if not candidates:return [],0
    items=[dict(x,id=i) for i,x in enumerate(candidates,1)]
    response,_=gateway.call_json(VERIFY_PROMPT,{"items":items},stage="financial_report_verification")
    r=response.get("results") if isinstance(response,dict) else None
    if not isinstance(r,list) or len(r)!=len(items) or any(not isinstance(x,dict) or type(x.get("id")) is not int or type(x.get("supported")) is not bool for x in r): raise ValueError("Invalid report verification")
    verdict={x["id"]:x["supported"] for x in r}
    if set(verdict)!=set(range(1,len(items)+1)):raise ValueError("Verification identity mismatch")
    return [x for i,x in enumerate(candidates,1) if verdict[i]],sum(not x for x in verdict.values())

def derive_report(items,snapshot,native):
    legacy=v1.derive_report([x for x in items if x["kind"]!="actual"],snapshot,native.get("congratulations"))
    legacy["version"]=VERSION
    india=native["context"]["india"]
    legacy["india_fiscal_calendar"]=india
    rows=list(native["rows"])
    for x in items:
        if x["kind"] not in {"actual","comparison"}:continue
        y={k:v for k,v in x.items() if k not in {"evidence_id","quote"}}
        y.update(citations=[x["evidence_id"]],method="model_verified",reported_growth=x.get("reported_growth"))
        rows.append(y)
    groups=defaultdict(list)
    for x in rows:
        k=fiscal_key(x["current_period"],x["period_kind"],india)
        # Canonicalize only recognized fiscal or explicit date labels.
        if k[0]!="literal": x=dict(x,current_period=period_label(k))
        x.setdefault("prior_value",None);x.setdefault("reported_growth",None);x.setdefault("prior_period",None)
        if x["prior_period"]:
            pp=fiscal_key(x["prior_period"],x["period_kind"],india)
            if pp[0]!="literal": x=dict(x,prior_period=period_label(pp))
        groups[(x["metric"],k,x["basis"],x["unit"])].append(x)
    clean=[]; conflicts=0
    for group in groups.values():
        current={Decimal(x["current_value"]) for x in group}
        prior={Decimal(x["prior_value"]) for x in group if x["prior_value"] is not None}
        growth={Decimal(x["reported_growth"]) for x in group if x["reported_growth"] is not None}
        pp={x["prior_period"] for x in group if x["prior_value"] is not None}
        if len(current)>1 or len(prior)>1 or len(growth)>1 or len(pp)>1:
            conflicts+=1;continue
        row=max(group,key=lambda x:(x["prior_value"] is not None,x["reported_growth"] is not None,x["method"]=="model_verified")).copy()
        row.pop("quote",None)
        p=next(iter(prior),None);g=next(iter(growth),None);c=next(iter(current))
        row.update(current_value=str(c),prior_value=str(p) if p is not None else None,
                   reported_growth=str(g) if g is not None else None,prior_period=next(iter(pp),row.get("prior_period")),
                   citations=list(dict.fromkeys(e for x in group for e in x["citations"])))
        change=None;change_method=None
        if p is not None and row["unit"]=="%": change=f"{c-p:+.2f} pp"; change_method="calculated"
        elif g is not None:change=f"{g:+}%";change_method="reported"
        elif p is not None and p>0:change=f"{((c-p)/p*100).quantize(Decimal('.01'),rounding=ROUND_HALF_UP):+}%";change_method="calculated"
        row.update(change=change,change_method=change_method)
        # Re-create claim from reconciled values; never infer prior amount.
        lbl=row["metric"].replace("_"," ").upper()
        row["claim"]=f"{lbl} ({row['current_period']}): {row['current_value']} {row['unit']}"
        if p is not None:row["claim"]+=f"; prior-year: {p} {row['unit']}"
        if change:row["claim"]+=f"; {change} ({change_method})"
        clean.append(row)
    quality=[]
    buckets=defaultdict(dict)
    for x in clean:
        if x["metric"] not in v1.QUALITY_METRICS:continue
        p,c=x["prior_value"],Decimal(x["current_value"])
        g=x["reported_growth"]
        sign=(Decimal(g)>0)-(Decimal(g)<0) if g is not None else (c>Decimal(p))-(c<Decimal(p)) if p is not None else None
        if sign is None:continue
        key=(x["current_period"],x["basis"],x["period_kind"])
        buckets[key].setdefault(x["metric"],[]).append((sign,x))
    for (period,basis,kind),metrics in buckets.items():
        eligible={m:xs for m,xs in metrics.items() if len({s for s,_ in xs})==1}
        if len(eligible)<2:continue
        signs=[xs[0][0] for xs in eligible.values()]
        label="Improved" if min(signs)>=0 and max(signs)>0 else "Weakened" if max(signs)<=0 and min(signs)<0 else "Unchanged" if not any(signs) else "Mixed"
        quality.append(dict(period=period,basis=basis,period_kind=kind,label=label,metrics=list(eligible),
                            citations=list(dict.fromkeys(e for xs in eligible.values() for _,x in xs for e in x["citations"]))))
    legacy["comparisons"]=clean;legacy["quality"]=quality;legacy["conflicting_comparisons"]=conflicts
    periods=[*native["periods"],*legacy["periods"]];unique={}
    for x in periods:
        k=(x["period_kind"],fiscal_key(x["period_label"],x["period_kind"],india))
        if k not in unique:unique[k]=x.copy()
        else:unique[k]["citations"]=list(dict.fromkeys(unique[k]["citations"]+x["citations"]))
    legacy["periods"]=[{k:v for k,v in x.items() if k!="quote"} for x in unique.values()]
    insights=legacy["insights"]
    # Add exact business statements only if no verified model business section exists.
    if not any(x["category"]=="business_and_segments" for x in insights):
        insights.extend(native["business"][:3])
    legacy["sentiment"]["reasons"]=[x for x in insights if x.get("speaker")=="management" and x.get("outlook") in {"positive","cautious"}]
    # Start with actual results, then material differentiators.
    legacy["highlights"]=(clean[:3]+legacy["highlights"])[:5]
    return legacy

def cache_valid(response,snapshot):
    report=response.get("research_report") or {}
    if report.get("version")!=VERSION or report.get("source_sha256")!=snapshot["document"]["source_sha256"] or report.get("package_sha256")!=snapshot["package_sha256"]:return False
    if response.get("verification_status")!="synthesis_claims_verified":return False
    current={x["chunk_id"]:x for x in snapshot["chunks"]}
    ev=response.get("evidence") or []
    return bool(ev) and all(x.get("chunk_id") in current and evidence_hash(x)==evidence_hash(current[x["chunk_id"]]) for x in ev)

def reuse_verified_actuals(history,snapshot,evidence,native):
    """Recover explicitly comparable amounts from previously verified synthesis.
    Match the exact same package and immutable evidence identities; no raw model output.
    """
    import re
    current={x.get("chunk_id"):x for x in evidence}
    for _,turn in history:
        response=turn.get("response") or {}
        if response.get("verification_status")!="synthesis_claims_verified" or turn.get("status") not in {"complete","partial"}:continue
        if (response.get("document_research") or {}).get("package_sha256")!=snapshot["package_sha256"]:continue
        lookup={}
        for e in response.get("evidence",[]):
            c=current.get(e.get("chunk_id"))
            if c and evidence_hash(e)==evidence_hash(c):lookup[e["evidence_id"]]=c
        for item in (response.get("answer") or {}).get("claims",[]):
            ids=item.get("citations") or []
            if not ids or not all(i in lookup for i in ids):continue
            s=item.get("claim","")
            m=re.search(r"\b(consolidated|standalone)\s+(revenue from operations|profit after tax|EBITDA|PAT)\s+(?:for the\s+)?(six months|quarter) ended\s+(.+?)\s+was\s+(?:Rs\.?|INR)\s*([\d,.]+)\s+(million|crores?|lakh[s]?),\s*compared with\s+(?:Rs\.?|INR)\s*([\d,.]+)\s+(million|crores?|lakh[s]?)\s+for the corresponding (?:prior-year|previous-year|prior year|previous year) period",s,re.I)
            if not m or m[6].casefold()!=m[8].casefold():continue
            pk="half_year" if m[3].lower()=="six months" else "quarter"
            key=fiscal_key(m[4],pk,native["context"]["india"])
            if key[0]=="literal":continue
            metric={"revenue from operations":"revenue","profit after tax":"pat","pat":"pat","ebitda":"ebitda"}[m[2].lower()]
            c,p=Decimal(m[5].replace(",","")),Decimal(m[7].replace(",",""))
            source=" ".join(lookup[i]["text"] for i in ids)
            if not v1.present(c,source) or not v1.present(p,source):continue
            u="INR million" if m[6].lower()=="million" else "INR crore" if m[6].lower().startswith("cr") else "INR lakh"
            native["rows"].append(dict(kind="actual",category="financial_performance",metric=metric,basis=m[1].lower(),period_kind=pk,current_period=period_label(key),prior_period=period_label((key[0],key[1]-1)),current_value=str(c),prior_value=str(p),reported_growth=None,unit=u,citations=list(dict.fromkeys(lookup[i]["evidence_id"] for i in ids)),claim=s,method="previous_verified_synthesis"))
    return native
