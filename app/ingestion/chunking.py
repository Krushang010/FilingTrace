"""Conservative financial cleaning and content-aware chunking."""

from collections import Counter
from copy import deepcopy
from itertools import groupby

import hashlib
import re

from langchain_text_splitters import (
    RecursiveCharacterTextSplitter
)

from app.ingestion.extraction import numeric_inventory


CHUNKING_VERSION = "181d1-v1"

NARRATIVE_CHUNK_SIZE = 500
NARRATIVE_CHUNK_OVERLAP = 100


class ChunkingIntegrityError(ValueError):
    pass


def require(condition, message):

    if not condition:
        raise ChunkingIntegrityError(message)


def clean_extracted_text(text):

    require(isinstance(text, str), "Invalid extraction text")

    retained = []
    removed = []

    # Remove only exact parser-generated image placeholders.
    # Do not automatically remove headings, repeated text,
    # page numbers, currency symbols or financial punctuation.

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")

    for line_number, line in enumerate(
        normalized.split("\n"), 1
    ):

        if line.strip() == "<!-- image -->":

            removed.append({
                "line": line_number,
                "text": line,
                "reason": "parser_image_placeholder"
            })

        else:

            retained.append(line.rstrip())

    cleaned = "\n".join(retained).strip()

    # Cleaning must not introduce or remove numerical tokens.

    require(
        numeric_inventory(text) == numeric_inventory(cleaned),
        "Cleaning changed financial numerical content"
    )

    return {
        "text": cleaned,
        "removed_lines": removed,
        "raw_text_sha256": hashlib.sha256(
            text.encode("utf-8")
        ).hexdigest()
    }


def table_cells(line):

    stripped = line.strip()

    if not (
        stripped.startswith("|")
        and stripped.endswith("|")
    ):
        return None

    # Complex escaped-pipe tables require separate handling.
    if r"\|" in stripped:
        return None

    return [
        cell.strip()
        for cell in stripped[1:-1].split("|")
    ]


def is_table_separator(line):

    cells = table_cells(line)

    return bool(cells) and all(
        re.fullmatch(r":?-{3,}:?", cell)
        for cell in cells
    )


def valid_markdown_table(rows):

    if len(rows) < 3:
        return False

    header = table_cells(rows[0])

    if not header or len(header) < 2:
        return False

    if not is_table_separator(rows[1]):
        return False

    width = len(header)

    return all(
        (cells := table_cells(row)) is not None
        and len(cells) == width
        for row in rows
    )


