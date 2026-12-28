"""Resolve financial references from durable, cited research history."""

import re
import json

from app.orchestration.conversation import _METRIC, _SOURCE


METRIC = re.compile(
    rf"\b({_METRIC})\b",
    re.I
)

PERIOD = re.compile(
    r"\b(?:(H[12]|Q[1-4])\s*)?"
    r"FY\s*(20\d{2}|\d{2})\b",
    re.I
)

PART = re.compile(
    r"\b(H[12]|Q[1-4])\b",
    re.I
)

QUOTE_PERIOD = re.compile(
    r"\b(first|second)\s+half\s+of\s+"
    r"(?:the\s+)?financial\s+year\s+"
    r"(20\d{2}|\d{2})\b",
    re.I
)

METRIC_CHANGE = re.compile(
    rf"(?:what about|how about|and)\s+"
    rf"(?:the\s+)?({_METRIC})"
    rf"(?:\s+(growth|margin|amount|value))?",
    re.I
)

PRONOUN_PERIOD = re.compile(
    r"(?:what was it|what is it|how much was it|"
    r"how much is it|what about it|and it)"
    r"\s+(?:in|for)\s+(.+)",
    re.I
)

PREVIOUS_PERIOD = re.compile(
    r"(?:the\s+)?(?:previous|prior|last)\s+"
    r"(H[12]|Q[1-4]|FY|fiscal year)",
    re.I
)


def fiscal_year(value):

    year = int(value)

    return year + 2000 if year < 100 else year


def explicit_period(text):

    matches = {
        (
            (match.group(1) or "").upper(),
            fiscal_year(match.group(2))
        )
        for match in PERIOD.finditer(text)
    }

    if len(matches) != 1:
        return None

    return next(iter(matches))


def format_period(period):

    part, year = period

    return f"{part} FY{year % 100:02d}".strip()


def financial_question(frame):

    operation = frame["operation"]

    suffix = (
        ""
        if operation == "amount"
        else f" {operation}"
    )

    basis = (
        f'{frame["basis"]} '
        if frame.get("basis")
        else ""
    )

    return (
        f'What was the {basis}{frame["metric"].upper()}'
        f'{suffix} in {format_period(frame["period"])}?'
    )


def resolve(question, frame):

    q = question.strip().rstrip("?! .")

    metric_change = METRIC_CHANGE.fullmatch(q)
    period_change = PRONOUN_PERIOD.fullmatch(q)

    if not metric_change and not period_change:

        return {
            "action": "unchanged",
            "question": question
        }

    if frame is None:

        return {
            "action": "clarification",
            "question": question,
            "message": (
                "Which financial metric and reporting period "
                "would you like to research?"
            )
        }

    updated = dict(frame)

    if metric_change:

        updated["metric"] = (
            metric_change.group(1).lower()
        )

        operation = metric_change.group(2)

        if operation:

            updated["operation"] = (
                "amount"
                if operation.lower() in {"amount", "value"}
                else operation.lower()
            )

    else:

        requested = period_change.group(1)

        period = explicit_period(requested)

        if period is not None:

            updated["period"] = period

        else:

            previous = PREVIOUS_PERIOD.fullmatch(requested)

            if previous is None:

                return {
                    "action": "clarification",
                    "question": question,
                    "message": (
                        "Which fiscal quarter or half-year "
                        "do you mean?"
                    )
                }

            part, year = frame["period"]

            requested_part = previous.group(1).upper()

            if requested_part in {"FY", "FISCAL YEAR"}:
                requested_part = ""

            if requested_part != part:

                return {
                    "action": "clarification",
                    "question": question,
                    "message": (
                        "Please specify the reporting period "
                        "more precisely."
                    )
                }

            updated["period"] = (
                requested_part,
                year - 1
            )

    return {
        "action": "rewrite",
        "question": financial_question(updated),
        "frame": updated
    }


def cited_text(response):

    if response.get("verification_status") != "source_quotes_matched":
        return ""

    evidence = {
        item["evidence_id"]
        for item in response.get("evidence", [])
        if isinstance(item, dict)
        and item.get("evidence_id")
    }

    answer = response.get("answer") or {}

    claims = answer.get("claims", [])

    quotes = []

    for claim in claims:

        citations = set(claim.get("citations", []))

        if citations and citations.issubset(evidence):

            quotes.append(
                str(claim.get("claim", ""))
            )

    return "\n".join(quotes)


