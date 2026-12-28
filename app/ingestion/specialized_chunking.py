"""Section-aware annual reports and speaker-aware transcripts."""

from collections import Counter
from copy import deepcopy
from itertools import groupby

import re

from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.ingestion.chunking import (
    clean_extracted_text,
    valid_markdown_table,
    ChunkingIntegrityError,
    require
)

from app.ingestion.extraction import numeric_inventory


CHUNKING_VERSION = "181d2-v1"

SPEAKER_PATTERN = re.compile(
    r"^([A-Z][A-Za-z .'-]{2,60}):\s*(.*)$"
)

HEADING_PATTERN = re.compile(
    r"^#{1,6}\s+(.+)$"
)


def validate_page(record, document_type):

    metadata = record["metadata"]

    require(
        metadata["document_type"] == document_type,
        "Incorrect document type"
    )

    source_hash = metadata["source_sha256"]

    require(
        isinstance(source_hash, str)
        and re.fullmatch(r"[0-9a-f]{64}", source_hash),
        "Invalid source fingerprint"
    )

    require(
        metadata["document_id"] == f"doc_{source_hash}",
        "Document identity mismatch"
    )

    require(
        type(metadata["page"]) is int
        and metadata["page"] > 0,
        "Invalid physical page"
    )

    require(
        isinstance(metadata["company"], str)
        and bool(metadata["company"].strip()),
        "Missing company"
    )

    require(
        isinstance(record["text"], str),
        "Invalid page text"
    )

    require(
        isinstance(record.get("review_flags"), list),
        "Missing extraction review flags"
    )

    require(
        record.get("source_fidelity_verified") is False,
        "Unexpected source verification state"
    )


def base_metadata(record):

    return {
        **deepcopy(record["metadata"]),
        "chunking_version": CHUNKING_VERSION,
        "extraction_method": record["extraction_method"],
        "source_fidelity_verified": False,
        "activation_ready": False,
        "review_flags": deepcopy(record["review_flags"])
    }


def safe_split(text, splitter, flags):

    fragments = splitter.split_text(text)

    observed = Counter()

    for fragment in fragments:
        observed.update(numeric_inventory(fragment))

    if numeric_inventory(text) - observed:

        flags.append("split_requires_review")

        return [text]

    return fragments


def finalize_package(children, parents, audits, flags):

    flags = list(dict.fromkeys(flags))

    all_records = children + parents

    ids = [item["chunk_id"] for item in all_records]

    require(
        len(ids) == len(set(ids)),
        "Duplicate chunk identity"
    )

    parent_ids = {
        item["chunk_id"] for item in parents
    }

    for child in children:

        metadata = child["metadata"]

        for key in ["parent_id", "parent_turn_id"]:

            reference = metadata.get(key)

            require(
                reference is None or reference in parent_ids,
                "Unresolved parent reference"
            )

    for item in all_records:

        item["metadata"]["activation_ready"] = False

        item["metadata"]["source_fidelity_verified"] = False

        item["metadata"]["review_flags"] = list(
            dict.fromkeys(
                item["metadata"].get("review_flags", []) + flags
            )
        )

    return {
        "children": children,
        "parents": parents,
        "cleaning_audits": audits,
        "review_flags": flags,
        "activation_ready": False,
        "source_fidelity_verified": False
    }


