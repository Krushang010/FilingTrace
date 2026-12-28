"""Deterministic financial fact candidates with source provenance."""

from copy import deepcopy
from decimal import Decimal, InvalidOperation
from collections import Counter

import hashlib
import json
import re

from app.ingestion.chunking import (
    table_cells,
    valid_markdown_table
)

from app.ingestion.layout import classify_table


FACT_EXTRACTION_VERSION = "181e-v1"


class FinancialCandidateError(ValueError):
    pass


def require(condition, message):

    if not condition:
        raise FinancialCandidateError(message)


def fingerprint(value):

    serialized = json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False
    )

    return hashlib.sha256(
        serialized.encode("utf-8")
    ).hexdigest()


def text_fingerprint(text):

    return hashlib.sha256(
        text.encode("utf-8")
    ).hexdigest()


# Do not treat total revenue, other income,
# operating profit or margins as equivalent metrics.

METRIC_ALIASES = {
    "revenue from operations": "revenue",
    "operating revenue": "revenue",
    "revenue": "revenue",
    "ebitda": "ebitda",
    "pat": "pat",
    "profit after tax": "pat",
    "eps": "eps",
    "earnings per share": "eps"
}


def normalize_metric(label):

    normalized = " ".join(
        label.casefold().split()
    )

    # Explicitly support EPS with a rupee unit.
    # Basic and diluted EPS remain separate unresolved
    # variants, rather than being silently merged.

    if re.fullmatch(
        r"eps\s*\((?:rs\.?|inr)\)",
        normalized
    ):

        return "eps"

    return METRIC_ALIASES.get(normalized)