def context_from_result(result, previous=None):

    question = result.get("resolved_question") or ""

    if not question or _SOURCE.search(question):
        return None

    response = result.get("response") or {}

    quotes = cited_text(response)

    if not quotes:
        return None

    interpretation = resolve(
        question,
        previous
    )

    if interpretation["action"] == "rewrite":

        question = interpretation["question"]

    elif interpretation["action"] == "clarification":

        return None

    metrics = {
        match.group(1).lower()
        for match in METRIC.finditer(question)
    }

    if len(metrics) != 1:
        return None

    metric = next(iter(metrics))

    if not re.search(
        rf"\b{re.escape(metric)}\b",
        quotes,
        re.I
    ):
        return None

    period = explicit_period(question)

    if period is None:

        parts = {
            match.group(1).upper()
            for match in PART.finditer(question)
        }

        anchors = {
            (
                "H1" if match.group(1).lower() == "first"
                else "H2",
                fiscal_year(match.group(2))
            )
            for match in QUOTE_PERIOD.finditer(quotes)
        }

        matching_anchors = {
            anchor
            for anchor in anchors
            if anchor[0] in parts
        }

        if len(matching_anchors) == 1:

            period = next(iter(matching_anchors))

        elif (
            len(parts) == 1
            and previous is not None
            and previous["period"][0] in parts
        ):

            period = previous["period"]

    if period is None:
        return None

    part, year = period

    # Require the cited answer to support the period type.
    if part and not re.search(
        rf"\b{part}\b",
        quotes,
        re.I
    ):

        anchors = {
            (
                "H1" if m.group(1).lower() == "first"
                else "H2",
                fiscal_year(m.group(2))
            )
            for m in QUOTE_PERIOD.finditer(quotes)
        }

        if period not in anchors:
            return None

    operations = re.findall(
        r"\b(growth|margin)\b",
        question,
        re.I
    )

    if len(set(x.lower() for x in operations)) > 1:
        return None

    basis = re.search(
        r"\b(consolidated|standalone)\b",
        question,
        re.I
    )

    return {
        "metric": metric,
        "period": period,
        "operation": (
            operations[0].lower()
            if operations
            else "amount"
        ),
        "basis": (
            basis.group(1).lower()
            if basis
            else None
        )
    }


def find_result(value, depth=0):

    if depth > 6:
        return None

    if isinstance(value, str):

        if value.lstrip().startswith("{"):

            try:
                value = json.loads(value)
            except ValueError:
                return None

    if isinstance(value, dict):

        if (
            "status" in value
            and "response" in value
            and (
                "intent" in value
                or "resolved_question" in value
            )
        ):

            return value

        for child in value.values():

            found = find_result(child, depth + 1)

            if found is not None:
                return found

    elif isinstance(value, (list, tuple)):

        for child in value:

            found = find_result(child, depth + 1)

            if found is not None:
                return found

    return None


def frame_from_history(state, package):

    turns = state.get("turns")

    if turns is None:
        turns = state.get("history")

    if not isinstance(turns, list):

        raise ValueError(
            "Unexpected durable history contract"
        )

    frame = None

    for turn in turns:

        result = find_result(turn)

        if result is None:
            continue

        status = result.get("status")

        if status == "non_research":
            continue

        response = result.get("response") or {}

        scope = response.get("document_research") or {}

        source_package = scope.get("package_sha256")

        if source_package and source_package != package:

            frame = None
            continue

        if result.get("intent") != "document_research":

            frame = None
            continue

        if status not in {"complete", "partial"}:

            # Preserve a prior successful financial context
            # when a recognized reference could not be answered.

            q = (
                result.get("resolved_question") or ""
            ).strip().rstrip("?! .")

            if not (
                METRIC_CHANGE.fullmatch(q)
                or PRONOUN_PERIOD.fullmatch(q)
            ):

                frame = None

            continue

        if source_package != package:

            frame = None
            continue

        frame = context_from_result(
            result,
            frame
        )

    return frame