class ContentChunker:

    def __init__(self):

        # Preserve the selected historical narrative settings.
        self._splitter = RecursiveCharacterTextSplitter(
            chunk_size=NARRATIVE_CHUNK_SIZE,
            chunk_overlap=NARRATIVE_CHUNK_OVERLAP,
            separators=["\n\n", "\n", ". ", " ", ""]
        )

    def _validate_page(self, record):

        metadata = record["metadata"]

        for field in [
            "company",
            "source",
            "source_sha256",
            "document_id",
            "document_type",
            "metadata_status",
            "page"
        ]:

            require(
                field in metadata,
                f"Missing source metadata: {field}"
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
            "Invalid physical page number"
        )

        require(
            metadata["document_type"] in {
                "investor_presentation",
                "rating_update",
                "rating_withdrawal"
            },
            "Specialized document chunker required"
        )

        require(
            record.get("source_fidelity_verified") is False,
            "Unexpected source verification state"
        )

        require(
            isinstance(record.get("review_flags"), list),
            "Missing extraction review flags"
        )

    def chunk_page(self, record):

        self._validate_page(record)

        metadata = deepcopy(record["metadata"])

        metadata.update({
            "chunking_version": CHUNKING_VERSION,
            "source_fidelity_verified": False,
            "extraction_review_flags": deepcopy(
                record["review_flags"]
            ),
            "extraction_method": record["extraction_method"],
            "activation_ready": False
        })

        cleaning = clean_extracted_text(record["text"])
        cleaned = cleaning["text"]

        review_flags = list(record["review_flags"])

        children = []
        parents = []

        # Full source fingerprint avoids truncated-hash
        # collisions between different documents.

        prefix = (
            f'{metadata["document_id"]}'
            f'::{CHUNKING_VERSION}'
            f'::page_{metadata["page"]}'
        )

        def add_parent(text, extra_metadata):

            parent_id = (
                f"{prefix}::parent_{len(parents) + 1}"
            )

            parents.append({
                "chunk_id": parent_id,
                "text": text,
                "metadata": {
                    **deepcopy(metadata),
                    **deepcopy(extra_metadata),
                    "parent_id": None
                }
            })

            return parent_id

        def add_child(text, extra_metadata, parent_id):

            if not text.strip():
                return

            children.append({
                "chunk_id": (
                    f"{prefix}::child_{len(children) + 1}"
                ),
                "text": text,
                "metadata": {
                    **deepcopy(metadata),
                    **deepcopy(extra_metadata),
                    "parent_id": parent_id
                }
            })

        kind = (
            "investor_narrative"
            if metadata["document_type"] == "investor_presentation"
            else "narrative"
        )

        if cleaned:

            page_parent = add_parent(
                cleaned,
                {"content_type": kind}
            )

            section_heading = None

            # Preserve the historical separation between
            # narrative blocks and Markdown tables.

            for is_table, lines in groupby(
                cleaned.splitlines(),
                key=lambda line: line.lstrip().startswith("|")
            ):

                block = "\n".join(lines).strip()

                if not block:
                    continue

                if is_table:

                    rows = block.splitlines()

                    table_meta = {
                        "content_type": "financial_table",
                        "chunking_method": "table_row_aware",
                        "section_heading": section_heading
                    }

                    parent_id = add_parent(block, table_meta)

                    if valid_markdown_table(rows):

                        header = "\n".join(rows[:2])

                        for row_number, row in enumerate(
                            rows[2:], 1
                        ):

                            add_child(
                                header + "\n" + row,
                                {
                                    **table_meta,
                                    "table_row_number": row_number
                                },
                                parent_id
                            )

                    else:

                        # Retain malformed tables intact.
                        # Never guess missing columns or repair
                        # financial values automatically.

                        review_flags.append(
                            "table_structure_requires_review"
                        )

                        add_child(
                            block,
                            {
                                **table_meta,
                                "chunking_method":
                                    "table_preserved_for_review"
                            },
                            parent_id
                        )

                else:

                    # Carry the latest explicit Markdown heading
                    # into subsequent metadata.

                    headings = re.findall(
                        r"^\s*#{1,6}\s+(.+)$",
                        block,
                        flags=re.MULTILINE
                    )

                    if headings:
                        section_heading = headings[-1]

                    fragments = self._splitter.split_text(block)

                    # Overlap naturally duplicates content.
                    # Check that numerical tokens were not lost
                    # or fragmented by splitting.

                    expected = numeric_inventory(block)

                    observed = Counter()

                    for fragment in fragments:
                        observed.update(
                            numeric_inventory(fragment)
                        )

                    if expected - observed:

                        review_flags.append(
                            "narrative_split_requires_review"
                        )

                        fragments = [block]

                    for fragment in fragments:

                        add_child(
                            fragment,
                            {
                                "content_type": kind,
                                "chunking_method":
                                    "section_or_recursive",
                                "section_heading": section_heading
                            },
                            page_parent
                        )

        else:

            review_flags.append("no_searchable_page_content")

        review_flags = list(dict.fromkeys(review_flags))

        # Every child must resolve to a parent from this page.

        parent_ids = {
            parent["chunk_id"]
            for parent in parents
        }

        all_ids = [
            item["chunk_id"]
            for item in parents + children
        ]

        require(
            len(all_ids) == len(set(all_ids)),
            "Duplicate chunk identity"
        )

        for child in children:

            require(
                child["metadata"]["parent_id"] in parent_ids,
                "Orphan child chunk"
            )

            require(
                child["metadata"]["source_sha256"] == source_hash
                if (source_hash := metadata["source_sha256"])
                else False,
                "Child source mismatch"
            )

        # Propagate newly discovered review flags as well.
        for item in parents + children:

            item["metadata"]["review_flags"] = deepcopy(
                review_flags
            )

        return {
            "document_id": metadata["document_id"],
            "page": metadata["page"],
            "children": children,
            "parents": parents,

            # Preserve the original extraction for audit.
            "raw_text": record["text"],
            "cleaned_text": cleaned,
            "cleaning_audit": cleaning,

            "review_flags": review_flags,
            "source_fidelity_verified": False,
            "activation_ready": False
        }
