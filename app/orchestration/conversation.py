"""Bounded session memory and dispatch over the verified application."""

from collections import deque
from dataclasses import dataclass
from threading import RLock
import re

from app.orchestration.routing import FROZEN_COMPANY_ALIASES
from app.retrieval.knowledge_access import SourceScope


@dataclass(frozen=True)
class ResolvedQuery:
    question: str
    companies: tuple
    intent: str


_METRIC = r"revenue|ebitda|pat|eps"
_PERIOD = r"(?:Q[1-4]\s*|H[12]\s*)?FY\s*[0-9]{2}"

_FOLLOWUP = re.compile(
    rf"(?:what about|how about|and)\s+(?:the\s+)?({_METRIC})\s*\??",
    re.I
)

_COMPARE = re.compile(
    r"compare\s+(.+?)(?:\s*:\s*|\s+on\s+)(.+)",
    re.I | re.S
)

_FINANCIAL = re.compile(
    rf"(consolidated|standalone)\s+({_METRIC})(?:\s+(growth|margin))?\s+(?:in|for)\s+"
    rf"({_PERIOD})(?:\s+(?:vs\.?|versus|compared with)\s+({_PERIOD}))?\s*\??",
    re.I
)

_DIRECT = re.compile(
    rf"\b(?:what was|what is|how much was)\s+(?:the\s+)?"
    rf"(?:(?:consolidated|standalone)\s+)?(?:{_METRIC})\b",
    re.I
)

_NEUTRAL_LOOKUP = re.compile(
    rf"(?:what was|what is|how much was)\s+(?:the\s+)?"
    rf"(?:(?:consolidated|standalone)\s+)?(?:{_METRIC})\s+(?:in|for)\s+"
    rf"{_PERIOD}\s*\??",
    re.I
)

_SOURCE = re.compile(
    r"\b(?:only|solely|exclusively|pages?|slides?|annual report|investor presentation|"
    r"earnings call|conference call|transcript|rating)\b",
    re.I
)


