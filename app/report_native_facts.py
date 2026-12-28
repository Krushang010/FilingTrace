"""Conservative native-text facts. No model, no invented prior-year operands."""
import re
from decimal import Decimal
from datetime import datetime
from collections import defaultdict
import pymupdf

NUM=r"\d[\d,]*(?:\.\d+)?"
MONEY=rf"(?:INR|Rs\.?|₹)\s*(?P<value>{NUM})\s*(?P<unit>crores?|cr\.?|lakhs?|lacs?|millions?)"
METRIC=r"revenue from operations|revenue|EBITDA|profit after tax|PAT"
LABELS={"revenue from operations":"revenue","revenue":"revenue","ebitda":"ebitda","profit after tax":"pat","pat":"pat"}
def flat(s): return " ".join(s.split())
def amount(m): return str(Decimal(m.group("value").replace(",","")))
def unit(m):
    u=m.group("unit").lower()
    return "INR crore" if u.startswith("cr") else "INR lakh" if u.startswith(("lac","lak")) else "INR million"

def fiscal_key(label,kind=None,india=False):
    t=flat(str(label)).lower().replace(",","")
    m=re.fullmatch(r"([qh][1-4])\s*(?:fy|fiscal year)\s*(20\d{2}|\d{2})",t)
    if m:
        yr=int(m[2]); return (m[1].upper(),yr+2000 if yr<100 else yr)
    q=re.search(r"\bquarter\s*([1-4])\s*,?\s*(?:financial year|fy)\s*(20\d{2}|\d{2})",t)
    if q:
        yr=int(q[2]); return ("Q"+q[1],yr+2000 if yr<100 else yr)
    if india and kind in {"quarter","half_year"}:
        m=re.search(r"(?:\d{1,2}\s+[a-z]+\s+20\d{2}|[a-z]+\s+\d{1,2}\s+20\d{2}|20\d{2}-\d\d-\d\d)",t)
        if m:
            for fmt in ("%d %B %Y","%d %b %Y","%B %d %Y","%b %d %Y","%Y-%m-%d"):
                try: d=datetime.strptime(m[0],fmt)
                except ValueError: continue
                if (d.month,d.day) not in {(3,31),(6,30),(9,30),(12,31)}: break
                y=d.year+(d.month>3)
                if kind=="half_year":
                    if d.month not in (9,3): break
                    return ("H1" if d.month==9 else "H2",y)
                return ("Q"+str({6:1,9:2,12:3,3:4}[d.month]),y)
    return ("literal",t)

def period_label(key): return f"{key[0]} FY{key[1]%100:02d}" if key[0]!="literal" else key[1]
def previous(label):
    key=fiscal_key(label)
    return period_label((key[0],key[1]-1)) if key[0]!="literal" else None

def document_context(pages):
    front=" ".join(pages[:2])
    # Indian fiscal calendar only when the exchange filing establishes jurisdiction.
    india=bool(re.search(r"National Stock Exchange of India|\bBSE Limited\b|\bNSE Scrip",front,re.I))
    transcript=bool(re.search(r"(?:transcript of (?:the )?(?:earnings |conference |con )?call|transcript of (?:the )?earnings conference call|earnings (?:conference )?call|transcript of con call)",front,re.I))
    q=re.search(r"\bQ([1-4])\s*(?:&|and)?\s*(?:H[12]\s*)?FY\s*(20\d{2}|\d{2})\b",front,re.I)
    if q:
        year=int(q[2]); quarter=("Q"+q[1],year+2000 if year<100 else year)
    else:
        cover=re.search(r"quarter(?: and half year)? ended\s+((?:[A-Za-z]+\s+\d{1,2},?\s*20\d{2})|(?:\d{1,2}\s+[A-Za-z]+\s+20\d{2}))",front,re.I)
        quarter=fiscal_key(cover[1],"quarter",india) if cover else None
        if quarter and quarter[0]=="literal": quarter=None
    return {"india":india,"transcript":transcript,"quarter":quarter}

