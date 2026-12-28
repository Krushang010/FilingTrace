
"""Bounded intent routing for the financial research assistant."""

import re
from dataclasses import dataclass


CAPABILITIES = (
    "I am your financial research assistant. I can analyse "
    "financial documents, summarize reports, explain financial results, "
    "compare supported companies and answer evidence-grounded questions. "
    "I do not have live market data or web-search access."
)

OUT_OF_SCOPE = (
    "I specialize in financial research and document analysis. "
    "How can I help with those topics?"
)

EXTERNAL_UNAVAILABLE = (
    "Live market data and web search are not available. "
    "I can research information contained in the available documents."
)

ALLOWED_SEMANTIC_INTENTS = frozenset({
    "research",
    "followup",
    "summary",
    "capabilities",
    "out_of_scope",
    "external_data",
    "clarification"
})


@dataclass(frozen=True)
class IntentDecision:
    route: str
    method: str
    message: str | None = None


class FinancialIntentRouter:

    def __init__(self, semantic_classifier=None):
        if semantic_classifier is not None and not callable(
            semantic_classifier
        ):
            raise ValueError("Invalid semantic classifier")

        self._classifier = semantic_classifier

    def _authorize(self, intent, method, attachment_status):

        if intent == "capabilities":
            return IntentDecision(
                "conversation", method, CAPABILITIES
            )

        if intent == "out_of_scope":
            return IntentDecision(
                "out_of_scope", method, OUT_OF_SCOPE
            )

        if intent == "external_data":
            return IntentDecision(
                "external_unavailable",
                method,
                EXTERNAL_UNAVAILABLE
            )

        if intent in ("research", "followup", "summary"):

            if attachment_status in ("pending", "failed"):
                return IntentDecision(
                    "document_not_ready",
                    method,
                    "The attached document is not ready for research. "
                    "Complete document processing or remove the attachment."
                )

            if intent == "summary":
                return IntentDecision("document_summary", method)

            if attachment_status == "ready":
                return IntentDecision("document_research", method)

            return IntentDecision("research", method)

        return IntentDecision(
            "clarification",
            method,
            "Please clarify what financial information "
            "or document you would like to research."
        )

    def route(
        self,
        question,
        *,
        has_context=False,
        attachment_status="none",
        company_aliases=()
    ):

        if (
            not isinstance(question, str)
            or not question.strip()
            or len(question) > 4000
        ):
            raise ValueError("Invalid question")

        if attachment_status not in {
            "none", "pending", "ready", "failed"
        }:
            raise ValueError("Invalid attachment status")

        q = question.strip()
        normalized = q.casefold().rstrip(".!?").strip()

        # Direct conversational responses

        if normalized in {"hello", "hi", "hey", "good morning"}:
            return IntentDecision(
                "conversation",
                "deterministic",
                "Hello! " + CAPABILITIES
            )

        if normalized in {"thanks", "thank you"}:
            return IntentDecision(
                "conversation",
                "deterministic",
                "You're welcome!"
            )

        if normalized in {
            "who are you",
            "what are you",
            "what can you do",
            "how can you help me",
            "what are your capabilities"
        }:
            return self._authorize(
                "capabilities", "deterministic", attachment_status
            )

        # Explicit unsupported capability requests.
        # These rules are early checks, not a security boundary.

        if re.search(
            r"\b(?:search the web|browse the internet|"
            r"live stock price|real.time market data)\b",
            normalized
        ) or (
            re.search(r"\b(?:stock price|share price)\b", normalized)
            and re.search(r"\b(?:today|current|live|now)\b", normalized)
        ):
            return self._authorize(
                "external_data", "deterministic", attachment_status
            )

        if re.fullmatch(
            r"(?:tell me a joke|write a poem|"
            r"write a python game|what is the weather(?: today)?)",
            normalized
        ):
            return self._authorize(
                "out_of_scope", "deterministic", attachment_status
            )

        # Explicit summary requests

        if re.fullmatch(
            r"summari[sz]e document:\s*[^\r\n]+",
            q,
            re.I
        ):
            return self._authorize(
                "summary", "deterministic", attachment_status
            )

        if normalized in {
            "summarize",
            "summarise",
            "summarize this",
            "summarise this",
            "summarize this document",
            "summarise this document",
            "summarize this pdf",
            "summarise this pdf"
        }:

            if attachment_status == "none" and not has_context:
                return IntentDecision(
                    "clarification",
                    "deterministic",
                    "Please attach a PDF or identify an indexed document."
                )

            return self._authorize(
                "summary", "deterministic", attachment_status
            )

        # Known company selection and simple follow-ups

        aliases = {
            str(alias).strip().casefold()
            for alias in company_aliases
        }

        if normalized in aliases or re.fullmatch(
            r"(?:do it again|repeat|repeat that|try again|"
            r"(?:what about|how about|and)\s+(?:the\s+)?"
            r"(?:revenue|ebitda|pat|eps)(?:\s+growth)?|"
            r"what was the (?:revenue|ebitda|pat|eps))",
            normalized
        ):
            return self._authorize(
                "followup", "deterministic", attachment_status
            )

        # Explicit structured financial queries

        period = r"(?:q[1-4]\s*|h[12]\s*)?fy\s*\d{2}"

        company_pattern = "|".join(
            re.escape(alias)
            for alias in sorted(aliases, key=len, reverse=True)
            if alias
        )

        company_part = (
            rf"(?:\s+of\s+(?:{company_pattern}))?"
            if company_pattern else ""
        )

        if re.fullmatch(
            rf"(?:what was|what is|how much was)\s+"
            rf"(?:the\s+)?(?:consolidated|standalone)\s+"
            rf"(?:revenue|ebitda|pat|eps)"
            rf"(?:\s+(?:growth|margin))?"
            rf"{company_part}"
            rf"\s+(?:in|for)\s+{period}"
            rf"(?:\s+(?:vs\.?|versus|compared with)\s+{period})?",
            normalized,
            re.I
        ):
            return self._authorize(
                "research", "deterministic", attachment_status
            )

        # Semantic fallback.
        # Its output is untrusted and must pass the route allowlist.

        if self._classifier is None:
            return self._authorize(
                "clarification", "fallback_disabled", attachment_status
            )

        try:
            intent = self._classifier(q, has_context=has_context)
        except Exception:
            return self._authorize(
                "clarification", "classifier_failure", attachment_status
            )

        if (
            not isinstance(intent, str)
            or intent not in ALLOWED_SEMANTIC_INTENTS
        ):
            return self._authorize(
                "clarification", "invalid_classifier_output",
                attachment_status
            )

        return self._authorize(
            intent, "semantic", attachment_status
        )
