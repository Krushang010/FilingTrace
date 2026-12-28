"""Versioned report integration; ordinary research, intake and monitoring stay intact."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
import re
import logging

from fastapi import HTTPException, Response
import pymupdf

from app.research_report_v2 import (VERSION, MAP_PROMPT, validate_items, verified_items,
                                 derive_report, cache_valid, reuse_verified_actuals)

from app.report_native_facts import extract_native
from app.report_dialogue_v2 import question_plan, answer_financial, title_for

LOG = logging.getLogger(__name__)
REGEN = re.compile(r"^(?:please )?(?:regenerate|refresh|rebuild) (?:the )?(?:financial |research )?(?:report|summary)[.!? ]*$",re.I)

def authorized_pdf(research, session, snapshot):
    digest=snapshot["document"]["source_sha256"]
    if not re.fullmatch(r"[0-9a-f]{64}", digest): raise ValueError("Invalid source identity")
    directory=research.evidence._directory(session)
    paths=(directory/"pending"/digest/"original.pdf", directory/"sources"/(digest+".pdf"))
    for path in paths:
        path=path.resolve()
        if not path.is_relative_to(directory): continue
        if path.is_file() and 0 < path.stat().st_size <= 50*1024**2:
            raw=path.read_bytes()
            if sha256(raw).hexdigest()==digest: return raw
    raise ValueError("Original PDF unavailable")

def congratulations(research,session,snapshot):
    if snapshot["document"].get("document_type") != "earnings_transcript":
        return None
    raw=authorized_pdf(research,session,snapshot)
    pages=[]
    with pymupdf.open(stream=raw,filetype="pdf") as pdf:
        for i,p in enumerate(pdf,1):
            count=len(re.findall(r"\b(?:congratulations|congrats|congratulate[sd]?)\b",p.get_text(),re.I))
            if count: pages.append({"page":i,"count":count})
    return {"count":sum(p["count"] for p in pages),"pages":pages,
            "method":"Literal congratulatory words in extracted transcript text, not a proprietary index."}

def create_report_backend(application, **options):
    from app.calculation_backend_recovery import create_calculation_backend
    from app.generation.gateway import ModelGateway
    from app.resilience import RequestRetryProvider
    api=create_calculation_backend(application, **options)
    research=api.state.document_research_service
    store=api.state.research_store
    original=research.research
    from app.observability_v3 import STAGES
    STAGES.update({"financial_report_map","financial_report_verification"})
    from functools import wraps
    from starlette.routing import Mount
    from app.report_dialogue_v2 import conversation_message
    from app.research_policy import conversation_message as previous_message

    def core_routes(app):
        for route in getattr(app,"routes",[]):
            if isinstance(route,Mount):
                yield from core_routes(route.app)
            elif getattr(route,"path",None)=="/ask" and "POST" in (getattr(route,"methods",None) or set()):
                yield route
    routes=list(core_routes(api))
    if len(routes)!=1: raise RuntimeError("Unexpected conversation endpoint")
    route=routes[0]
    old_ask=route.endpoint
    @wraps(old_ask)
    def conversation_endpoint(body,x_session_id):
        message=conversation_message(body.question)
        if previous_message(body.question) is not None or message is None:
            return old_ask(body,x_session_id)
        with api.state.sessions.lease(x_session_id):
            return {"status":"non_research","message":message,"response":None,
                    "orchestration":{"route":"conversation","method":"deterministic",
                    "known_llm_tokens":0,"provider_attempts":0,"retries_used":0,"unknown_usage_attempts":0}}
    route.endpoint=conversation_endpoint
    route.dependant.call=conversation_endpoint

    def report(session_id,package_sha256,question,*,summarize=False,k=5):
        if not summarize:
            return original(session_id,package_sha256,question,summarize=False,k=k)
        snapshot=research.evidence.load(session_id,package_sha256)
        if snapshot["status"]!="text_evidence_ready":
            return research._clarify("The document has no readable text.")
        if len(snapshot["chunks"])>research.max_chunks:
            return research._clarify("The document exceeds the approved research budget.")
        if not REGEN.fullmatch(question.strip()):
            for _,turn in reversed(store.load(session_id)["history"]):
                previous=turn.get("response") or {}
                if turn.get("intent")=="document_summary" and cache_valid(previous,snapshot):
                    reused=deepcopy(previous)
                    reused.update(question=question,llm_tokens=0,embedding_tokens=0,
                                  provider_attempts=0,unknown_usage_attempts=0,cache={},package_cache_hit=True)
                    reused["summary_coverage"]["report_cache_hit"]=True
                    return reused

        info, groups=research._plan_summary(snapshot)
        if not groups: return research._clarify(info.get("reason","Summary planning unavailable."))
        native=extract_native(authorized_pdf(research,session_id,snapshot),[x for batch in groups for x in batch])
        reuse_verified_actuals(store.load(session_id)["history"],snapshot,[x for batch in groups for x in batch],native)
        # Use indexed evidence, exact source quote + independent semantic check;
        # no second old map/reduce and no embedding calls.
        transport=gateway=None
        attempted_batches=0
        accepted=[]
        rejected=0
        verified=[]
        completed=[]
        error=None
        try:
            transport=RequestRetryProvider(application._provider_factory(),wait=application._retry_wait)
            gateway=ModelGateway(transport,application.resources.settings)
            for i,batch in enumerate(groups,1):
                attempted_batches+=1
                raw,_=gateway.call_json(MAP_PROMPT, {"document_type":snapshot["document"].get("document_type"),
                    "passages":[{"evidence_id":x["evidence_id"],"page":x["metadata"]["page"],"text":x["text"]} for x in batch]},
                    stage="financial_report_map")
                items,bad,complete=validate_items(raw,batch)
                accepted.append(items)
                rejected+=bad
                if complete: completed.append(i)
            # Interleave batches; cap independent verification cost and show truncation.
            selected=[]
            seen=set()
            for level in range(8):
                for items in accepted:
                    if level>=len(items): continue
                    x=items[level]
                    key=(x["kind"],x["claim"].casefold())
                    if key not in seen:
                        selected.append(x); seen.add(key)
            limited=max(0,len(selected)-48)
            selected=selected[:48]
            if selected:
                verified,bad=verified_items(gateway,selected)
                rejected+=bad
            else: limited=0
        except Exception as exc:
            LOG.warning("Financial report generation did not finish: %s",type(exc).__name__)
            error=type(exc).__name__
            limited=0
        telemetry=application._execution_telemetry(SimpleNamespace(gateway=gateway) if gateway is not None else None,transport)
        tokens=telemetry["known_llm_tokens"]
        accounting={"llm_tokens":tokens,"embedding_tokens":0}
        if error is None:
            try: application._validate_accounting(accounting,telemetry)
            except Exception: error="AccountingContractFailure"; verified=[]
        common={"question":question,**accounting,"provider_attempts":telemetry["total_attempts"],
                "unknown_usage_attempts":telemetry["unknown_usage_attempts"],"cache":{},
                "document_research":{"package_sha256":package_sha256,"source":snapshot["document"]["source"],
                  "native_text_only":True,"global_activation_authorized":False,"financial_facts_authorized":False}}
        if (error or telemetry["unknown_usage_attempts"]) and not native["rows"]:
            return dict(common,answer=None,evidence=[],final_action="execution_failed",
                        verification_status="not_completed",llm_tokens=None,
                        message="Report could not complete safely. Your document and chats remain saved. Check provider budget and monitoring.",
                        failure_code=error or "UnknownProviderUsage")
        if error or telemetry["unknown_usage_attempts"]: verified=[]
        report_data=derive_report(verified,snapshot,native)
        all_evidence={x["evidence_id"]:x for batch in groups for x in batch}
        public_items=report_data["comparisons"]+report_data["insights"]+report_data["periods"]
        cited={e for x in public_items for e in x["citations"]}
        claims=[{"claim":x["claim"],"category":x["category"],"citations":x["citations"]} for x in public_items]
        limitations=list(native["notices"])
        if error or telemetry["unknown_usage_attempts"]:
            common["llm_tokens"]=None if telemetry["unknown_usage_attempts"] else tokens
            limitations.append("Semantic report generation did not finish; native source facts only.")
            verified=[]
        if not verified: limitations.append("No model-generated report items passed independent verification; only exact native-text evidence is shown.")
        verified_ids={x["evidence_id"] for x in verified}|cited
        represented=sum(any(x["evidence_id"] in verified_ids for x in batch) for batch in groups)
        if len(completed)<len(groups):
            limitations.append("At least one batch reported incomplete or ambiguous material evidence.")
        if rejected: limitations.append(f"{rejected} candidate items failed source or semantic verification.")
        if limited: limitations.append(f"{limited} candidate items exceeded the verification budget.")
        if snapshot["unreadable_text_pages"]:
            limitations.append("Some physical pages lack readable native text: "+", ".join(map(str,snapshot["unreadable_text_pages"])))
        if report_data["conflicting_comparisons"]:
            limitations.append("Conflicting comparable values were withheld.")
        if not report_data["comparisons"]:
            limitations.append("No unambiguous numerical actuals were verified.")
        if report_data["sentiment"]["label"]=="Not assessed":
            limitations.append("No verified forward-looking management commentary; a results filing alone may not contain it.")
        if not claims:
            return dict(common,answer=None,evidence=[],final_action="stop_review_required",verification_status="review_required",
                        message="No non-conflicting report items were released.")
        info.update(processed_chunks=sum(map(len,groups)),verified_batches=represented,represented_batches=represented,
                    released_claims=len(claims),rejected_items=rejected,actual_map_calls=attempted_batches,
                    maximum_model_calls=len(groups)+1,report_cache_hit=False,native_text_only=True,layout_verified=False,
                    original_pdf_completeness_verified=False,unreadable_text_pages=snapshot["unreadable_text_pages"])
        return dict(common, answer={"status":"partial" if limitations else "sufficient","claims":claims,"missing":limitations},
                    evidence=[all_evidence[e] for e in all_evidence if e in cited],
                    final_action="return_partial_answer" if limitations else "return_answer",
                    verification_status="synthesis_claims_verified" if verified else "source_quotes_matched",summary_coverage=info,research_report=report_data)
    research.research=report

    @api.get("/research/chats/{chat_id}/documents/{package}/source")
    def original_pdf(chat_id:str,package:str):
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}",chat_id) or not re.fullmatch(r"[0-9a-f]{64}",package):
            raise HTTPException(404,"Document unavailable")
        try:
            # Check durable ownership, then verify package + PDF fingerprint.
            saved=store.load(chat_id)
            if not any(x.get("package_sha256")==package and x.get("research_ready") is True for x in saved["documents"]):
                raise ValueError("Unauthorized package")
            snapshot=research.evidence.load(chat_id,package)
            raw=authorized_pdf(research,chat_id,snapshot)
        except (KeyError,ValueError,OSError):
            raise HTTPException(404,"Document unavailable") from None
        return Response(content=raw,media_type="application/pdf",
                        headers={"Content-Disposition":'inline; filename="source.pdf"',
                                 "Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
                                 "Referrer-Policy":"no-referrer"})
    api.router.routes.insert(0,api.router.routes.pop())
    return bind_dialogue(api)

def bind_dialogue(api):
    """Keep the same routes, admission, persistence and telemetry middleware."""
    from functools import wraps
    research=api.state.document_research_service
    store=api.state.research_store
    registry=api.state.sessions
    def route_for(path,method):
        matches=[r for r in api.routes if getattr(r,"path",None)==path and method in (getattr(r,"methods",None) or ())]
        if len(matches)!=1:raise RuntimeError("Unexpected route: "+path)
        return matches[0]
    route=route_for("/documents/ask","POST")
    original=route.endpoint
    @wraps(original)
    def dialog(body,x_session_id):
        if body.summarize:return original(body,x_session_id)
        try:
            saved=store.load(x_session_id)
            snapshot=research.evidence.load(x_session_id,body.package_sha256)
        except KeyError:
            return original(body,x_session_id)
        company=snapshot["document"].get("company")
        plan=question_plan(body.question,saved["history"],body.package_sha256,company)
        action=plan["action"]
        if action=="original":return original(body,x_session_id)
        if action=="summary":return original(body.model_copy(update={"summarize":True}),x_session_id)
        usage={"known_llm_tokens":0,"provider_attempts":0,"unknown_usage_attempts":0,"retries_used":0}
        with registry.lease(x_session_id) as session:
            # Reauthorize under the lease; cannot reuse another chat's report.
            try:snapshot=research.evidence.load(x_session_id,body.package_sha256)
            except KeyError:raise HTTPException(404,"Session document unavailable") from None
            if action in {"conversation","clarify"}:
                return {"status":"non_research" if action=="conversation" else "clarification",
                        "message":plan["message"],"response":None,"orchestration":usage}
            if snapshot["status"]!="text_evidence_ready":
                return {"status":"clarification","message":"Upload a readable PDF first.","response":None,"orchestration":usage}
            session._clear_active()
            _,groups=research._plan_summary(snapshot)
            evidence=[x for batch in groups for x in batch]
            try:
                raw=authorized_pdf(research,x_session_id,snapshot)
                native=extract_native(raw,evidence)
            except (ValueError,OSError,RuntimeError):
                return {"status":"unavailable","intent":"document_research","message":"The original PDF could not be verified. Your saved chat remains intact.","response":None,"orchestration":usage}
            reuse_verified_actuals(saved["history"],snapshot,evidence,native)
            report_data=derive_report([],snapshot,native)
            for _,turn in reversed(saved["history"]):
                resp=turn.get("response") or {}
                if cache_valid(resp,snapshot):
                    report_data=resp["research_report"];evidence=resp["evidence"];break
            claims=[];missing=[]
            resolved=plan.get("question",body.question)
            if action=="financial":
                claim=answer_financial(plan["frame"],report_data["comparisons"],report_data.get("india_fiscal_calendar"))
                if claim:claims=[claim]
            elif action in {"overview","segments"}:
                # Native direct statements and verified report insights, not guesses.
                rows=[x for x in native["business"] if x["kind"]==action]
                if not rows:rows=native["business"]
                if not rows:rows=[x for x in report_data["insights"] if x["category"]=="business_and_segments"]
                claims=rows[:3]
                if action=="segments":missing=["The available passages may not list every product or business line."]
                # Native citations use the planned evidence, not cached report IDs.
                if rows and rows[0].get("kind") in {"overview","segments"}:
                    evidence=[x for batch in groups for x in batch]
            elif action=="highlights":
                claims=report_data["highlights"][:5]
                if len(claims)<5:missing=["Fewer than five distinct verified takeaways are available."]
            if not claims:
                # Do not send a clear uploaded-document question back through the intent classifier.
                # Retain retrieval, provider safeguards, verification and telemetry.
                from app.observability_v2 import timed_call
                if action in {"overview","segments"}:
                    resolved=f"What does {company or 'the company'} do? Describe its business, products and segments using only the uploaded PDF."
                response=timed_call("document_research_total",research.research,x_session_id,body.package_sha256,resolved,summarize=False)
                if action=="financial" and plan["frame"]["metric"]=="revenue" and plan["frame"]["operation"]=="growth":
                    from app.financial.document_calculation_v2 import calculate_document_revenue_growth
                    response["document_calculation"]=calculate_document_revenue_growth(resolved,response)
                status={"return_answer":"complete","return_partial_answer":"partial","clarification_response":"clarification","execution_failed":"failed"}.get(response["final_action"],"unavailable")
            else:
                ids={x["evidence_id"] for x in evidence}
                claims=[{"claim":x["claim"],"citations":x["citations"]} for x in claims if x.get("citations") and set(x["citations"])<=ids]
                cited={e for x in claims for e in x["citations"]}
                status=("partial" if missing else "complete") if claims else "unavailable"
                response={"question":resolved,"answer":{"status":"partial" if missing else "sufficient","claims":claims,"missing":missing} if claims else None,
                    "evidence":[x for x in evidence if x["evidence_id"] in cited],
                    "final_action":{"partial":"return_partial_answer","complete":"return_answer","unavailable":"stop_review_required"}[status],
                    "verification_status":"source_quotes_matched","llm_tokens":0,"embedding_tokens":0,"provider_attempts":0,"unknown_usage_attempts":0,"cache":{},
                    "document_research":{"package_sha256":body.package_sha256,"source":snapshot["document"]["source"],"native_text_only":True,"global_activation_authorized":False,"financial_facts_authorized":False}}
                if action=="financial" and claims:
                    response["financial_frame"]=plan["frame"]
                    frame=plan["frame"]
                    if frame["operation"]=="growth":
                        from decimal import Decimal, ROUND_HALF_UP
                        matches=[r for r in report_data["comparisons"] if r["metric"]==frame["metric"] and r["current_period"]==frame["period"] and r.get("prior_value") is not None and Decimal(r["prior_value"])>0 and r["unit"]!="%" and (not frame.get("basis") or frame["basis"]==r["basis"])]
                        if len(matches)==1:
                            r=matches[0]
                            growth=((Decimal(r["current_value"])-Decimal(r["prior_value"]))/Decimal(r["prior_value"])*100).quantize(Decimal(".01"),rounding=ROUND_HALF_UP)
                            if r.get("change_method")=="calculated":
                                response["document_calculation"]={"status":"calculated","metric":frame["metric"],"operation":"year_on_year_growth","current_period":r["current_period"],"previous_period":r["prior_period"],"current_value":r["current_value"],"previous_value":r["prior_value"],"unit":r["unit"],"growth_percent":str(growth),"citations":r["citations"],"method":"deterministic_calculation","financial_facts_authorized":False}
            if status in {"complete","partial"}:
                session._document_last={"package":body.package_sha256,"question":resolved,"summarize":False}
            return {"status":status,"intent":"document_research","resolved_question":resolved,"companies":[company],"response":response,"orchestration":usage}
    route.endpoint=dialog;route.dependant.call=dialog
    route=route_for("/research/chats","GET")
    old_list=route.endpoint
    @wraps(old_list)
    def listed():
        data=old_list()
        import json
        with store.connect() as db:
            inventory={row["chat_id"]:json.loads(row["documents_json"]) for row in db.execute("SELECT chat_id, documents_json FROM chats")}
        for item in data["chats"]:
            item["title"]=title_for(inventory.get(item["chat_id"],[]),item["title"])
        return data
    route.endpoint=listed;route.dependant.call=listed
    route=route_for("/research/chats/{chat_id}","GET")
    old_detail=route.endpoint
    @wraps(old_detail)
    def detail(chat_id):
        data=old_detail(chat_id);data["title"]=title_for(data["documents"],data["title"]);return data
    route.endpoint=detail;route.dependant.call=detail
    return api
