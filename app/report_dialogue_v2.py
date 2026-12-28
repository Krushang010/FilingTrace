"""Bounded document-specific conversation and read-only history naming."""
import re
from copy import deepcopy
from decimal import Decimal
from app.report_native_facts import fiscal_key,period_label
from app.report_conversation import conversation_message as _conversation

def conversation_message(q):
    return _conversation(q)

def company_key(x):
    return " ".join(re.sub(r"[^a-z0-9 ]"," ",str(x or "").casefold()).split()).removesuffix(" limited").removesuffix(" ltd")

def title_for(documents,old):
    names=[]
    for d in documents:
        meta=d.get("identified_metadata") or {}
        name=meta.get("company") or d.get("company")
        if isinstance(name,str) and 2<len(name)<=130 and not name.lower().endswith(".pdf"):
            if company_key(name) not in {company_key(n) for n in names}:names.append(name)
    if names:
        label=names[0]
        if len(names)>1:label+=f" + {len(names)-1} compan"+("y" if len(names)==2 else "ies")
        return label[:85]
    return "Financial document" if str(old).lower().endswith(".pdf") else old

def question_plan(question,history,package,company):
    q=" ".join(question.strip().rstrip("?! .").casefold().split())
    if conversation_message(question) is not None:return {"action":"conversation","message":conversation_message(question)}
    if re.search(r"\b(?:web search|browse|latest price|stock price today|live market|current share price|page\s+\d+|pages\s+\d+)\b",q):
        return {"action":"original"}
    if re.fullmatch(r"(?:please )?(?:summari[sz]e|summaries) (?:this|the|attached)(?: pdf| document)?",q):
        return {"action":"summary"}
    if re.search(r"\b(?:key takeaways|most important takeaways|main highlights|key highlights)\b",q):return {"action":"highlights"}
    # Explicit company overview, not a cross-company guess.
    m=re.fullmatch(r"(?:explain (?:to me |me )?(?:the )?what|what does|tell me about)\s+(.+?)(?:\s+do(?:es)?)?",q)
    if m:
        name=company_key(m[1]); known=company_key(company)
        if re.search(r"\b(?:revenue|growth|management|margin|profit|orders?|guidance|outlook|risk|strategy|results|expansion|financial)\b",name):
            return {"action":"original"}
        if name not in {"this company","the company","it","company","this business"} and not (known and (name==known or known.startswith(name+" "))):
            return {"action":"clarify","message":f"The active document is for {company or 'another or unidentified company'}. Select or upload the requested company's PDF."}
        return {"action":"overview"}
    if re.search(r"\b(?:products|business segments|business model|what (?:does|do) (?:it|they) do)\b",q) and not re.search(r"\b(?:revenue|margin|growth|profit|guidance|future|new|launch)\b",q):
        return {"action":"segments"}
    prev=None
    for _,turn in reversed(history):
        resp=turn.get("response") or {}
        scope=(resp.get("document_research") or {}).get("package_sha256")
        if scope and scope!=package:break
        if scope!=package:continue
        if turn.get("status") not in {"complete","partial"}:continue
        if resp.get("financial_frame"):
            prev=resp["financial_frame"];break
        # An intervening successful non-financial turn changes the referent.
        if turn.get("intent")=="document_research":break
    metric_matches=[]
    for label,pattern in [("ebitda_margin",r"\bebitda margin\b"),("pat_margin",r"\bpat margin\b"),("revenue",r"\brevenue\b|\bsales\b"),("ebitda",r"\bebitda\b"),("pat",r"\bpat\b|\bprofit after tax\b|\bnet profit\b"),("gross_profit",r"\bgross profit\b")]:
        if re.search(pattern,q) and not (label in {"ebitda","pat"} and label+"_margin" in metric_matches):metric_matches.append(label)
    explicit=re.findall(r"\b([qh][1-4])\s*fy\s*(20\d{2}|\d{2})\b",q)
    if len(explicit)>1 or len(metric_matches)>1:return {"action":"original"}
    if re.search(r"\b(?:why|forecast|expect|guidance|segment|oncology|domestic|export|order|customer|target|next|outlook|risk)\b",q):
        return {"action":"original"}
    if not re.match(r"^(?:what|how much|how about|and|revenue|ebitda|pat|profit)",q):return {"action":"original"}
    metric=metric_matches[0] if metric_matches else None
    period=period_label(fiscal_key(explicit[0][0]+" FY"+explicit[0][1])) if explicit else None
    op="growth" if re.search(r"\b(?:growth|yoy|year.on.year)\b",q) else "amount"
    basis=next((b for b in ("consolidated","standalone") if b in q),None)
    follow=bool(re.match(r"^(?:what about|how about|and\b|what was it|what is it|how much was it|how much is it|what was the actual|what is the actual)",q))
    if follow and prev:
        metric=metric or prev["metric"];period=period or prev["period"];basis=basis or prev.get("basis")
        if not re.search(r"\b(?:growth|yoy|year.on.year|amount|actual|value)\b",q):
            op=prev["operation"]
        rel=re.search(r"\b(?:previous|prior|last)\s+([hq][1-4])\b",q)
        if rel:
            k=fiscal_key(prev["period"])
            if k[0]=="literal" or k[0]!=rel[1].upper():return {"action":"clarify","message":"Which exact fiscal period do you mean?"}
            period=period_label((k[0],k[1]-1))
        elif re.search(r"\bin\s+20\d{2}\b",q) and not explicit:
            return {"action":"clarify","message":"Which fiscal quarter or half-year do you mean?"}
        elif re.search(r"\b(?:previous|prior|last)\b",q) and not explicit:
            return {"action":"clarify","message":"Which previous reporting period do you mean?"}
    if follow and not prev and not (metric and period):
        # Keep the established context resolver for legacy history; never discard
        # a previously valid older financial frame.
        if any((turn.get("response") or {}).get("document_research",{}).get("package_sha256")==package
               and turn.get("intent")=="document_research" and turn.get("status") in {"complete","partial"}
               for _,turn in history):
            return {"action":"original"}
        return {"action":"clarify","message":"Which financial metric and reporting period would you like to research?"}
    if metric and period:
        frame={"metric":metric,"period":period,"operation":op,"basis":basis}
        return {"action":"financial","frame":frame,"question":f"What was the {(basis+' ') if basis else ''}{metric.replace('_',' ')}{' growth' if op=='growth' else ''} in {period}?"}
    return {"action":"original"}

