
"""Integrated conversational research session."""

import re
from threading import RLock

from app.orchestration.conversation import ConversationalResearchSession
from app.orchestration.document_summary import DocumentSummaryService


class ResearchSession:

    def __init__(
        self, application, *,
        history_limit=6,
        summary_options=None
    ):
        self._app = application
        self._history_limit = history_limit

        self._conversation = ConversationalResearchSession(
            application,
            history_limit=history_limit
        )

        self._summary = DocumentSummaryService(
            application,
            **dict(summary_options or {})
        )

        self._lock = RLock()

    def _reset_followup(self):
        self._conversation = ConversationalResearchSession(
            self._app,
            history_limit=self._history_limit
        )

    def plan_summary(self, company, source, *, source_sha256=None):
        return self._summary.plan(
            company,
            source,
            source_sha256=source_sha256
        )

    def summarize_document(self, company, source, *, source_sha256=None):

        with self._lock:
            self._reset_followup()

            return self._summary.summarize(
                company,
                source,
                source_sha256=source_sha256
            )

    def ask(self, question, *, company=None):

        if not isinstance(question, str) or not question.strip():
            raise ValueError("Question cannot be empty")

        question = question.strip()

        with self._lock:

            if not re.search(
                r"\b(?:summari[sz](?:e|ing|ation)|summary|summaries)\b",
                question,
                re.I
            ):
                return self._conversation.ask(
                    question,
                    company=company
                )

            self._reset_followup()

            match = re.fullmatch(
                r"summari[sz]e document:\s*([^\r\n]+)",
                question,
                re.I
            )

            if (
                not match
                or not isinstance(company, str)
                or not company.strip()
            ):
                return {
                    "status": "clarification_required",
                    "intent": "document_summary",
                    "resolved_question": question,
                    "companies": [],
                    "response": {
                        "answer": None,
                        "evidence": [],
                        "final_action": "clarification_response",
                        "clarification": (
                            "Select a company and use: "
                            "Summarize document: exact filename"
                        ),
                        "llm_tokens": 0,
                        "embedding_tokens": 0
                    }
                }

            response = self._summary.summarize(
                company,
                match.group(1).strip()
            )

            status = {
                "return_answer": "completed",
                "return_partial_answer": "completed",
                "clarification_response": "clarification_required",
                "stop_review_required": "review_required",
                "execution_failed": "failed"
            }[response["final_action"]]

            return {
                "status": status,
                "intent": "document_summary",
                "resolved_question": question,
                "companies": [company],
                "response": response
            }
