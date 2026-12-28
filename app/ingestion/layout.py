"""Conservative document-layout and semantic structure policies."""

from copy import deepcopy
from itertools import groupby

import hashlib
import json
import re

from langchain_text_splitters import (
    RecursiveCharacterTextSplitter
)

from app.ingestion.chunking import (
    clean_extracted_text,
    table_cells,
    valid_markdown_table,
    require
)

from app.ingestion.specialized_chunking import (
    SpecializedChunker,
    SPEAKER_PATTERN,
    validate_page,
    base_metadata,
    safe_split,
    finalize_package
)


LAYOUT_VERSION = "181d3-v1"


FINANCIAL_METRIC_PATTERN = re.compile(
    r"\brevenue\b|"
    r"\btotal income\b|"
    r"\bnet income\b|"
    r"\bprofit\b|"
    r"\bEBITDA\b|"
    r"\bEPS\b|"
    r"\btotal assets\b|"
    r"\btotal liabilities\b|"
    r"\boperating expenses\b|"
    r"\btotal equity\b|"
    r"\bcash flows?\b",
    re.IGNORECASE
)


PERIOD_PATTERN = re.compile(
    r"\b(?:FY\s*\d{2,4}|"
    r"Q[1-4]\s*FY\s*\d{2,4}|"
    r"H[12]\s*FY\s*\d{2,4}|"
    r"20\d{2})\b",
    re.IGNORECASE
)


ADMINISTRATIVE_PATTERN = re.compile(
    r"\bannual general meeting\b|"
    r"\bregistered office\b|"
    r"\bmeeting venue\b|"
    r"\bvideo conferencing\b|"
    r"\bday\s*&\s*date\b",
    re.IGNORECASE
)


def classify_table(text):

    rows = text.strip().splitlines()

    if not valid_markdown_table(rows):
        return "unclassified"

    header = table_cells(rows[0])

    body = [
        table_cells(row)
        for row in rows[2:]
    ]

    has_period = bool(
        PERIOD_PATTERN.search(" ".join(header))
    )

    has_financial_row = any(

        FINANCIAL_METRIC_PATTERN.search(row[0])

        and any(
            re.search(r"\d", cell)
            for cell in row[1:]
        )

        for row in body
    )

    administrative_text = " ".join(
        header + [
            row[0] for row in body
        ]
    )

    has_administrative_context = bool(
        ADMINISTRATIVE_PATTERN.search(
            administrative_text
        )
    )

    # Conflicting signals remain unresolved.

    if has_period and has_financial_row:

        if has_administrative_context:
            return "unclassified"

        return "financial_candidate"

    if has_administrative_context:
        return "administrative"

    return "unclassified"