class SpecializedChunker:

    def __init__(
        self,
        annual_size=500,
        annual_overlap=100,
        passage_size=1000,
        passage_overlap=200
    ):

        self._annual_splitter = RecursiveCharacterTextSplitter(
            chunk_size=annual_size,
            chunk_overlap=annual_overlap,
            separators=["\n\n", "\n", ". ", " ", ""]
        )

        self._passage_splitter = RecursiveCharacterTextSplitter(
            chunk_size=passage_size,
            chunk_overlap=passage_overlap,
            separators=["\n\n", "\n", ". ", " ", ""]
        )

        self._passage_size = passage_size


    # =================================================
    # Annual report — section and table-aware chunking
    # =================================================

    def chunk_annual_page(self, record):

        validate_page(record, "annual_report")

        metadata = base_metadata(record)

        flags = list(record["review_flags"])

        cleaning = clean_extracted_text(record["text"])

        children = []
        parents = []

        prefix = (
            f'{metadata["document_id"]}'
            f'::{CHUNKING_VERSION}'
            f'::page_{metadata["page"]}'
        )

        def add_parent(text, extra):

            pid = f"{prefix}::parent_{len(parents) + 1}"

            parents.append({
                "chunk_id": pid,
                "text": text,
                "metadata": {
                    **deepcopy(metadata),
                    **deepcopy(extra),
                    "parent_id": None
                }
            })

            return pid

        def add_child(text, extra, pid):

            if not text.strip():
                return

            children.append({
                "chunk_id": (
                    f"{prefix}::child_{len(children) + 1}"
                ),
                "text": text,
                "metadata": {
                    **deepcopy(metadata),
                    **deepcopy(extra),
                    "parent_id": pid
                }
            })

        # Separate explicit sections.
        # Do not invent headings when none are present.

        sections = []
        heading = None
        lines = []

        for line in cleaning["text"].splitlines():

            match = HEADING_PATTERN.match(line.strip())

            if match:

                if lines:
                    sections.append((heading, lines))

                heading = match.group(1)
                lines = [line]

            else:

                lines.append(line)

        if lines:
            sections.append((heading, lines))

        for heading, section_lines in sections:

            for is_table, block_lines in groupby(
                section_lines,
                key=lambda line: line.lstrip().startswith("|")
            ):

                block = "\n".join(block_lines).strip()

                if not block:
                    continue

                extra = {
                    "section_heading": heading
                }

                if is_table:

                    extra.update({
                        "content_type": "financial_table",
                        "chunking_method": "table_row_aware"
                    })

                    pid = add_parent(block, extra)

                    rows = block.splitlines()

                    if valid_markdown_table(rows):

                        header = "\n".join(rows[:2])

                        for number, row in enumerate(rows[2:], 1):

                            add_child(
                                header + "\n" + row,
                                {
                                    **extra,
                                    "table_row_number": number
                                },
                                pid
                            )

                    else:

                        flags.append(
                            "table_structure_requires_review"
                        )

                        add_child(
                            block,
                            {
                                **extra,
                                "chunking_method":
                                    "table_preserved_for_review"
                            },
                            pid
                        )

                else:

                    extra.update({
                        "content_type": "narrative",
                        "chunking_method": "section_or_recursive"
                    })

                    pid = add_parent(block, extra)

                    for fragment in safe_split(
                        block,
                        self._annual_splitter,
                        flags
                    ):

                        add_child(fragment, extra, pid)

        if not children:
            flags.append("no_searchable_page_content")

        return finalize_package(
            children,
            parents,
            [{
                "page": metadata["page"],
                "raw_text": record["text"],
                **cleaning
            }],
            flags
        )


    # =================================================
    # Transcript — speaker turns and long passages
    # =================================================

    def chunk_transcript(self, records):

        require(bool(records), "No transcript pages supplied")

        records = sorted(
            records,
            key=lambda r: r["metadata"]["page"]
        )

        for record in records:
            validate_page(record, "earnings_transcript")

        first_metadata = records[0]["metadata"]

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
                    record["metadata"].get(key)
                    == first_metadata.get(key)
                    for key in identity_fields
                ),
                "Mixed transcript document identity"
            )

        page_numbers = [
            r["metadata"]["page"] for r in records
        ]

        require(
            page_numbers == list(
                range(page_numbers[0], page_numbers[-1] + 1)
            ),
            "Missing or duplicate transcript pages"
        )

        turns = []
        current = None
        audits = []
        flags = []

        page_metadata = {
            r["metadata"]["page"]: base_metadata(r)
            for r in records
        }

        for record in records:

            page = record["metadata"]["page"]

            flags.extend(record["review_flags"])

            cleaning = clean_extracted_text(record["text"])

            audits.append({
                "page": page,
                "raw_text": record["text"],
                **cleaning
            })

            # Preserve source text, including possible
            # headers and footers. Do not reuse historical
            # issuer-specific deletion rules automatically.

            for line in cleaning["text"].splitlines():

                line = line.strip()

                if not line:
                    continue

                match = SPEAKER_PATTERN.match(line)

                if match:

                    if current is not None:
                        turns.append(current)

                    current = {
                        "speaker": match.group(1),
                        "parts": [line],
                        "pages": [page]
                    }

                else:

                    if current is None:

                        current = {
                            "speaker": "UNKNOWN_CONTINUATION",
                            "parts": [],
                            "pages": []
                        }

                    current["parts"].append(line)

                    if page not in current["pages"]:
                        current["pages"].append(page)

        if current is not None:
            turns.append(current)

        children = []
        parents = []

        prefix = (
            f'{first_metadata["document_id"]}'
            f'::{CHUNKING_VERSION}'
            f'::start_page_{page_numbers[0]}'
        )

        # Speaker-pattern matches are candidate attributions,
        # not independent confirmation of speaker identity.

        flags.append("speaker_attribution_requires_review")

        for number, turn in enumerate(turns, 1):

            text = "\n".join(turn["parts"]).strip()

            if not text:
                continue

            turn_id = (
                f"{prefix}::conversation_turn_{number}"
            )

            pages = turn["pages"]

            metadata = {
                **deepcopy(page_metadata[pages[0]]),
                "page": pages[0],
                "pages": pages,
                "speaker": turn["speaker"],
                "speaker_verified": False,
                "content_type": "conversation",
                "chunking_method": "speaker_turn",
                "parent_id": None,
                "parent_turn_id": None
            }

            if turn["speaker"] == "UNKNOWN_CONTINUATION":

                metadata["review_flags"].append(
                    "unknown_speaker"
                )

            if len(text) <= self._passage_size:

                children.append({
                    "chunk_id": turn_id,
                    "text": text,
                    "metadata": metadata
                })

            else:

                # Store the complete turn as a parent.
                # Only its shorter passages become searchable.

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

                            # These pages describe the full
                            # parent turn, not a verified
                            # page range for each passage.
                            "page_scope_precision":
                                "parent_turn_pages"
                        }
                    })

        if not children:
            flags.append("no_searchable_transcript_content")

        return finalize_package(
            children, parents, audits, flags
        )
