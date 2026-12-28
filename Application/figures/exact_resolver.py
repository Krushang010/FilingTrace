"""Release 1 integration boundary. No new model, vector store, router or PDF engine.

The exact financial pathway consumes the original native PDF evidence and the
validated 181E period/decimal/unit functions. Geometry is a *check* of an
already-extracted row, never a source of guessed numbers. For structured docs
where this check cannot resolve a table, use the original cached ingestion
pipeline (if configured and metadata is supported); an unverified candidate
never becomes an authorized fact. All other requests retain installed Q2G.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from importlib.metadata import version
import re
import logging

import pymupdf
from app.report_native_facts import fiscal_key, period_label, document_context, MONEY, amount, unit, flat
from app.storage.frozen_data import evidence_hash

LOG = logging.getLogger("financial.release1")
ENGINE = "release1_exact_evidence"
# No ambiguous synonym expansion: stock metrics which are not equivalent
# must not silently replace the precisely requested metric.
ALIASES = {
    "pat": {"pat", "profit after tax"},
    "revenue": {"revenue", "revenue from operations", "operating revenue"},
    "eps": {"eps", "earnings per share"},
    "gross_margin": {"gross margin"},
    "gross_profit": {"gross profit"},
    "ebitda": {"ebitda"},
}
UNITS = {"INR_crore":"INR crore", "INR_million":"INR million",
         "INR_lakh":"INR lakh", "INR_thousand":"INR thousand",
         "INR_per_share":"INR/share"}

def _primitives():
    # Existing app module; do NOT implement a separate numerical parser.
    from app.ingestion.financial_facts import (
        parse_period_header, parse_financial_value, resolve_unit
    )
    return parse_period_header, parse_financial_value, resolve_unit

def _label(s):
    return flat(s).casefold().rstrip(":").replace("margins", "margin")

def _labels(requirement):
    label = _label(requirement["label"])
    if requirement.get("qualifier") or label in {"sales", "revenue from operations", "turnover"}:
        return {label}
    if requirement["measure"] == "margin" and requirement["base_metric"] == "ebitda":
        return {"ebitda margin"}
    if requirement["measure"] == "margin" and requirement["base_metric"] == "pat":
        return {"pat margin", "profit after tax margin"}
    return ALIASES.get(requirement["base_metric"], {label})

def _number(s, percent, parse_value):
    s = s.strip()
    if percent:
        if not s.endswith("%"): return None
        s = s[:-1]
    elif s.endswith("%"):
        return None
    return parse_value(s)

def _canonical_period(s, parse_period):
    p = parse_period(s.strip())
    if not p: return None
    return p[0]

def _want_period(p):
    part, y = p
    return (("FY" if not part or part == "FY" else part + "FY") + f"{y%100:02d}")

def _page_evidence(snapshot, page_number, text):
    # All native text of the selected page must be represented in this exact
    # package. No page citation merely because a number appeared on that page.
    selected = []
    doc = snapshot["document"]
    for i, e in enumerate(snapshot["chunks"], 1):
        m = e.get("metadata") or {}
        if m.get("page") != page_number: continue
        if m.get("source_sha256") != doc["source_sha256"]: return []
        if m.get("source") != doc["source"] or m.get("company") != doc["company"]: return []
        if m.get("evidence_scope")!="session_document_only" or m.get("activation_ready") is not False:return []
        selected.append(dict(deepcopy(e), evidence_id=f"E{i}"))
    if not selected or flat(" ".join(e["text"] for e in selected)) != flat(text):
        return []
    return selected

def _same_band(w, yc, height):
    return abs((w[1]+w[3])/2-yc) <= height * .55

def _headers(words, tokens):
    # Strict corroboration: every header must have one exact word at the same
    # vertical level; header centres must run left to right in source order.
    # Joined/split or overlapping headers are unsupported, not repaired.
    matches = []
    for w in words:
        if w[4].casefold() != tokens[0].casefold(): continue
        yc, h = (w[1]+w[3])/2, w[3]-w[1]
        band = sorted((v for v in words if _same_band(v,yc,h)), key=lambda v:v[0])
        boxes = []
        for token in tokens:
            found = [v for v in band if v[4].casefold()==token.casefold()]
            if len(found) != 1: break
            boxes.append(found[0])
        if len(boxes) != len(tokens): continue
        if any(a[2] >= b[0] for a,b in zip(boxes,boxes[1:])): continue
        matches.append((boxes,yc,h))
    return matches[0] if len(matches)==1 else None

def _row_matches(words, header, name, literals):
    boxes, header_y, header_h = header
    centers=[(w[0]+w[2])/2 for w in boxes]
    gaps=[b-a for a,b in zip(centers,centers[1:])]
    if not gaps or min(gaps) <= 0: return False
    left=[centers[0]-gaps[0]/2]+[(a+b)/2 for a,b in zip(centers,centers[1:])]
    right=left[1:]+[centers[-1]+gaps[-1]/2]
    found=[]
    for w in words:
        # An original row must begin in the label area below the header.
        if w[0]>=left[0] or w[1]<=header_y: continue
        if w[4].casefold()!=name.split()[0].casefold(): continue
        yc,h=(w[1]+w[3])/2,w[3]-w[1]
        band=sorted((x for x in words if _same_band(x,yc,h)),key=lambda x:x[0])
        names=[x[4] for x in band if x[2]<left[0]]
        if _label(" ".join(names))!=_label(name): continue
        actual=[]
        for lo,hi in zip(left,right):
            cells=[x for x in band if lo <= (x[0]+x[2])/2 < hi]
            if len(cells)!=1: break
            actual.append(cells[0][4].strip())
        if actual==literals:
            found.append(yc)
    return len(found)==1

def _table_rows(page, page_number, snapshot, contract, primitives):
    """Project existing exact text into header/row cells, only if geometry agrees.
    Does not use find_tables(), OCR, inferred decimal points, or new embeddings.
    All columns must be explicit, unique, and corroborated against original words.
    """
    parse_period, parse_value, resolve_unit = primitives
    text=page.get_text()
    evidence=_page_evidence(snapshot,page_number,text)
    if not evidence: return []
    lines=[flat(s) for s in text.splitlines() if s.strip()]
    words=page.get_text("words")
    rows=[]
    wants={_want_period(p) for p in contract["periods"]}
    for i,s in enumerate(lines):
        if not _canonical_period(s,parse_period): continue
        if i and _canonical_period(lines[i-1],parse_period): continue
        j=i
        while j<len(lines) and _canonical_period(lines[j],parse_period): j+=1
        tokens=lines[i:j]
        periods=[_canonical_period(t,parse_period) for t in tokens]
        if not (2<=len(periods)<=12 and len(set(periods))==len(periods)): continue
        if not wants.intersection(periods): continue
        hdr=_headers(words,tokens)
        if not hdr: continue
        # Match explicit table context, not the company-wide default.
        near=lines[max(0,i-6):i]
        basis=set(re.findall(r"\b(?:standalone|consolidated)\b"," ".join(near),re.I))
        basis={b.lower() for b in basis}
        if len(basis)!=1: continue
        basis=next(iter(basis))
        if contract["basis"] and basis not in contract["basis"]: continue
        unit_context=re.sub(r"\bINR\s+in\s+", "INR ", " ".join(near).replace("₹","INR"), flags=re.I)
        monetary=UNITS.get(resolve_unit("revenue","", [unit_context]))
        # Stop at a subsequent explicit header rather than combine tables.
        stop=len(lines)
        for k in range(j,len(lines)-1):
            if _canonical_period(lines[k],parse_period) and _canonical_period(lines[k+1],parse_period):
                stop=k;break
        for req in contract["requirements"]:
            accepted=_labels(req)
            percent=req["measure"]=="margin"
            if not percent and not monetary: continue
            for k in range(j,stop):
                if _label(lines[k]) not in accepted: continue
                literals=lines[k+1:k+1+len(periods)]
                if len(literals)!=len(periods):continue
                vals=[_number(v,percent,parse_value) for v in literals]
                if any(v is None for v in vals):continue
                if not _row_matches(words,hdr,lines[k],literals):continue
                for p,v in zip(periods,vals):
                    if p in wants:
                        rows.append(dict(label=_label(lines[k]), period=p, value=v,
                            basis=basis, unit="%" if percent else monetary,
                            citations=[e["evidence_id"] for e in evidence], evidence=evidence,
                            method="reported", proof="original_native_text_and_layout"))
    return rows

def _transcript_rows(pdf,snapshot,contract,primitives):
    """Read an explicit reported amount-plus-margin sentence, unchanged.
    Use the existing report-native MONEY and period logic. Only opening
    management financial review, known current quarter, actual wording.
    """
    parse_period, parse_value, _=primitives
    if snapshot["document"].get("document_type")!="earnings_transcript":return []
    if contract["basis"]: return [] # transcript does not explicitly establish basis
    pages=[flat(p.get_text()) for p in pdf]
    context=document_context(pages)
    q=context.get("quarter")
    if not q: return []
    period=_want_period(q)
    if len(contract["periods"])!=1 or _want_period(contract["periods"][0])!=period:return []
    if not re.search(r"\b(?:earnings|conference)\s+(?:conference\s+)?call\b", " ".join(pages[:2]),re.I):return []
    # Require financial-review anchor and explicit period context on source page.
    for i,t in enumerate(pages[:6],1):
        anchor=re.search(r"\b(?:coming to (?:our |the )?quarterly financials|(?:coming to|let me take you through) (?:our |the )?financial (?:performance|highlights))\b",t,re.I)
        if not anchor:continue
        section=t[anchor.start():anchor.start()+1500]
        section=re.split(r"\b(?:moderator|operator|question.and.answer|Q&A)\s*:",section,maxsplit=1,flags=re.I)[0]
        if not re.search(r"\b(?:this quarter|for the quarter|Q"+q[0][1]+r")\b",section[:800],re.I):continue
        if not re.search(r"\b(?:CFO|Chief Financial Officer)\b"," ".join(pages[:3]),re.I):continue
        evidence=_page_evidence(snapshot,i,pdf[i-1].get_text())
        if not evidence:return []
        # Cover is independently cited for the fiscal-period identity.
        cover=[]
        for pnum,ptext in enumerate(pages[:2],1):
            if document_context([ptext]).get("quarter")==q:
                cover=_page_evidence(snapshot,pnum,pdf[pnum-1].get_text())
                if cover:break
        if not cover:return []
        out=[]
        for req in contract["requirements"]:
            if req["base_metric"]!="ebitda":continue
            base=_label(req["label"]).removesuffix(" margin")
            # Same sentence contains literal metric identity, amount, margin.
            pat=r"(?:^|(?<=\. ))"+re.escape(base)+r"\s+(?:was|stood at)\s+"+MONEY+r"\s+at\s+(?P<margin>\d+(?:\.\d+)?)%\s+margin\b"
            m=re.search(pat,section,re.I)
            if not m:continue
            # reject a preceding modifier that was dropped from an unqualified request
            prev=section[max(0,m.start()-35):m.start()]
            if re.search(r"\b(?:adjusted|unadjusted|reported|operational|operating|underlying|normalized|normalised|recurring)\s+$",prev,re.I):continue
            is_margin=req["measure"]=="margin"
            val=parse_value(m.group("margin")) if is_margin else amount(m)
            if val is None:continue
            ev=list({e["evidence_id"]:e for e in cover+evidence}.values())
            out.append(dict(label=base+(" margin" if is_margin else ""),period=period,
              value=val,basis="unspecified",unit="%" if is_margin else unit(m),
              citations=[e["evidence_id"] for e in ev],evidence=ev,
              method="reported",proof="explicit_reported_sentence"))
        return out
    return []

def _safe_request(contract, plan):
    c=contract["constraints"]; req=contract["requirements"]
    if plan.get("action") not in {"financial","table"}:return False
    if not req or not contract["periods"] or not contract["requires_exact_resolution"]:return False
    if len(contract["periods"])>2 or len(contract["basis"])>1:return False
    if c["derived_periods"] or c["page_ranges"] or c["source_mentions"] or c["source_restricted"] or c["count"]:return False
    if contract["unresolved_reference"]:return False
    # Do not turn a causal, forecast, growth or arithmetic request into a lookup.
    if re.search(r"\b(?:growth|yoy|qoq|change|difference|increase|decrease|decline|why|how much more|guidance|expected|forecast|target|estimate|calculate|projected|ratio)\b",contract["original_question"],re.I):return False
    if plan.get("action")=="financial" and (plan.get("frame") or {}).get("operation") not in {None,"amount","margin"}:return False
    if plan.get("action")=="table" and len(contract["periods"])!=2:return False
    return True

def _literal_lookup_only(contract, company=None):
    # The zero-model lookup must not answer a named third company's question.
    # The tested Q1 planner, not this adapter, handles any additional subject,
    # context, unrestricted comparison or semantic instruction.
    text=contract["original_question"].casefold()
    if isinstance(company,str) and company.strip():
        name=flat(company).casefold()
        aliases={name,re.sub(r"\s+(?:limited|ltd\.?)$","",name)}
        if len(name.split()[0])>=3:aliases.add(name.split()[0])
        for alias in sorted(aliases,key=len,reverse=True):
            text=re.sub(r"\b"+re.escape(alias)+r"(?:['’]s)?\b"," ",text)
    for req in sorted(contract["requirements"],key=lambda r:len(r["label"]),reverse=True):
        text=re.sub(r"\b"+re.escape(req["label"].casefold())+r"\b"," ",text,count=1)
    text=re.sub(r"\b(?:[qh][1-4]\s*fy|fy)\s*(?:20)?\d{2}\b"," ",text)
    allowed={"compare","what","was","were","is","are","the","in","for","and",
             "its","margin","margins","a","table","tabular","format","consolidated",
             "standalone","of","from","vs","versus","between","could","you",
             "show","give","me","please","amount","amounts","respectively","company","this"}
    return set(re.findall(r"[a-z0-9]+",text)) <= allowed

def collect_rows(raw,snapshot,contract,primitives=None):
    if sha256(raw).hexdigest()!=snapshot["document"]["source_sha256"]:
        raise ValueError("Original PDF fingerprint mismatch")
    if snapshot.get("source_integrity_verified") is not True or snapshot.get("global_activation_authorized") is not False:
        raise ValueError("Unauthorized document evidence")
    primitives=primitives or _primitives()
    with pymupdf.open(stream=raw,filetype="pdf") as pdf:
        if pdf.needs_pass or list(range(1,len(pdf)+1))!=snapshot["physical_pages"]:
            raise ValueError("Source page inventory mismatch")
        candidates=[]
        for i,p in enumerate(pdf,1):
            candidates.extend(_table_rows(p,i,snapshot,contract,primitives))
        candidates.extend(_transcript_rows(pdf,snapshot,contract,primitives))
    return candidates

def project_rows(snapshot,contract,candidates,cited_response):
    """Render only requested labels/periods; incompatible duplicates withheld."""
    periods=[_want_period(p) for p in contract["periods"]]
    all_evidence={}; claims=[]; table=[]; missing=[]
    for req in contract["requirements"]:
        accepted=_labels(req)
        cells=[]; used=[]; identity=None
        for period in periods:
            matches=[r for r in candidates if r["label"] in accepted and r["period"]==period
                     and (not contract["basis"] or r["basis"] in contract["basis"])]
            keys={(r["label"],r["value"],r["basis"],r["unit"]) for r in matches}
            # A second label, unit or basis is ambiguous, even at identical value.
            if len(keys)!=1:
                cells.append(dict(value=None,citations=[],method="unavailable"))
                missing.append(f"{req['label']}: {period} could not be uniquely verified.")
                continue
            r=matches[0]
            row_identity=(r["label"],r["basis"],r["unit"])
            if identity is not None and row_identity!=identity:
                return None # do not form a misleading cross-basis row
            identity=row_identity
            ids=[]
            for m in matches:
                for e in m["evidence"]:
                    all_evidence[e["evidence_id"]]=e
                ids.extend(m["citations"])
            ids=list(dict.fromkeys(ids));used.extend(ids)
            cells.append(dict(value=r["value"],citations=ids,method="reported"))
        if identity is None:continue
        name,basis,u=identity
        ids=list(dict.fromkeys(used))
        claims.append(dict(claim=name.title()+": "+"; ".join(p+" — "+(c["value"]+" "+u if c["value"] is not None else "not verified") for p,c in zip(periods,cells)),
            citations=ids,category="financial_performance"))
        table.append(dict(metric=name.replace(" ","_"),basis=basis,unit=u,cells=cells,citations=ids))
    if not claims:return None
    # A complete amount look-up must answer all requests, not just one facet.
    extra={"financial_resolution":{"method":ENGINE,"requirements":len(contract["requirements"]),"missing":len(missing)}}
    if len(periods)==2:
        extra["financial_comparison"]={"periods":[period_label(fiscal_key(p)) for p in periods],"rows":table,"method":"document_reported_or_deterministic"}
    result=cited_response(snapshot,contract["original_question"],list(all_evidence.values()),claims,missing,**extra)
    return result

def _structured_candidates(raw,snapshot,contract,package,primitives):
    """Use existing original ingestion package's table parents, never a new parser.
    A structured row is usable only when the exact source header, row values,
    basis and unit are confirmed by the original PDF layout. Incomplete or
    unverified data remain candidates. No global facts are activated.
    """
    from app.ingestion.chunking import table_cells, valid_markdown_table
    from app.ingestion.pipeline import package_fingerprint
    parse_period,parse_value,resolve_unit=primitives
    doc=package["document"]
    if doc["source_sha256"]!=snapshot["document"]["source_sha256"] or doc["company"]!=snapshot["document"]["company"]:
        raise ValueError("Structured package scope mismatch")
    if (package.get("activation_ready") is not False or package.get("status")!="staged_unverified" or package.get("package_sha256")!=package_fingerprint(package)):
        raise ValueError("Unexpected structured package identity or activation")
    wants={_want_period(p) for p in contract["periods"]}
    rows=[]
    with pymupdf.open(stream=raw,filetype="pdf") as pdf:
        for parent in package["parents"]:
            pi=parent["metadata"]["page"]
            p=pdf[pi-1]
            lines=parent["text"].strip().splitlines()
            if not valid_markdown_table(lines):continue
            hdr=table_cells(lines[0])
            raw_headers=[x.strip() for x in hdr[1:]]
            # Strip only literal audited / unaudited status, not period digits.
            tokens=[re.sub(r"\s*\((?:un)?audited\)\s*$","",x,flags=re.I).strip() for x in raw_headers]
            periods=[_canonical_period(x,parse_period) for x in tokens]
            if len(periods)<2 or None in periods or len(set(periods))!=len(periods):continue
            if not wants.intersection(periods):continue
            words=p.get_text("words")
            header=_headers(words,tokens)
            if not header:continue
            # Same source-page native evidence remains the citation authority.
            source_text=p.get_text();evidence=_page_evidence(snapshot,pi,source_text)
            if not evidence:continue
            source_lines=[flat(x) for x in source_text.splitlines() if x.strip()]
            try:index=source_lines.index(tokens[0])
            except ValueError:continue
            near=" ".join(source_lines[max(0,index-6):index])
            basis={x.lower() for x in re.findall(r"\b(?:standalone|consolidated)\b",near,re.I)}
            if len(basis)!=1:continue
            basis=next(iter(basis))
            if contract["basis"] and basis not in contract["basis"]:continue
            money=UNITS.get(resolve_unit("revenue","",[re.sub(r"\bINR\s+in\s+", "INR ", near.replace("₹","INR"),flags=re.I)]))
            for req in contract["requirements"]:
                percent=req["measure"]=="margin"
                if not percent and not money:continue
                for line in lines[2:]:
                    cells=table_cells(line)
                    if _label(cells[0]) not in _labels(req):continue
                    vals=[_number(x,percent,parse_value) for x in cells[1:]]
                    if any(x is None for x in vals):continue
                    if not _row_matches(words,header,cells[0],cells[1:]):continue
                    for pkey,value in zip(periods,vals):
                        if pkey in wants:
                            rows.append(dict(label=_label(cells[0]),period=pkey,value=value,basis=basis,
                              unit="%" if percent else money,citations=[e["evidence_id"] for e in evidence],
                              evidence=evidence,method="reported",proof="original_structured_ingestion_and_native_layout"))
    return rows

class OriginalIngestion:
    """Lazy, private original ingestion adapter; zero change to stored native index.
    Only called if a previously supported structured document cannot be
    completely resolved from its indexed native evidence. Metadata missing is
    not an upload failure. No model or vision calls are initiated here.
    """
    def __init__(self, research, converter_factory=None):
        self.research=research
        self.factory=converter_factory
        self.converter=None
        self.lock=RLock()
        self.memo={}
    def get(self,chat,snapshot,raw):
        doc=snapshot["document"]
        if doc.get("document_type") not in {"investor_presentation","annual_report"}:return None
        if not doc.get("company") or not doc.get("document_period_end"):return None
        key=(chat,snapshot["package_sha256"])
        with self.lock:
            if key in self.memo:return self.memo[key]
            # Cache failures for this process; avoid endless repeated parsing.
            self.memo[key]=None
            try:
                from app.ingestion.extraction import ExtractionService
                from app.storage.processing_cache import CachedIngestionService,ProcessingCache
                from app.storage.frozen_data import sha256_file
                if self.converter is None:
                    if self.factory is None:return None
                    self.converter=self.factory()
                directory=self.research.evidence._directory(chat)
                if not directory.is_dir():return None
                # The original processing cache code is reused with isolated
                # namespace and schema; no edits to the live database/vectors.
                cache=ProcessingCache(directory/"release1_structured_processing.db")
                from inspect import getfile
                mods={p.name:sha256_file(p) for p in Path(getfile(ExtractionService)).parent.glob("*.py")}
                service=CachedIngestionService(cache,namespace="release1_session_structured_v1",
                     parser_identity={"modules":mods,"pymupdf":pymupdf.VersionBind,"converter":"docling-default:"+version("docling")},
                     chunker_identity={"modules":mods,"text_splitters":version("langchain-text-splitters")},
                     extractor=ExtractionService(self.converter))
                with TemporaryDirectory() as t:
                    name=Path(doc["source"]).name
                    if not name.lower().endswith(".pdf"):return None
                    path=Path(t)/name;path.write_bytes(raw)
                    pkg=service.ingest(path,company=doc["company"],document_type=doc["document_type"],
                        document_period_end=doc["document_period_end"],publication_date=doc.get("publication_date"))["package"]
                self.memo[key]=pkg
                successes=[k for k,v in self.memo.items() if v is not None]
                for k in successes[:-2]:self.memo.pop(k,None)
                return pkg
            except Exception:
                LOG.exception("Original structured ingestion could not complete; preserving existing source pathway")
                return None

def _candidate_response(research,chat,snapshot,contract,core,structured=None):
    raw=core.authorized_pdf(research,chat,snapshot)
    primitives=_primitives()
    candidates=collect_rows(raw,snapshot,contract,primitives)
    result=project_rows(snapshot,contract,candidates,core.cited_response)
    if result and result["final_action"]=="return_answer":return result
    if structured is not None and structured.factory is not None:
        package=structured.get(chat,snapshot,raw)
        if package is not None:
            additional=_structured_candidates(raw,snapshot,contract,package,primitives)
            merged=project_rows(snapshot,contract,candidates+additional,core.cited_response)
            if merged and merged["final_action"]=="return_answer":return merged
    return result

def prepare(q2g, contract_builder, *, converter_factory=None):
    """Stage an isolated request adapter. No route or data changes here."""
    from app import research_quality_v1 as core
    q2g._check_live(installed=True)
    old_execute=q2g.new_execute
    old_route=q2g.new_route
    original_run=old_execute.__globals__.get("run_candidate")
    if not callable(original_run):raise RuntimeError("Original V2 runtime unavailable")
    structured=OriginalIngestion(q2g.research,converter_factory)

    def execute(research,store,chat,pkg,question,plan,view,snapshot,allow_provider=True):
        # The existing route still decides authorization, scope, summary and
        # conversation. Never intercept a message or a general research route.
        if plan.get("action") not in {"table","financial"}:
            return old_execute(research,store,chat,pkg,question,plan,view,snapshot,allow_provider=allow_provider)
        contract=contract_builder(question)
        if contract["unresolved_reference"]:
            result=core.cited_response(snapshot,question,[],[])
            result.update(final_action="clarification_response",message="Which financial metric's margin do you mean?")
            return result
        if not _safe_request(contract,plan):
            return old_execute(research,store,chat,pkg,question,plan,view,snapshot,allow_provider=allow_provider)
        if snapshot["package_sha256"]!=pkg or not any(d.get("package_sha256")==pkg and d.get("research_ready") is True for d in store.load(chat)["documents"]):
            raise ValueError("Document scope mismatch")
        result=_candidate_response(research,chat,snapshot,contract,core,structured) if _literal_lookup_only(contract,snapshot["document"].get("company")) else None
        if result and result["final_action"]=="return_answer":
            plan["question"]=question
            return result
        # One original V2 request, using untouched original question and Q1
        # planner. Never call the qualifier-dropping legacy financial rewrite.
        # If some deterministic cells were verified, return them as partial
        # rather than overwrite with a speculative answer.
        if result:
            plan["question"]=question
            return result
        if allow_provider and not contract["table_requested"] and len(contract["periods"])==1:
            from app.observability_v2 import timed_call
            response=timed_call("document_research_total",original_run,research,store,chat,pkg,question,snapshot,plan)
            if response.get("final_action") in {"return_answer","return_partial_answer"}:
                plan["question"]=(response.get("integration_diagnostics") or {}).get("resolved_question") or question
            return response
        # V2 explicitly rejects a table answer format; don't send it through
        # that route and don't downgrade operational EBITDA to generic EBITDA.
        unavailable=core.cited_response(snapshot,question,[],[],["The requested financial values could not be verified."])
        unavailable["message"]="The requested financial values could not be verified from this document. No substitute metric has been used."
        return unavailable

    return dict(execute=execute,old_execute=old_execute,old_route=old_route,
                core=core,structured=structured)

def _acceptance(q2g,staged,contract_builder,holdouts=None):
    """Actual existing documents, actual bound callback; no API calls or writes."""
    cases=[
      ("zen","Compare Q1 FY27 and Q2 FY27 consolidated sales and operational EBITDA in a table.",
        {"sales":["141.64","345.13"],"operational_ebitda":["38.72","131.99"]}),
      ("shadowfax","What was the Q2 FY27 adjusted EBITDA and its margin?",None)
    ]
    before=[]
    fingerprints={
        "zen":"3ba507186357c86c592d1fa873e11f78d9868f7dbcd5dc0aab957a8247a2d379",
        "shadowfax":"e136b3ec36f315ed56459077475d6fbc53a2eb0d5cbb3f9d85f08ce551475948"
    }
    for prefix,question,expected in cases:
        if holdouts and prefix in holdouts:
            case=holdouts[prefix];chat,pkg=case["chat"],case["pkg"]
            snapshot=q2g.research.evidence.load(chat,pkg)
        else:
            chat,pkg,snapshot=q2g._document(prefix)
        if snapshot["document"]["source_sha256"]!=fingerprints[prefix]:raise RuntimeError(f"{prefix}: different PDF from the frozen acceptance source; no changes made")
        saved=q2g.store.load(chat)
        before.append((chat,deepcopy(saved["history"])))
        plan=staged["old_route"](question,saved["history"],pkg,snapshot["document"]["company"],False)
        contract=contract_builder(question)
        if not _safe_request(contract,plan) or not _literal_lookup_only(contract):raise RuntimeError(f"{prefix}: exact financial route was not selected")
        # Test the deterministic path without invoking a converter or provider.
        raw=staged["core"].authorized_pdf(q2g.research,chat,snapshot)
        candidate=project_rows(snapshot,contract,collect_rows(raw,snapshot,contract),staged["core"].cited_response)
        if not candidate or candidate["final_action"]!="return_answer":raise RuntimeError(f"{prefix}: deterministic acceptance failed")
        # Exercise the exact callback that will be bound, not just a helper.
        response=staged["execute"](q2g.research,q2g.store,chat,pkg,question,plan,None,snapshot,allow_provider=False)
        if candidate!=response:raise RuntimeError("Callback result differs from offline projection")
        trusted={e["chunk_id"]:e for e in snapshot["chunks"]}
        for e in response["evidence"]:
            if evidence_hash(e)!=evidence_hash(trusted[e["chunk_id"]]):raise RuntimeError("Evidence identity mismatch")
        if expected is not None:
            table=response["financial_comparison"]
            actual={r["metric"]:[c["value"] for c in r["cells"]] for r in table["rows"]}
            if actual!=expected:raise RuntimeError(f"Unexpected table: {actual}")
        else:
            claims=[c["claim"] for c in response["answer"]["claims"]]
            if not (any("77 INR crore" in x and "Adjusted Ebitda" in x for x in claims)
                    and any("5 %" in x and "Margin" in x for x in claims)):
                raise RuntimeError(f"Unexpected adjusted EBITDA answer: {claims}")
        if response["provider_attempts"]!=0:raise RuntimeError("Unexpected model usage")
        print(prefix.upper(),"| actual callback | PASS")
    for chat,history in before:
        if q2g.store.load(chat)["history"]!=history:raise RuntimeError("History unexpectedly changed")

def install(ns, *, enable_docling=False):
    """One-call guarded activation. Requires the already installed Q2G runtime
    and tested Q5A contract in the current notebook. No provider budget changes.
    The previous dialogue callable is kept for an instant rollback.
    Docling fallback is opt-in because its local runtime is not portable.
    """
    q2g=ns["q2g"]; builder=ns["build_financial_request_contract"]
    if "release1_staged" in ns and q2g.dialogue.execute is ns["release1_staged"]["execute"]:
        print("Release 1 bridge already installed; no action needed.")
        return ns["release1_staged"]
    if not q2g.installed or not q2g.passed:raise RuntimeError("Install the already validated Q2G baseline first")
    if not q2g.gate.acquire(blocking=False):raise RuntimeError("A research request is running; no changes made")
    prior=q2g.dialogue.execute
    try:
        provider=q2g.research.app._provider_factory()
        prior_attempts=len(provider.attempts)
        def converter_factory():
            from docling.document_converter import DocumentConverter
            return DocumentConverter() # historical 181C.2 configuration
        staged=prepare(q2g,builder,converter_factory=converter_factory if enable_docling else None)
        _acceptance(q2g,staged,builder,ns.get("q4_holdout_documents"))
        if len(provider.attempts)!=prior_attempts:raise RuntimeError("Unexpected provider use")
        q2g._check_live(installed=True)
        q2g.dialogue.execute=staged["execute"]
        # Preserve Q2G's own identity check and rollback API.
        q2g.new_execute=staged["execute"]
        def rollback():
            if not q2g.gate.acquire(blocking=False):raise RuntimeError("Research request running")
            try:
                if q2g.dialogue.execute is not staged["execute"]:raise RuntimeError("Binding changed")
                q2g.dialogue.execute=prior;q2g.new_execute=prior
            finally:q2g.gate.release()
            print("Original Q2G callback restored.")
        ns["release1_rollback"]=rollback
        ns["release1_staged"]=staged
        q2g._check_live(installed=True)
    except Exception:
        q2g.dialogue.execute=prior;q2g.new_execute=prior
        raise
    finally:
        q2g.gate.release()
    print("RELEASE 1 EXACT FINANCIAL PATHWAY | INSTALLED")
    print("Original Q2G, frontend, upload, history, existing vectors and monitoring preserved.")
    print("Paid provider calls during acceptance:",len(provider.attempts)-prior_attempts)
    print("Use your EXISTING Streamlit URL. Run release1_rollback() to restore the previous binding.")
    return staged


# ---- from Notebook 10: what a financial question asks for
import app.q2g_integration
q1 = vars(app.q2g_integration)

Q1_FINANCIAL_METRICS = dict(
    q1["extract_constraints"].__globals__["METRICS"]
)

# Financial modifiers are part of metric identity.
FINANCIAL_QUALIFIERS = (
    r"adjusted|unadjusted|operational|operating|underlying|"
    r"reported|normalized|normalised|recurring|"
    r"statutory|organic|total|net|basic|diluted|pro forma"
)

QUALIFIER_PREFIX = re.compile(
    rf"\b(?:(?:{FINANCIAL_QUALIFIERS})[\s-]+)+$",
    re.I
)


def build_financial_request_contract(question):

    normalized = q1["normalize"](question)

    constraints = q1["extract_constraints"](normalized)

    mentions = []

    # Reuse the existing metric definitions.
    for metric, pattern in Q1_FINANCIAL_METRICS.items():

        for match in re.finditer(pattern, normalized, re.I):

            prefix = QUALIFIER_PREFIX.search(
                normalized[:match.start()]
            )

            qualifier = (
                prefix.group().strip().lower()
                if prefix else None
            )

            start = prefix.start() if prefix else match.start()
            end = match.end()

            # Preserve explicit reporting labels such as
            # revenue from operations.
            if metric == "revenue":

                suffix = re.match(
                    r"\s+from\s+operations\b",
                    normalized[end:],
                    re.I
                )

                if suffix:
                    end += suffix.end()

            measure = (
                "margin"
                if metric.endswith("_margin")
                else "amount"
            )

            margin = re.match(
                r"\s+margins?\b",
                normalized[end:],
                re.I
            )

            if margin:

                measure = "margin"
                end += margin.end()

            mentions.append({
                "base_metric": metric,
                "qualifier": qualifier,
                "label": normalized[start:end].lower(),
                "measure": measure,
                "span": [start, end]
            })

    mentions.sort(
        key=lambda row: row["span"][0]
    )

    requirements = deepcopy(mentions)

    # Resolve an explicit margin reference only when
    # there is a single unambiguous metric mention.
    margin_reference = bool(
        re.search(
            r"\b(?:its|the corresponding)\s+margins?\b",
            normalized,
            re.I
        )
    )

    unresolved_reference = False

    if margin_reference:

        if (
            len(mentions) == 1
            and mentions[0]["measure"] == "amount"
        ):

            requirements.append({
                **deepcopy(mentions[0]),
                "label": mentions[0]["label"] + " margin",
                "measure": "margin"
            })

        elif len(mentions) != 1:

            unresolved_reference = True

    requires_exact_resolution = any(
        row["qualifier"]
        or row["measure"] == "margin"
        or row["label"] in {
            "sales",
            "revenue from operations"
        }
        for row in requirements
    )

    requires_exact_resolution = (
        requires_exact_resolution
        or len(requirements) > 1
        or len(constraints["basis"]) > 1
        or unresolved_reference
    )

    return {
        "original_question": question,
        "constraints": constraints,
        "requirements": requirements,
        "periods": constraints["periods"],
        "basis": constraints["basis"],
        "table_requested": constraints["table"],
        "unresolved_reference": unresolved_reference,
        "requires_exact_resolution": bool(
            requires_exact_resolution
        )
    }


def bind_exact_resolver(q2g):
    """The Release 1 exact financial path, in front of the Q2G search."""
    staged = prepare(q2g, build_financial_request_contract)
    q2g.dialogue.execute = q2g.new_execute = staged["execute"]
    q2g._check_live(installed=True)
    return staged
