"""Existing V2 report generation detached from app construction. No new provider or storage."""
from copy import deepcopy
from types import SimpleNamespace
from app.research_report_backend_v2 import authorized_pdf, REGEN, LOG
from app.research_report_v2 import MAP_PROMPT, validate_items, verified_items, derive_report, cache_valid, reuse_verified_actuals
from app.report_native_facts import extract_native
from app.generation.gateway import ModelGateway
from app.resilience import RequestRetryProvider

def direct_report(research, store, session_id, package_sha256, question):
    application=research.app
    original=research.research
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
        rejected=0
        verified=[]
        completed=[]
        processed=0
        error=None
        limited=0
        attempted_verifications=0
        seen=set()
        try:
            transport=RequestRetryProvider(application._provider_factory(),wait=application._retry_wait)
            gateway=ModelGateway(transport,application.resources.settings)
            for i,batch in enumerate(groups,1):
                attempted_batches+=1
                raw,_=gateway.call_json(MAP_PROMPT, {"document_type":snapshot["document"].get("document_type"),
                    "passages":[{"evidence_id":x["evidence_id"],"page":x["metadata"]["page"],"text":x["text"]} for x in batch]},
                    stage="financial_report_map")
                processed+=len(batch)
                items,bad,complete=validate_items(raw,batch)
                rejected+=bad
                selected=[]
                for x in items:
                    key=(x["kind"],x["claim"].casefold())
                    if key not in seen:
                        selected.append(x);seen.add(key)
                # Verify one batch at a time. No global 48-item truncation,
                # and a later provider interruption cannot erase checked batches.
                if selected:
                    attempted_verifications+=1
                    checks,bad=verified_items(gateway,selected)
                    verified.extend(checks)
                    rejected+=bad
                    complete=complete and bad==0
                if complete:completed.append(i)
        except Exception as exc:
            LOG.warning("Financial report generation did not finish: %s",type(exc).__name__)
            error=type(exc).__name__
        telemetry=application._execution_telemetry(SimpleNamespace(gateway=gateway) if gateway is not None else None,transport)
        tokens=telemetry["known_llm_tokens"]
        accounting={"llm_tokens":tokens,"embedding_tokens":0}
        try:
            application._validate_accounting(accounting,telemetry)
        except Exception:
            error="AccountingContractFailure"
            verified=[]
        common={"question":question,**accounting,"provider_attempts":telemetry["total_attempts"],
                "unknown_usage_attempts":telemetry["unknown_usage_attempts"],"cache":{},
                "document_research":{"package_sha256":package_sha256,"source":snapshot["document"]["source"],
                  "native_text_only":True,"global_activation_authorized":False,"financial_facts_authorized":False}}
        if (error or telemetry["unknown_usage_attempts"]) and not native["rows"] and not verified:
            return dict(common,answer=None,evidence=[],final_action="execution_failed",
                        verification_status="not_completed",llm_tokens=None,
                        message="Report could not complete safely. Your document and chats remain saved. Check provider budget and monitoring.",
                        failure_code=error or "UnknownProviderUsage")
        if telemetry["unknown_usage_attempts"]: verified=[]
        report_data=derive_report(verified,snapshot,native)
        all_evidence={x["evidence_id"]:x for batch in groups for x in batch}
        public_items=report_data["comparisons"]+report_data["insights"]+report_data["periods"]
        cited={e for x in public_items for e in x["citations"]}
        claims=[{"claim":x["claim"],"category":x["category"],"citations":x["citations"]} for x in public_items]
        limitations=list(native["notices"])
        if error or telemetry["unknown_usage_attempts"]:
            common["llm_tokens"]=None if telemetry["unknown_usage_attempts"] else tokens
            limitations.append("Semantic report generation did not finish; only completed independently checked batches and source facts are shown.")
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
        info.update(processed_chunks=processed,verified_batches=represented,represented_batches=represented,
                    released_claims=len(claims),rejected_items=rejected,actual_map_calls=attempted_batches,
                    actual_verification_calls=attempted_verifications,maximum_model_calls=2*len(groups),report_cache_hit=False,native_text_only=True,layout_verified=False,
                    original_pdf_completeness_verified=False,unreadable_text_pages=snapshot["unreadable_text_pages"])
        return dict(common, answer={"status":"partial" if limitations else "sufficient","claims":claims,"missing":limitations},
                    evidence=[all_evidence[e] for e in all_evidence if e in cited],
                    final_action="return_partial_answer" if limitations else "return_answer",
                    verification_status="synthesis_claims_verified" if verified else "source_quotes_matched",summary_coverage=info,research_report=report_data)
    return report(session_id,package_sha256,question,summarize=True)
