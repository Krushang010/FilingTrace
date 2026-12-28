
"""Financial Research Desk — Streamlit interface."""

import os
import pandas as pd
import streamlit as st

from app.ui_client import (
    BackendClient,
    Workspace,
    UIError,
    released_records,
    comparable_chart,
    public_comparison_details
)


def render_response(result):

    response = result.get("response") or {}
    answer = response.get("answer")

    released = response.get("final_action") in {
        "return_answer",
        "return_partial_answer"
    }

    if released and isinstance(answer, dict):

        if response["final_action"] == "return_partial_answer":
            st.warning("Partial answer — some evidence is unavailable.")

        for claim in answer.get("claims", []):
            st.text(
                claim["claim"]
                + "  ["
                + ", ".join(claim["citations"])
                + "]"
            )

        for missing in answer.get("missing", []):
            st.text(missing)

        rows = released_records(response)

        if rows:
            st.dataframe(pd.DataFrame(rows), hide_index=True)

            chart = comparable_chart(rows)

            if chart:
                st.caption(
                    f'{rows[0]["metric"]} ({rows[0]["unit"]})'
                    " — cited source values"
                )

                st.bar_chart(
                    pd.DataFrame(chart),
                    x="Period",
                    y="Value"
                )

        with st.expander("Cited evidence"):

            for evidence in response.get("evidence", []):

                meta = evidence.get("metadata", {})

                st.text(
                    f'{evidence["evidence_id"]} | '
                    f'{meta.get("source", "")} | '
                    f'PDF page(s): {meta.get("pages") or meta.get("page", "unknown")}'
                )

                st.text(evidence["text"])

    elif len(result.get("companies") or []) > 1 and response:

        st.subheader("Company comparison")

        st.json(
            public_comparison_details(response),
            expanded=True
        )

    else:
        st.text(
            response.get("clarification")
            or response.get("message")
            or result.get("message")
            or "No verified answer available. Clarify the question or source."
        )

    coverage = response.get("summary_coverage")

    if isinstance(coverage, dict) and "indexed_chunks" in coverage:
        st.caption(
            f'Indexed chunks processed: '
            f'{coverage["processed_chunks"]}/{coverage["indexed_chunks"]}. '
            "This is not proof of complete PDF coverage."
        )


def main():

    st.set_page_config(
        page_title="Financial Research Desk",
        layout="wide"
    )

    if "workspace" not in st.session_state:

        st.session_state.workspace = Workspace(
            BackendClient(
                int(os.environ.get("RAG_BACKEND_PORT", "8000"))
            )
        )

        st.session_state.chat_generation = 0

    workspace = st.session_state.workspace

    st.title("Financial Research Desk")
    st.caption("Source-grounded company research · Local workspace")

    with st.sidebar:

        st.subheader("Research session")

        if st.button("New chat", key="new_chat", type="primary"):

            try:
                workspace.new_chat()

                st.session_state.research_company = ""
                st.session_state.chat_generation += 1

            except UIError as error:
                st.error(str(error))

        company = st.text_input(
            "Company (optional)",
            key="research_company",
            placeholder="Exact company, or blank for a follow-up"
        )

        st.divider()
        st.subheader("Stage a PDF")

        generation = st.session_state.chat_generation

        with st.form(f"upload_form_{generation}"):

            file = st.file_uploader(
                "Financial document",
                type=["pdf"],
                key=f"pdf_{generation}"
            )

            issuer = st.text_input(
                "Document company",
                key=f"upload_company_{generation}"
            )

            kind = st.selectbox(
                "Document type",
                [
                    "rating_update",
                    "annual_report",
                    "investor_presentation",
                    "earnings_transcript",
                    "rating_withdrawal"
                ],
                key=f"kind_{generation}"
            )

            period = st.text_input(
                "Reporting period end",
                placeholder="YYYY-MM-DD",
                key=f"period_{generation}"
            )

            date = st.text_input(
                "Publication date",
                placeholder="YYYY-MM-DD",
                key=f"date_{generation}"
            )

            submitted = st.form_submit_button("Stage document")

        if submitted:

            try:
                if file is None or not issuer.strip():
                    raise UIError("Select a PDF and enter its company.")

                if file.size > 50 * 1024**2:
                    raise UIError("PDF exceeds 50 MiB.")

                receipt = workspace.upload(
                    file.name,
                    file.getvalue(),
                    {
                        "company": issuer.strip(),
                        "document_type": kind,
                        "document_period_end": period.strip(),
                        "publication_date": date.strip()
                    }
                )

                st.success(
                    "Staged — awaiting review. Not available for research."
                )

                if receipt["package_cache_hit"]:
                    st.caption("Reused cached processing.")

            except UIError as error:
                st.error(str(error))

        for item in workspace.uploads:
            st.text(item["source"])
            st.caption("Unverified · not searchable")

    prompt = st.chat_input(
        "Ask about company financials, sources or performance"
    )

    if prompt:

        try:
            with st.spinner("Researching indexed evidence..."):
                workspace.ask(prompt, company.strip() or None)

        except UIError as error:
            st.error(str(error))

    if not workspace.history:
        st.info(
            "Choose a company or include its name in your question. "
            "For a full indexed-document summary, use: "
            "Summarize document: filename.pdf"
        )

    for question, result in workspace.history:

        with st.chat_message("user"):
            st.text(question)

        with st.chat_message("assistant"):
            render_response(result)


if __name__ == "__main__":
    main()
