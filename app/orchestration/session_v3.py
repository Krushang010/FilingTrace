"""Bounded, provenance-backed financial follow-up state."""

from dataclasses import dataclass
import re

from app.orchestration.conversation import (
    _METRIC, _PERIOD, _SOURCE
)

from app.orchestration.session_v2 import IntelligentResearchSession


def period(value):
    return re.sub(r"\s+", "", value).upper()


@dataclass(frozen=True)
class FinancialContext:

    company: str
    metric: str
    basis: str
    operation: str
    primary: str
    comparison: str | None = None


# Supported deterministic query patterns.

DIRECT = re.compile(
    rf"(?:what was|what is|how much was)\s+(?:the\s+)?"
    rf"(?:(?P<owner>.+?)['’]s\s+)?"
    rf"(?P<basis>consolidated|standalone)\s+"
    rf"(?P<metric>{_METRIC})(?:\s+(?P<op>growth|margin))?"
    rf"(?:\s+of\s+(?P<issuer>.+?))?\s+(?:in|for)\s+"
    rf"(?P<p1>{_PERIOD})"
    rf"(?:\s+(?:vs\.?|versus|compared with)\s+(?P<p2>{_PERIOD}))?",
    re.I
)

METRIC_CHANGE = re.compile(
    rf"(?:what about|how about|and)\s+(?:the\s+)?({_METRIC})"
    rf"(?:\s+(growth|amount|value))?",
    re.I
)

AMOUNT = re.compile(
    rf"(?:what was|what is|how much was|how much is)\s+"
    rf"(?:the\s+)?(?:actual\s+)?({_METRIC})"
    rf"(?:\s+(?:amount|value))?",
    re.I
)

PERIOD_CHANGE = re.compile(
    rf"(?:what was it|what is it|how much was it|what about it|and it)"
    rf"\s+(?:in|for)\s+({_PERIOD})",
    re.I
)

AMBIGUOUS_YEAR = re.compile(
    rf"(?:what about|how about|and)\s+(?:the\s+)?({_METRIC})"
    rf"[? .]+(?:of|in|for)\s+\d{{4}}",
    re.I
)


def question_for(metric, basis, operation, primary, comparison=None):

    suffix = "" if operation == "lookup" else f" {operation}"

    compare = f" compared with {comparison}" if comparison else ""

    return (
        f"What was the {basis} {metric.upper()}"
        f"{suffix} in {primary}{compare}?"
    )


