"""Bounded YoY revenue calculation from source-matched quotations."""

import re

from decimal import Decimal, localcontext, ROUND_HALF_UP

from app.financial.service import calculate_financial_167
from app.orchestration.document_research import normalize_text


NUMBER = r"([0-9][0-9,]*(?:\.[0-9]+)?)"

PERIOD = re.compile(
    r"\b(H[12])\s*FY\s*(20\d{2}|\d{2})\b",
    re.I
)

ANCHOR = re.compile(
    r"\b(first|second)\s+half\s+of\s+"
    r"(?:the\s+)?financial\s+year\s+(20\d{2}|\d{2})\b",
    re.I
)

REVENUE_PAIR = re.compile(
    r"\brevenue\s+from\s+operations\s+for\s+the\s+"
    r"(first|second)\s+half\s+of\s+"
    r"(?:this|the current)\s+(?:financial\s+)?year\s+"
    r"(?:stood\s+at|was)\s+INR\s*" + NUMBER +
    r"\s+crores?\s*,?\s*"
    r"(?:which\s+is\s+)?"
    r"(?:significantly\s+)?"
    r"(higher|lower)\s+than\s+(?:the\s+)?INR\s*" + NUMBER +
    r"\s+crores?\s+(?:registered|reported)\s+"
    r"in\s+(H[12])\s+of\s+the\s+previous\s+financial\s+year",
    re.I
)


def fiscal_year(value):

    year = int(value)

    return year + 2000 if year < 100 else year


def unavailable(message):

    return {
        "status": "unavailable",
        "reason": message
    }


def supported_question(question):

    return (
        bool(re.search(r"\brevenue\b", question, re.I))
        and bool(re.search(r"\bgrowth\b", question, re.I))
        and bool(PERIOD.search(question))
        and not bool(re.search(
            r"\b(?:ebitda|pat|eps|margin|consolidated|"
            r"standalone|why|drivers|forecast|guidance)\b",
            question,
            re.I
        ))
    )


def calculate_document_revenue_growth(question, response):

    if not supported_question(question):

        return unavailable(
            "Require an explicit supported revenue-growth question."
        )

    periods = {
        (
            match.group(1).upper(),
            fiscal_year(match.group(2))
        )
        for match in PERIOD.finditer(question)
    }

    if len(periods) != 1:

        return unavailable(
            "Ambiguous reporting period."
        )

    requested_part, requested_year = next(iter(periods))

    if response.get("verification_status") != "source_quotes_matched":

        return unavailable(
            "Source-matched evidence is required."
        )

    if response.get("final_action") not in {
        "return_answer",
        "return_partial_answer"
    }:

        return unavailable(
            "Source-matched research evidence is required."
        )

    evidence = {
        item["evidence_id"]: item
        for item in response.get("evidence", [])
        if item.get("evidence_id")
    }

    answer = response.get("answer") or {}

    candidates = {}

    for claim in answer.get("claims", []):

        quote = normalize_text(
            str(claim.get("claim", ""))
        )

        if not quote:
            continue

        citations = claim.get("citations") or []

        if not citations or not all(
            citation in evidence
            for citation in citations
        ):
            continue

        for citation in citations:

            source = normalize_text(
                evidence[citation]["text"]
            )

            # The operand-containing quote must exist
            # in the cited underlying source.
            if quote not in source:
                continue

            anchors = {
                (
                    "H1" if match.group(1).lower() == "first"
                    else "H2",
                    fiscal_year(match.group(2))
                )
                for match in ANCHOR.finditer(source)
            }

            if anchors != {
                (requested_part, requested_year)
            }:
                continue

            for match in REVENUE_PAIR.finditer(quote):

                half, current, direction, previous, previous_half = (
                    match.groups()
                )

                current_half = (
                    "H1" if half.lower() == "first"
                    else "H2"
                )

                if (
                    current_half != requested_part
                    or previous_half.upper() != requested_part
                ):
                    continue

                current = Decimal(
                    current.replace(",", "")
                )

                previous = Decimal(
                    previous.replace(",", "")
                )

                # Validate the direction stated by the source.
                if direction.lower() == "higher":

                    if current <= previous:
                        continue

                elif current >= previous:
                    continue

                if previous <= 0:
                    continue

                candidates.setdefault(
                    (current, previous),
                    set()
                ).add(citation)

    if len(candidates) != 1:

        return unavailable(
            "No unique, comparable source-supported "
            "revenue operand pair was found."
        )

    (current, previous), citations = next(
        iter(candidates.items())
    )

    # Reuse the existing deterministic calculation engine.
    with localcontext() as context:

        context.prec = 28

        growth = calculate_financial_167(
            "growth",
            [current, previous]
        ).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP
        )

    return {
        "status": "calculated",
        "metric": "revenue",
        "operation": "year_on_year_growth",
        "current_period": (
            f"{requested_part} FY{requested_year % 100:02d}"
        ),
        "previous_period": (
            f"{requested_part} FY{(requested_year - 1) % 100:02d}"
        ),
        "current_value": str(current),
        "previous_value": str(previous),
        "unit": "INR Cr",
        "growth_percent": str(growth),
        "citations": sorted(citations),
        "method": "deterministic_calculation",
        "financial_facts_authorized": False
    }
