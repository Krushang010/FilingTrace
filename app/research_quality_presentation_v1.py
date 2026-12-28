"""Add cited two-period comparisons without replacing the existing report UI."""
import streamlit as st
from app.report_presentation_source_v3 import literal, citation_links, METRICS

def show_comparison(result, base, chat):
    response=result.get("response") or {}
    table=response.get("financial_comparison")
    if not isinstance(table,dict):return False
    periods=table.get("periods",[])
    package=(response.get("document_research") or {}).get("package_sha256")
    evidence={e["evidence_id"]:e for e in response.get("evidence",[]) if "evidence_id" in e}
    if len(periods)!=2:return False
    lines=["| Metric | Basis | "+literal(periods[0])+" | "+literal(periods[1])+" | Unit |",
           "|---|---|---:|---:|---|"]
    calculated=False
    used=set()
    for r in table.get("rows",[]):
        cells=r.get("cells",[])
        if len(cells)!=2:continue
        rendered=[]
        for c in cells:
            ids=c.get("citations") or []
            if c.get("value") is None or not ids or not set(ids)<=evidence.keys():
                rendered.append("Not verified");continue
            calc=c.get("method","").startswith("calculated")
            calculated|=calc
            used.update(ids)
            rendered.append(literal(c["value"])+(" (derived)" if calc else "")+" · "+citation_links(ids,evidence,base,chat,package))
        if rendered==["Not verified","Not verified"]:continue
        lines.append("| "+literal(METRICS.get(r["metric"],r["metric"].replace("_"," ").title()))+" | "+literal(r["basis"].capitalize())+" | "+" | ".join(rendered)+" | "+literal(r["unit"])+" |")
    if len(lines)==2:return False
    st.markdown("\n".join(lines))
    if calculated:st.caption("Derived cells use H1 minus Q2, from comparable cited amounts; they are not separately reported figures.")
    missing=(response.get("answer") or {}).get("missing") or []
    if missing:
        with st.expander("Answer limitations"):
            for message in missing:st.write(message)
    with st.expander("Supporting source passages"):
        for eid,e in evidence.items():
            if eid in used:
                st.markdown(citation_links([eid],evidence,base,chat,package))
                st.text(e.get("text",""))
    return True