class ConversationalResearchSession:

    def __init__(self, application, history_limit=6):

        if type(history_limit) is not int or not 1 <= history_limit <= 20:
            raise ValueError("Invalid working-memory limit")

        self._app = application
        self._companies = frozenset(application._companies)
        self._aliases = {}

        for company in self._companies:

            for name in (company, *FROZEN_COMPANY_ALIASES.get(company, ())):

                alias = name.casefold()

                if alias in self._aliases and self._aliases[alias] != company:
                    raise ValueError("Ambiguous company alias")

                self._aliases[alias] = company

        self._history = deque(maxlen=history_limit)
        self._active = None
        self._lock = RLock()

    def history(self):

        with self._lock:
            return tuple(self._history)

    def reset(self):

        with self._lock:
            self._history.clear()
            self._active = None

    def _mentioned(self, question):

        return {
            company
            for alias, company in self._aliases.items()
            if re.search(r"\b" + re.escape(alias) + r"\b", question, re.I)
        }

    @staticmethod
    def _clarify(message):

        return {
            "status": "clarification",
            "message": message,
            "response": None
        }

    @staticmethod
    def _plan(question):

        match = _FINANCIAL.fullmatch(question)

        if not match:
            return None

        basis, metric, operation, p1, p2 = match.groups()

        operation = operation.lower() if operation else "lookup"

        periods = tuple(
            re.sub(r"\s+", "", p).upper()
            for p in (p1, p2)
            if p
        )

        if len(periods) != (2 if operation == "growth" else 1):
            raise ValueError("Incompatible number of financial periods")

        if operation == "margin" and metric.lower() not in ("ebitda", "pat"):
            raise ValueError("Unsupported margin metric")

        return dict(
            operation=operation,
            metric=metric.lower(),
            basis=basis.lower(),
            periods=periods
        )

    def _resolve(self, question, company):

        previous = self._active

        # Resolve supported metric-only follow-ups without changing source scope.

        follow = _FOLLOWUP.fullmatch(question)

        if follow:

            if previous is None or (
                company is not None
                and previous.companies != (company,)
            ):
                return self._clarify(
                    "Please specify the company and reporting period."
                )

            pattern = rf"\b(?:{_METRIC})\b"

            if (
                len(re.findall(pattern, previous.question, re.I)) != 1
                or not re.search(rf"\b{_PERIOD}\b", previous.question, re.I)
                or (
                    previous.intent != "financial_comparison"
                    and not _DIRECT.search(previous.question)
                )
            ):
                return self._clarify(
                    "Please specify the financial metric, period and source."
                )

            resolved = re.sub(
                pattern, follow.group(1).upper(),
                previous.question, flags=re.I
            )

            return ResolvedQuery(
                resolved, previous.companies, previous.intent
            )

        # Explicit multi-company intent and deterministic tool selection.

        comparison = _COMPARE.fullmatch(question)

        if comparison:

            names, query = comparison.groups()

            parts = re.split(
                r"\s*,\s*|\s+(?:and|with|versus|vs\.?)\s+",
                names, flags=re.I
            )

            companies = tuple(
                self._aliases.get(p.strip().casefold())
                for p in parts
            )

            if (
                company is not None
                or not 2 <= len(companies) <= 4
                or None in companies
                or len(set(companies)) != len(companies)
                or not query.strip()
                or self._mentioned(query)
            ):
                return self._clarify(
                    "Specify distinct companies before ':' and a shared question after it."
                )

            query = query.strip()

            try:
                plan = self._plan(query)

            except ValueError:
                return self._clarify(
                    "Specify a valid metric, accounting basis and comparable periods."
                )

            return ResolvedQuery(
                query,
                companies,
                "financial_comparison" if plan is not None else "company_sections"
            )

        # Resolve a single company or request clarification.

        mentioned = self._mentioned(question)

        if len(mentioned) > 1 or re.match(r"\bcompare\b", question, re.I):

            return self._clarify(
                "Use 'Compare Company A and Company B: your shared question'."
            )

        if mentioned and company is not None and company not in mentioned:

            return self._clarify(
                "Selected company conflicts with the question."
            )

        if re.match(
            r"(?:what about|how about|and\b|it\b|they\b|that\b)",
            question, re.I
        ):
            return self._clarify(
                "Please specify the requested metric or question more explicitly."
            )

        if mentioned:

            companies = (next(iter(mentioned)),)

        elif company is not None:

            companies = (company,)

        elif previous is not None and len(previous.companies) == 1:

            if _SOURCE.search(previous.question):

                return self._clarify(
                    "Please confirm the company and source restriction, or use an explicit metric follow-up."
                )

            if not _NEUTRAL_LOOKUP.fullmatch(question):

                return self._clarify(
                    "Specify the company, or use a complete metric-and-period question."
                )

            companies = previous.companies

        else:

            return self._clarify(
                "Which company would you like to research?"
            )

        return ResolvedQuery(question, companies, "single_company")

    def ask(self, question, *, company=None):

        if (
            not isinstance(question, str)
            or not question.strip()
            or len(question) > 4000
        ):
            raise ValueError("Require a non-empty question within 4000 characters")

        if company is not None and (
            not isinstance(company, str)
            or company not in self._companies
        ):
            raise ValueError("Unsupported selected company")

        question = question.strip()

        with self._lock:

            if re.fullmatch(
                r"(?:hello|hi|hey|thank you|thanks)[.!? ]*",
                question, re.I
            ):
                return {
                    "status": "non_research",
                    "message": "Ask a financial research question.",
                    "response": None
                }

            if re.match(
                r"(?:tell me a joke|what is the weather|write a poem)\b",
                question, re.I
            ):
                self._active = None

                return {
                    "status": "out_of_scope",
                    "message": "This session supports financial research.",
                    "response": None
                }

            resolved = self._resolve(question, company)

            # Prevent failed turns from reviving an older company context.

            self._active = None

            if isinstance(resolved, dict):
                return resolved

            if resolved.intent == "single_company":

                response = self._app.ask(
                    resolved.question,
                    resolved.companies[0]
                )

                action = response.get("final_action")

                status = (
                    "complete"
                    if action == "return_answer" and response.get("answer") is not None
                    else "partial"
                    if action == "return_partial_answer" and response.get("answer") is not None
                    else "clarification"
                    if action == "clarification_response"
                    else "unavailable"
                )

            elif resolved.intent == "financial_comparison":

                try:

                    plan = self._plan(resolved.question)

                    if plan is None:
                        return self._clarify(
                            "Specify an explicit financial comparison plan."
                        )

                    response = self._app.ask_financial_comparison(
                        [SourceScope(c) for c in resolved.companies],
                        **plan
                    )

                except ValueError:

                    return self._clarify(
                        "Financial calculation unavailable or incompatible."
                    )

                status = response["status"]

            else:

                response = self._app.ask_comparison(
                    resolved.question,
                    list(resolved.companies)
                )

                status = response["status"]

            # Remember request context, not generated answers or evidence.

            if status in ("complete", "partial"):

                self._history.append(resolved)
                self._active = resolved

            return {
                "status": status,
                "intent": resolved.intent,
                "resolved_question": resolved.question,
                "companies": list(resolved.companies),
                "response": response
            }
