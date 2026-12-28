
"""Context-aware conversational resolution over verified research execution."""

import re
from difflib import SequenceMatcher

from app.orchestration.conversation import (
    ConversationalResearchSession,
    ResolvedQuery,
    _METRIC,
    _PERIOD,
    _SOURCE
)


_REPEAT = re.compile(
    r"(?:do it again|repeat|repeat that|repeat the previous answer|try again)[.!? ]*",
    re.I
)

_LOOKUP = re.compile(
    rf"(?:what was|what is|how much was|how much is)\s+"
    rf"(?:the\s+)?(?:(consolidated|standalone)\s+)?"
    rf"({_METRIC})(?:\s+of\s+(.+?))?[.!? ]*",
    re.I
)

_GROWTH_FOLLOWUP = re.compile(
    rf"(?:what about|how about|and)\s+(?:the\s+)?"
    rf"({_METRIC})\s+growth[.!? ]*",
    re.I
)


class ConversationalResearchSessionV2(ConversationalResearchSession):

    def __init__(self, application, history_limit=6):
        super().__init__(application, history_limit)
        self._selected_company = None

        short_names = {}

        for company in self._companies:
            short = company.split()[0].casefold()

            if len(short) >= 5:
                short_names.setdefault(short, set()).add(company)

        for alias, companies in short_names.items():
            if len(companies) == 1:
                company = next(iter(companies))

                if alias not in self._aliases:
                    self._aliases[alias] = company

    def reset(self):
        with self._lock:
            super().reset()
            self._selected_company = None

    def _match_company(self, name):
        name = re.sub(r"\s+", " ", name.strip().casefold())

        if name in self._aliases:
            return self._aliases[name]

        if len(name) < 8:
            return None

        scores = {}

        for alias, company in self._aliases.items():
            score = SequenceMatcher(None, name, alias).ratio()
            scores[company] = max(scores.get(company, 0), score)

        ranked = sorted(
            scores.items(),
            key=lambda item: item[1],
            reverse=True
        )

        if not ranked or ranked[0][1] < 0.88:
            return None

        if len(ranked) > 1 and ranked[0][1] - ranked[1][1] < 0.08:
            return None

        return ranked[0][0]

    def _resolve(self, question, company):
        previous = self._active

        if _REPEAT.fullmatch(question):
            if previous is None:
                return self._clarify(
                    "What would you like me to research again?"
                )

            if company is not None and previous.companies != (company,):
                return self._clarify(
                    "Please confirm which company's research to repeat."
                )

            return previous

        growth = _GROWTH_FOLLOWUP.fullmatch(question)

        if growth:
            if previous is not None and re.search(
                r"\bgrowth\b", previous.question, re.I
            ):
                return super()._resolve(
                    f"What about {growth.group(1)}?",
                    company
                )

            return self._clarify(
                "Which two reporting periods should I compare?"
            )

        lookup = _LOOKUP.fullmatch(question)

        if lookup and not re.search(rf"\b{_PERIOD}\b", question, re.I):
            requested_basis, metric, supplied_name = lookup.groups()

            target = company

            if supplied_name:
                matched = self._match_company(supplied_name)

                if matched is None:
                    return self._clarify(
                        "I could not match that company to the available knowledge base."
                    )

                if target is not None and target != matched:
                    return self._clarify(
                        "The selected company conflicts with your question."
                    )

                target = matched

            if previous is None or len(previous.companies) != 1:
                return self._clarify(
                    "Please specify the reporting period and accounting basis."
                )

            if target is not None and previous.companies != (target,):
                return self._clarify(
                    "Please specify the reporting period and accounting basis for this company."
                )

            if _SOURCE.search(previous.question):
                return self._clarify(
                    "Please confirm the original source restriction and reporting period."
                )

            periods = re.findall(
                _PERIOD, previous.question, re.I
            )

            bases = set(re.findall(
                r"\b(consolidated|standalone)\b",
                previous.question.casefold()
            ))

            basis = requested_basis or (
                next(iter(bases)) if len(bases) == 1 else None
            )

            if not periods or not basis:
                return self._clarify(
                    "Please specify the reporting period and accounting basis."
                )

            period = re.sub(r"\s+", "", periods[0]).upper()

            resolved = (
                f"What was the {basis} {metric.upper()} "
                f"in {period}?"
            )

            return ResolvedQuery(
                resolved,
                previous.companies,
                "single_company"
            )

        return super()._resolve(question, company)

    def ask(self, question, *, company=None):

        if (
            not isinstance(question, str)
            or not question.strip()
            or len(question) > 4000
            or (
                company is not None
                and (
                    not isinstance(company, str)
                    or company not in self._companies
                )
            )
        ):
            return super().ask(question, company=company)

        question = question.strip()

        with self._lock:

            if re.fullmatch(
                r"(?:hello|hi|hey)[.!? ]*", question, re.I
            ):
                return {
                    "status": "non_research",
                    "message": (
                        "Hello! How can I help with your financial research?"
                    ),
                    "response": None
                }

            if re.fullmatch(
                r"(?:thank you|thanks)[.!? ]*", question, re.I
            ):
                return {
                    "status": "non_research",
                    "message": "You're welcome!",
                    "response": None
                }

            if re.fullmatch(
                r"(?:who are you|what can you do|what are you)[.!? ]*",
                question, re.I
            ):
                return {
                    "status": "non_research",
                    "message": (
                        "I am a financial research assistant. "
                        "I analyse indexed company documents, "
                        "financial results and performance using cited evidence."
                    ),
                    "response": None
                }

            bare_name = (
                re.fullmatch(r"[a-z][a-z .&'-]{1,80}", question, re.I)
                and not re.match(
                    r"(?:what|how|who|when|where|why|compare|show|tell|"
                    r"do|repeat|try|and|summari[sz]e)\b",
                    question, re.I
                )
                and not re.fullmatch(_METRIC, question, re.I)
            )

            if bare_name:
                matched = self._match_company(question.rstrip("."))

                self._active = None
                self._selected_company = None

                if matched is None:
                    return self._clarify(
                        "I could not match that company to the available "
                        "knowledge base. Available companies: "
                        + ", ".join(sorted(self._companies))
                    )

                if company is not None and company != matched:
                    return self._clarify(
                        "The selected company conflicts with your question."
                    )

                self._selected_company = matched

                return self._clarify(
                    f"What would you like to know about {matched}?"
                )

            if (
                company is None
                and self._selected_company is not None
                and not self._mentioned(question)
                and not re.match(r"compare\b", question, re.I)
            ):
                company = self._selected_company

            self._selected_company = None

            return super().ask(question, company=company)