class IntelligentResearchSessionV3(IntelligentResearchSession):

    def _reset_followup(self):
        super()._reset_followup()
        self.financial_context = None

    def _clear_active(self):
        super()._clear_active()
        self.financial_context = None

    def _clarify(self, message):

        result = self._conversation._clarify(message)

        result["orchestration"] = {
            "route": "clarification",
            "method": "deterministic",
            "known_llm_tokens": 0,
            "provider_attempts": 0,
            "retries_used": 0,
            "unknown_usage_attempts": 0
        }

        return result

    def _remember(self, result):

        # Remember interpretation, not generated answers
        # or financial values.

        self.financial_context = None

        response = result.get("response") or {}

        if (
            result.get("status") != "complete"
            or result.get("intent") != "single_company"
            or response.get("route") != "structured"
            or response.get("final_action") != "return_answer"
        ):
            return

        q = result.get("resolved_question", "")

        match = DIRECT.fullmatch(q.rstrip("?! ."))

        companies = result.get("companies", [])

        if not match or _SOURCE.search(q) or len(companies) != 1:
            return

        d = match.groupdict()

        company = companies[0]
        metric = d["metric"].lower()
        basis = d["basis"].lower()
        op = (d["op"] or "lookup").lower()
        primary = period(d["p1"])

        # Validate context against released financial provenance.

        records = response.get("provenance", [])

        if not records or any(
            r["company"] != company
            or r["metric"].lower() != metric
            or r["accounting_basis"].lower() != basis

            for r in records
        ):
            return

        periods = {period(r["period"]) for r in records}

        comparison = None

        if op == "growth" and len(periods) == 2 and primary in periods:

            comparison = next(iter(periods - {primary}))

            if d["p2"] and comparison != period(d["p2"]):
                return

        elif op != "lookup" or periods != {primary} or d["p2"]:
            return

        self.financial_context = FinancialContext(
            company,
            metric,
            basis,
            op,
            primary,
            comparison
        )

    def _dispatch(self, q, company):

        # Reuse the existing orchestration and research engine.

        result = super().ask(q, company=company)

        if result.get("status") != "non_research":
            self._remember(result)

        return result

    def ask(self, question, *, company=None):

        if (
            not isinstance(question, str)
            or not question.strip()
            or len(question) > 4000
        ):
            raise ValueError("Invalid question")

        if company is not None and (
            not isinstance(company, str)
            or company not in self._conversation._companies
        ):
            raise ValueError("Unsupported selected company")

        q = question.strip().rstrip("?! .")

        with self._lock:

            frame = self.financial_context

            if self._conversation._active is None:
                self.financial_context = frame = None

            # Explicit changes of company invalidate old context.

            if frame and company is not None and company != frame.company:

                self._clear_active()
                frame = None

            # Resolve complete financial questions.
            # Accept only known company aliases.

            direct = DIRECT.fullmatch(q)

            if direct and not _SOURCE.search(q):

                d = direct.groupdict()

                if d["owner"] and d["issuer"]:

                    self._clear_active()

                    return self._clarify(
                        "Please specify one company."
                    )

                name = d["owner"] or d["issuer"]

                target = company or (frame.company if frame else None)

                if name:

                    target = self._conversation._aliases.get(
                        name.strip().casefold()
                    )

                    if target is None or (company and target != company):

                        self._clear_active()

                        return self._clarify(
                            "Please specify a supported company "
                            "matching your question."
                        )

                if target:

                    resolved = question_for(
                        d["metric"],
                        d["basis"].lower(),
                        (d["op"] or "lookup").lower(),
                        period(d["p1"]),
                        period(d["p2"]) if d["p2"] else None
                    )

                    return self._dispatch(resolved, target)

            # Resolve contextual financial follow-ups.

            change = METRIC_CHANGE.fullmatch(q)
            amount = AMOUNT.fullmatch(q)
            shift = PERIOD_CHANGE.fullmatch(q)
            year = AMBIGUOUS_YEAR.fullmatch(q)

            if change or amount or shift or year:

                if not frame:

                    return self._clarify(
                        "Please specify the company, metric, "
                        "accounting basis and reporting period."
                    )

                if year:

                    return self._clarify(
                        "Do you mean the full fiscal year, a specific "
                        "fiscal quarter, or the calendar year? "
                        "Please specify the metric and fiscal period."
                    )

                metric = frame.metric
                op = frame.operation
                primary = frame.primary
                comparison = frame.comparison

                if change:

                    metric = change.group(1).lower()

                    requested = change.group(2)

                    if requested and requested.lower() in {"amount", "value"}:

                        op = "lookup"
                        comparison = None

                    elif (
                        requested
                        and requested.lower() == "growth"
                        and not comparison
                    ):

                        return self._clarify(
                            "Which two fiscal periods should I compare?"
                        )

                elif amount:

                    metric = amount.group(1).lower()
                    op = "lookup"
                    comparison = None

                elif shift:

                    if op != "lookup":

                        return self._clarify(
                            "Please specify both periods "
                            "for the growth comparison."
                        )

                    primary = period(shift.group(1))

                resolved = question_for(
                    metric,
                    frame.basis,
                    op,
                    primary,
                    comparison
                )

                return self._dispatch(resolved, frame.company)

            # Preserve existing behaviour for other intents.

            return self._dispatch(question, company)