class LayoutAwareChunker:

    def __init__(self):

        self._specialized = SpecializedChunker()

        self._narrative_splitter = (
            RecursiveCharacterTextSplitter(
                chunk_size=500,
                chunk_overlap=100,
                separators=["\n\n", "\n", ". ", " ", ""]
            )
        )

        self._passage_splitter = (
            RecursiveCharacterTextSplitter(
                chunk_size=1000,
                chunk_overlap=200,
                separators=["\n\n", "\n", ". ", " ", ""]
            )
        )


    # =================================================
    # A. Annual-report table semantic classification
    # =================================================

    def chunk_annual_page(self, record):

        package = self._specialized.chunk_annual_page(
            record
        )

        # Preserve the previous structural representation.
        # Change only the semantic classification.

        roles = {}

        for parent in package["parents"]:

            if parent["metadata"]["content_type"] == (
                "financial_table"
            ):

                roles[parent["chunk_id"]] = classify_table(
                    parent["text"]
                )

        items = package["parents"] + package["children"]

        for item in items:

            metadata = item["metadata"]

            role = roles.get(
                item["chunk_id"],
                roles.get(metadata.get("parent_id"))
            )

            if role is not None:

                metadata["table_role"] = role

                # All financial facts remain unverified.
                metadata["financial_fact_authorized"] = False

                if role != "financial_candidate":

                    metadata["content_type"] = "narrative"

                if role == "unclassified":

                    metadata["review_flags"].append(
                        "table_semantics_requires_review"
                    )

        # New versioned identities distinguish the
        # semantic layout from the previous representation.

        identity_map = {
            item["chunk_id"]: item["chunk_id"].replace(
                "::181d2-v1::",
                f"::{LAYOUT_VERSION}::",
                1
            )
            for item in items
        }

        for item in items:

            item["chunk_id"] = identity_map[item["chunk_id"]]

            metadata = item["metadata"]

            parent_id = metadata.get("parent_id")

            if parent_id is not None:
                metadata["parent_id"] = identity_map[parent_id]

            metadata["chunking_version"] = LAYOUT_VERSION
            metadata["activation_ready"] = False

        if "unclassified" in roles.values():

            package["review_flags"].append(
                "table_semantics_requires_review"
            )

        package["table_role_counts"] = {
            role: list(roles.values()).count(role)
            for role in sorted(set(roles.values()))
        }

        validated = finalize_package(
            package["children"],
            package["parents"],
            package["cleaning_audits"],
            package["review_flags"]
        )

        validated["table_role_counts"] = (
            package["table_role_counts"]
        )

        return validated


    # =================================================
    # B. Explicit transcript layout policy
    # =================================================

    def chunk_transcript(
        self,
        records,
        *,
        body_start_page=None,
        speaker_labels=(),
        header_lines=(),
        recognize_page_footers=False
    ):

        require(bool(records), "No transcript pages")

        records = sorted(
            records,
            key=lambda r: r["metadata"]["page"]
        )

        for record in records:
            validate_page(record, "earnings_transcript")

        first = records[0]["metadata"]

        identity_fields = [
            "document_id",
            "source_sha256",
            "company",
            "source",
            "document_period_end"
        ]

        for record in records:

            require(
                all(
                    record["metadata"].get(field)
                    == first.get(field)
                    for field in identity_fields
                ),
                "Mixed transcript identities"
            )

        pages = [
            record["metadata"]["page"]
            for record in records
        ]

        require(
            pages == list(range(pages[0], pages[-1] + 1)),
            "Missing or duplicate transcript pages"
        )

        require(
            all(
                isinstance(label, str)
                and bool(label.strip())
                and ":" not in label
                for label in speaker_labels
            ),
            "Invalid speaker labels"
        )

        roster = set(speaker_labels)
        headers = set(header_lines)

        # Do not automatically guess a body boundary.
        layout_available = body_start_page is not None

        if layout_available:

            require(
                type(body_start_page) is int
                and body_start_page in pages
                and bool(roster),
                "Invalid transcript layout policy"
            )

        layout = {
            "body_start_page": body_start_page,
            "speaker_labels": sorted(roster),
            "header_lines": sorted(headers),
            "recognize_page_footers": recognize_page_footers
        }

        layout_hash = hashlib.sha256(
            json.dumps(
                layout,
                sort_keys=True,
                ensure_ascii=False
            ).encode("utf-8")
        ).hexdigest()

        prefix = (
            f'{first["document_id"]}'
            f'::{LAYOUT_VERSION}'
            f'::{layout_hash}'
            f'::pages_{pages[0]}_{pages[-1]}'
        )

        metadata_by_page = {
            record["metadata"]["page"]: base_metadata(record)
            for record in records
        }

        children = []
        parents = []
        audits = []
        flags = []

        turns = []
        current = None
        other_content = {}

        def preserve_other(page, text, role):

            other_content.setdefault(
                (page, role), []
            ).append(text)

        def close_turn():

            nonlocal current

            if current is not None:

                turns.append(current)
                current = None

        for record in records:

            page = record["metadata"]["page"]

            flags.extend(record["review_flags"])

            cleaning = clean_extracted_text(record["text"])

            audits.append({
                "page": page,
                "raw_text": record["text"],
                **cleaning
            })

            text = cleaning["text"]

            if not layout_available:

                preserve_other(
                    page,
                    text,
                    "unclassified_transcript"
                )

                continue

            if page < body_start_page:

                preserve_other(
                    page,
                    text,
                    "front_matter"
                )

                continue

            for raw_line in text.splitlines():

                line = raw_line.strip()

                if not line:
                    continue

                if (
                    line in headers
                    or (
                        recognize_page_footers
                        and re.fullmatch(
                            r"Page \d+ of \d+",
                            line
                        )
                    )
                ):

                    # Preserve furniture separately.
                    # Do not interrupt a continuing turn.

                    preserve_other(
                        page, line, "page_furniture"
                    )

                    continue

                label, separator, remainder = line.partition(":")

                if separator and label.strip() in roster:

                    close_turn()

                    current = {
                        "speaker": label.strip(),
                        "parts": [line],
                        "pages": [page]
                    }

                elif SPEAKER_PATTERN.match(line):

                    # An unknown colon label could be an
                    # actual speaker or administrative text.
                    # Do not silently attribute it.

                    close_turn()

                    flags.append(
                        "ambiguous_speaker_boundary"
                    )

                    preserve_other(
                        page, line, "unassigned_content"
                    )

                elif current is not None:

                    current["parts"].append(line)

                    if page not in current["pages"]:
                        current["pages"].append(page)

                else:

                    preserve_other(
                        page, line, "unassigned_content"
                    )

        close_turn()

        if not layout_available:

            flags.append(
                "transcript_layout_requires_review"
            )

        elif not turns:

            flags.append(
                "no_recognized_speaker_turns"
            )

        flags.append(
            "speaker_attribution_requires_review"
        )

        def page_meta(page):

            return {
                **deepcopy(metadata_by_page[page]),
                "chunking_version": LAYOUT_VERSION,
                "layout_sha256": layout_hash,
                "source_fidelity_verified": False,
                "activation_ready": False,
                "exact_page_eligible": False
            }


        # ---------------------------------------------
        # Preserve front matter and non-speech content
        # ---------------------------------------------

        for index, ((page, role), parts) in enumerate(
            other_content.items(), 1
        ):

            text = "\n".join(parts).strip()

            if not text:
                continue

            parent_id = f"{prefix}::narrative_parent_{index}"

            metadata = {
                **page_meta(page),
                "content_type": "narrative",
                "chunking_method": "section_or_recursive",
                "document_region": role,
                "parent_id": None
            }

            parents.append({
                "chunk_id": parent_id,
                "text": text,
                "metadata": deepcopy(metadata)
            })

            fragments = safe_split(
                text,
                self._narrative_splitter,
                flags
            )

            for number, fragment in enumerate(fragments, 1):

                children.append({
                    "chunk_id": (
                        f"{parent_id}::child_{number}"
                    ),
                    "text": fragment,
                    "metadata": {
                        **deepcopy(metadata),
                        "parent_id": parent_id
                    }
                })


        # ---------------------------------------------
        # Preserve recognized speaker turns
        # ---------------------------------------------

        for number, turn in enumerate(turns, 1):

            text = "\n".join(turn["parts"]).strip()

            turn_id = (
                f"{prefix}::conversation_turn_{number}"
            )

            turn_pages = turn["pages"]

            metadata = {
                **page_meta(turn_pages[0]),
                "page": turn_pages[0],
                "pages": turn_pages,
                "speaker": turn["speaker"],
                "speaker_verified": False,
                "content_type": "conversation",
                "chunking_method": "speaker_turn",
                "document_region": "conversation_body",
                "parent_id": None,
                "parent_turn_id": None
            }

            if len(text) <= 1000:

                children.append({
                    "chunk_id": turn_id,
                    "text": text,
                    "metadata": metadata
                })

            else:

                parents.append({
                    "chunk_id": turn_id,
                    "text": text,
                    "metadata": deepcopy(metadata)
                })

                fragments = safe_split(
                    text,
                    self._passage_splitter,
                    flags
                )

                for index, fragment in enumerate(fragments, 1):

                    children.append({
                        "chunk_id": (
                            f"{turn_id}::passage_{index}"
                        ),
                        "text": fragment,
                        "metadata": {
                            **deepcopy(metadata),
                            "content_type":
                                "conversation_passage",
                            "parent_id": turn_id,
                            "parent_turn_id": turn_id,
                            "page_scope_precision":
                                "parent_turn_pages"
                        }
                    })

        package = finalize_package(
            children, parents, audits, flags
        )

        package["layout_policy"] = layout

        return package