def parse_period_header(header):

    text = " ".join(header.strip().split())

    basis = None

    match = re.match(
        r"^(standalone|consolidated)\s*[-–:]\s*",
        text,
        flags=re.IGNORECASE
    )

    if match:

        basis = match.group(1).casefold()

        text = text[match.end():].strip()

    # FY 2025-26 -> FY26
    annual_range = re.fullmatch(
        r"FY\s*(20\d{2})\s*[-–]\s*(20\d{2}|\d{2})",
        text,
        flags=re.IGNORECASE
    )

    if annual_range:

        start = int(annual_range.group(1))

        raw_end = annual_range.group(2)

        end = (
            int(raw_end)
            if len(raw_end) == 4
            else (start // 100) * 100 + int(raw_end)
        )

        if end != start + 1:
            return None

        return f"FY{end % 100:02d}", basis

    # Q2FY27, H1 FY27, FY2026, etc.

    match = re.fullmatch(
        r"(?:(Q[1-4]|H[12])\s*)?FY\s*(20\d{2}|\d{2})",
        text,
        flags=re.IGNORECASE
    )

    if not match:
        return None

    prefix = (match.group(1) or "").upper()
    year = int(match.group(2)) % 100

    return f"{prefix}FY{year:02d}", basis


def parse_financial_value(raw):

    if not isinstance(raw, str):
        return None

    text = raw.strip()

    negative_parentheses = (
        text.startswith("(")
        and text.endswith(")")
    )

    if negative_parentheses:
        text = text[1:-1].strip()

    text = text.replace("−", "-")

    # Reject percentages, bps, text annotations,
    # empty cells and ambiguous numeric formatting.

    number_pattern = (
        r"[+-]?(?:"
        r"\d+|"
        r"\d{1,3}(?:,\d{3})+|"
        r"\d{1,2}(?:,\d{2})*,\d{3}"
        r")(?:\.\d+)?"
    )

    if not re.fullmatch(number_pattern, text):
        return None

    if negative_parentheses and text.startswith(("+", "-")):
        return None

    try:

        value = Decimal(
            text.replace(",", "")
        )

    except InvalidOperation:

        return None

    if not value.is_finite():
        return None

    if negative_parentheses:
        value = -value

    # Preserve decimal precision as a string.
    # Do not convert monetary values through float.

    return format(value, "f")


def resolve_unit(metric, row_label, header):

    if metric == "eps":

        if re.fullmatch(
            r"eps\s*\((?:rs\.?|inr)\)",
            row_label.strip(),
            flags=re.IGNORECASE
        ):

            return "INR_per_share"

        # Table-wide monetary scales must not
        # automatically be applied to EPS.

        return None

    patterns = {
        "INR_million": (
            r"\b(?:INR|Rs\.?)\s*(?:Mn|million)\b"
        ),
        "INR_crore": (
            r"\b(?:INR|Rs\.?)\s*(?:Cr\.?|crores?)\b"
        ),
        "INR_lakh": (
            r"\b(?:INR|Rs\.?)\s*(?:lakhs?|lacs?)\b"
        ),
        "INR_thousand": (
            r"\b(?:INR|Rs\.?)\s*thousands?\b"
        )
    }

    header_text = " ".join(header)

    matches = [
        unit
        for unit, pattern in patterns.items()
        if re.search(
            pattern,
            header_text,
            flags=re.IGNORECASE
        )
    ]

    # Do not guess when units are missing or conflicting.

    return matches[0] if len(matches) == 1 else None


class FinancialFactExtractor:

    SOURCE_FIELDS = (
        "document_id",
        "source_sha256",
        "company",
        "source",
        "document_type",
        "document_period_end",
        "page"
    )

    def _validate_table_child(self, child, parent):

        cm = child["metadata"]
        pm = parent["metadata"]

        for field in self.SOURCE_FIELDS:

            require(
                field in cm and field in pm
                and cm[field] == pm[field],
                f"Table source mismatch: {field}"
            )

        source_hash = cm["source_sha256"]

        require(
            isinstance(source_hash, str)
            and re.fullmatch(r"[0-9a-f]{64}", source_hash),
            "Invalid financial source fingerprint"
        )

        require(
            cm["document_id"] == f"doc_{source_hash}",
            "Financial document identity mismatch"
        )

        require(
            type(cm["page"]) is int and cm["page"] > 0,
            "Invalid financial source page"
        )

        require(
            cm["parent_id"] == parent["chunk_id"],
            "Invalid financial parent reference"
        )

        parent_rows = parent["text"].strip().splitlines()
        child_rows = child["text"].strip().splitlines()

        require(
            valid_markdown_table(parent_rows)
            and valid_markdown_table(child_rows),
            "Invalid financial table structure"
        )

        require(
            len(child_rows) == 3,
            "Expected one financial row per child"
        )

        row_number = cm.get("table_row_number")

        require(
            type(row_number) is int
            and 1 <= row_number <= len(parent_rows) - 2,
            "Invalid financial table row location"
        )

        # Verify the complete header and exact source row.

        require(
            child_rows[:2] == parent_rows[:2],
            "Financial table header changed"
        )

        require(
            child_rows[2] == parent_rows[row_number + 1],
            "Financial table row changed"
        )

        return (
            table_cells(child_rows[0]),
            table_cells(child_rows[2])
        )

    def extract(self, package):

        require(
            package.get("activation_ready") is False,
            "Expected a staged ingestion package"
        )

        parents = package["parents"]
        children = package["children"]

        all_ids = [
            item["chunk_id"]
            for item in parents + children
        ]

        require(
            len(all_ids) == len(set(all_ids)),
            "Duplicate ingestion chunk identity"
        )

        parent_lookup = {
            item["chunk_id"]: item
            for item in parents
        }

        candidates = []
        skipped = Counter()

        for child in children:

            metadata = child["metadata"]

            if metadata.get("content_type") != "financial_table":

                skipped["non_financial_content"] += 1

                continue

            if metadata.get("chunking_method") != "table_row_aware":

                skipped["unresolved_table_structure"] += 1

                continue

            parent = parent_lookup.get(
                metadata.get("parent_id")
            )

            require(
                parent is not None,
                "Missing financial table parent"
            )

            header, row = self._validate_table_child(
                child, parent
            )

            role = parent["metadata"].get("table_role")

            if role is None:

                role = classify_table(parent["text"])

            if role != "financial_candidate":

                skipped["unresolved_table_semantics"] += 1

                continue

            metric = normalize_metric(row[0])

            if metric is None:

                skipped["unsupported_metric"] += 1

                continue

            periods = [
                parse_period_header(column)
                for column in header[1:]
            ]

            period_counts = Counter(
                period
                for period in periods
                if period is not None
            )

            unit = resolve_unit(
                metric,
                row[0],
                header
            )

            for column_index, raw_value in enumerate(
                row[1:], 1
            ):

                period_info = periods[column_index - 1]

                if period_info is None:

                    skipped["non_period_column"] += 1

                    continue

                if period_counts[period_info] > 1:

                    skipped["ambiguous_period_column"] += 1

                    continue

                period, basis = period_info

                value = parse_financial_value(raw_value)

                if value is None:

                    skipped["unresolved_numeric_value"] += 1

                    continue

                flags = [
                    "source_fidelity_unverified",
                    "declared_metadata_unverified",
                    "financial_candidate_requires_review"
                ]

                if unit is None:

                    flags.append("unit_unresolved")

                if basis is None:

                    flags.append("accounting_basis_unresolved")

                fact = {
                    "extraction_version":
                        FACT_EXTRACTION_VERSION,

                    "company": metadata["company"],
                    "metric": metric,
                    "raw_metric": row[0],

                    "period": period,
                    "raw_period_header": header[column_index],

                    "value": value,
                    "raw_value": raw_value,

                    "unit": unit,
                    "accounting_basis": basis,

                    "source": metadata["source"],
                    "source_sha256": metadata["source_sha256"],
                    "document_id": metadata["document_id"],
                    "page": metadata["page"],

                    "chunk_id": child["chunk_id"],
                    "parent_id": parent["chunk_id"],

                    "table_row_number":
                        metadata["table_row_number"],

                    "table_column_index": column_index,

                    "source_quote": child["text"],

                    "source_quote_sha256":
                        text_fingerprint(child["text"]),

                    "parent_text_sha256":
                        text_fingerprint(parent["text"]),

                    "extraction_review_flags": deepcopy(
                        metadata.get("review_flags", [])
                    ),

                    "review_flags": flags,

                    "status": "candidate_unverified",

                    "source_fidelity_verified": False,
                    "financial_fact_authorized": False,
                    "activation_ready": False
                }

                fact["candidate_id"] = (
                    "fact_" + fingerprint(fact)
                )

                candidates.append(fact)

        ids = [
            fact["candidate_id"]
            for fact in candidates
        ]

        require(
            len(ids) == len(set(ids)),
            "Duplicate financial candidate identity"
        )

        return {
            "candidates": candidates,
            "skipped": dict(sorted(skipped.items())),
            "activation_ready": False,
            "verified_financial_records": []
        }

    def validate_candidates(self, package, candidate_result):

        # Deterministic replay detects changed values,
        # provenance, status and other candidate fields.

        expected = self.extract(package)

        require(
            candidate_result == expected,
            "Financial candidate replay mismatch"
        )

        return True