def answer_financial(frame,rows,india=False):
    matching=[]
    for r in rows:
        if r["metric"]!=frame["metric"]:continue
        if frame.get("basis") and frame["basis"]!=r.get("basis"):continue
        pk=r["period_kind"]
        key=fiscal_key(frame["period"],pk,india)
        if fiscal_key(r["current_period"],pk,india)==key:
            if frame["operation"]=="growth":
                val=r.get("change")
                if not val or "pp" in val:continue
                claim=f"{r['metric'].replace('_',' ').upper()} growth in {frame['period']}: {val} ({r.get('change_method') or 'reported/calculated'})."
            else:
                val=r.get("current_value")
                if val is None:continue
                claim=f"{r['metric'].replace('_',' ').upper()} in {frame['period']}: {val} {r['unit']}."
        elif frame["operation"]=="amount" and r.get("prior_period") and fiscal_key(r["prior_period"],pk,india)==key and r.get("prior_value") is not None:
            val=r["prior_value"]
            claim=f"{r['metric'].replace('_',' ').upper()} in {frame['period']}: {val} {r['unit']}."
        else:continue
        if r.get("basis")=="unspecified":claim+=" Accounting basis not specified in the source passage."
        else:claim+=f" {r['basis'].capitalize()} basis."
        matching.append((claim,r["citations"],r.get("basis")))
    if not matching:return None
    # Multiple values/bases: do not silently choose.
    if len({x[0] for x in matching})!=1:return None
    return {"claim":matching[0][0],"citations":list(dict.fromkeys(e for x in matching for e in x[1])),"category":"financial_performance"}