def extract_native(raw,evidence):
    """Return exact page-linked rows from strict prose patterns. No table-column guesses."""
    with pymupdf.open(stream=raw,filetype="pdf") as pdf:
        pages=[flat(p.get_text()) for p in pdf]
    context=document_context(pages)
    bypage=defaultdict(list)
    for e in evidence:
        p=(e.get("metadata") or {}).get("page")
        if type(p) is int: bypage[p].append(e)
    rows=[]; periods=[]; business=[]; notices=[]
    def cite(p,quote):
        # Only pages with allocated, actual source chunk identifiers.
        # Include every overlapping source chunk for quotes spanning boundaries.
        hits=[]
        for e in bypage[p]:
            t=flat(e["text"])
            if quote in t or t in quote:
                hits.append(e["evidence_id"]); continue
            # Exact 8-word fragments provide overlap, not fuzzy similarity.
            terms=quote.split()
            if any(" ".join(terms[i:i+8]) in t for i in range(max(0,len(terms)-7))):
                hits.append(e["evidence_id"])
        return list(dict.fromkeys(hits)) or [e["evidence_id"] for e in bypage[p]]
    def add(metric,period,value,u,p,quote,prior=None,growth=None,basis="unspecified"):
        if not period or not bypage[p]: return
        if quote not in pages[p-1]: return
        kind="half_year" if period.startswith("H") else "quarter" if period.startswith("Q") else "year"
        pprev=previous(period) if prior is not None or growth is not None else None
        label={"revenue":"Revenue from operations","ebitda":"EBITDA","pat":"Profit after tax","ebitda_margin":"EBITDA margin","gross_profit":"Gross profit","pat_margin":"PAT margin"}.get(metric,metric)
        claim=f"{label} in {period}: {value} {u}."
        if prior is not None: claim+=f" Prior-year amount: {prior} {u}."
        if growth is not None: claim+=f" Reported year-on-year growth: {growth}%."
        rows.append(dict(kind="actual",metric=metric,current_period=period,prior_period=pprev,period_kind=kind,
                         current_value=value,prior_value=prior,reported_growth=growth,unit=u,basis=basis,
                         citations=cite(p,quote),quote=quote,claim=claim,category="financial_performance",method="exact_native_prose"))
    qkey=context["quarter"]; qlabel=period_label(qkey) if qkey else None
    if qlabel:
        for p,t in enumerate(pages[:2],1):
            m=re.search(r"quarter(?: and half year)? ended\s+(?:[A-Za-z]+\s+\d{1,2},?\s*20\d{2}|\d{1,2}\s+[A-Za-z]+\s+20\d{2})|\bQ[1-4]\s*(?:&|and)?\s*(?:H[12]\s*)?FY\s*(?:20)?\d{2}\b",t,re.I)
            if m and bypage[p]:
                periods.append(dict(kind="period",period_kind="quarter",period_label=qlabel,category="other",
                                    claim=f"Current reporting quarter: {qlabel}.",citations=cite(p,m[0]),quote=m[0]))
                break
    for p,t in enumerate(pages,1):
        # Restrict narrative extraction to the opening management financial review.
        # Explicit anchors distinguish actual-period descriptions from guidance.
        anchor=re.search(r"(?:financial highlights for the first half of financial year\s+(20\d{2})|(?:coming to our financial performance,\s*)?revenue from operations for quarter\s+([1-4]),?\s+financial year\s+(20\d{2}))",t,re.I)
        if anchor and bypage[p]:
            section=t[anchor.start():]
            year=int(anchor[1] or anchor[3])
            primary=f"H1 FY{year%100:02d}" if anchor[1] else f"Q{anchor[2]} FY{year%100:02d}"
            # First presentation numbers only, not Q&A / subsequent periods.
            sentences=re.split(r"(?<=[.!?])\s+(?=[A-Z])",section)
            for i,s in enumerate(sentences[:24]):
                # Current revenue with optional explicitly compared amount or YoY growth.
                m=re.search(r"\brevenue from operations\b[^.]{0,130}?\b(?:stood|was|were)\s+at\s+"+MONEY,s,re.I)
                if m:
                    g=re.search(r"year.on.year growth of\s+("+NUM+")%",s,re.I)
                    pval=None
                    prior_money=re.search(r"(?:higher than|compared (?:with|to)|versus)\s+(?:the\s+)?"+MONEY+r"\s+(?:registered\s+)?in\s+H1\s+of the previous financial year",s,re.I)
                    if prior_money and unit(m)==unit(prior_money): pval=amount(prior_money)
                    add("revenue",primary,amount(m),unit(m),p,s,pval,g[1].replace(",","") if g else None)
                # Explicit quarter revenue in a financial review.
                for m in re.finditer(r"\b(Q[1-4])\s+(?:was much higher|revenues? (?:stood|were)|revenue (?:stood|was))\s+at\s+"+MONEY,s,re.I):
                    add("revenue",m[1].upper()+f" FY{year%100:02d}",amount(m),unit(m),p,s)
                # EBITDA with explicit growth and/or period. Do not attribute forecasts.
                m=re.search(r"\bEBITDA\s+increased by\s+("+NUM+r")%\s+to\s+"+MONEY,s,re.I)
                if m: add("ebitda",primary,amount(m),unit(m),p,s,growth=m[1].replace(",","") if re.search(r"year.on.year|corresponding quarter|previous year",s,re.I) else None)
                m=re.search(r"\bEBITDA\s+for\s+([HQ][1-4])\s+stood at\s+"+MONEY,s,re.I)
                if m:
                    period=m[1].upper()+f" FY{year%100:02d}"
                    prior=None; quote=s
                    if i+1<len(sentences):
                        nxt=sentences[i+1]
                        pr=re.search(r"compares well with the EBITDA of\s+"+MONEY+r"\s+in\s+H1 last year",nxt,re.I)
                        if pr and period.startswith("H1") and unit(pr)==unit(m):
                            prior=amount(pr); quote=s+" "+nxt
                    add("ebitda",period,amount(m),unit(m),p,quote,prior)
                    mg=re.search(r"EBITDA margin of\s+("+NUM+")%",s,re.I)
                    if mg: add("ebitda_margin",period,mg[1],"%",p,s)
                m=re.search(r"EBITDA margins? (?:improved|increased) to\s+("+NUM+")%",s,re.I)
                if m: add("ebitda_margin",primary,m[1],"%",p,s)
                m=re.search(r"\bprofit after tax stood at\s+"+MONEY,s,re.I)
                if m:
                    g=re.search(r"growth of\s+("+NUM+r")%\s+over the corresponding quarter",s,re.I)
                    add("pat",primary,amount(m),unit(m),p,s,growth=g[1] if g else None)
                m=re.search(r"profit after tax for this quarter alone was\s+"+MONEY,s,re.I)
                if m and qlabel:
                    add("pat",qlabel,amount(m),unit(m),p,s)
                    mg=re.search(r"PAT margin of\s+("+NUM+")%",s,re.I)
                    if mg: add("pat_margin",qlabel,mg[1],"%",p,s)
                if re.search(r"profit after tax was .*? for H2",s,re.I) and primary.startswith("H1"):
                    notices.append(f"PDF page {p} labels a PAT figure H2 within the H1 review. It was not assigned to H1.")
            break
    # Exact high-level business statements only; never classify an analyst question as fact.
    for p,t in enumerate(pages,1):
        if not bypage[p]: continue
        for pat,typ in [(r"\b(?:We (?:design and build|manufacture|provide)|The company (?:operates|is engaged|manufactures|provides))\b[^.!?]{20,300}[.!]","overview"),
                        (r"\b(?:we report our business in|the company operates in|the company has)\s+[^.!?]{12,320}[.!]","segments")]:
            for m in re.finditer(pat,t,re.I):
                if typ=="overview" and p>5: continue
                if typ=="segments" and not re.search(r"segments?|business lines?|two lines|reportable",m[0],re.I): continue
                business.append(dict(kind=typ,claim=m[0],citations=cite(p,m[0]),category="business_and_segments"))
    if context["transcript"]:
        congrats=[]
        for p,t in enumerate(pages,1):
            n=len(re.findall(r"\b(?:congratulations|congrats|congratulate[sd]?)\b",t,re.I))
            if n: congrats.append({"page":p,"count":n})
        greetings={"count":sum(x["count"] for x in congrats),"pages":congrats,
                   "method":"Literal congratulatory words in original PDF text; not a standardized score."}
    else: greetings=None
    return {"rows":rows,"periods":periods,"business":business,"congratulations":greetings,
            "context":context,"notices":notices}
