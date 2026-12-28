"""Integrated document ingestion and unverified evidence staging."""

from copy import deepcopy
from dataclasses import asdict

import hashlib
import json

from app.ingestion.registry import (
    DocumentRegistry,
    RegisteredDocument
)

from app.ingestion.extraction import ExtractionService
from app.ingestion.chunking import ContentChunker
from app.ingestion.layout import LayoutAwareChunker

from app.ingestion.financial_facts import (
    FinancialFactExtractor
)


PIPELINE_VERSION = "181f-v1"


class IngestionIntegrityError(ValueError):
    pass


def require(condition, message):

    if not condition:
        raise IngestionIntegrityError(message)


def package_fingerprint(package):

    payload = {
        key: value

        for key, value in package.items()

        if key != "package_sha256"
    }

    serialized = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False
    )

    return hashlib.sha256(
        serialized.encode("utf-8")
    ).hexdigest()


class IngestionPipeline:

    SOURCE_FIELDS = (
        "document_id",
        "source_sha256",
        "company",
        "source",
        "document_type",
        "document_period_end"
    )

    TRANSCRIPT_LAYOUT_FIELDS = frozenset({
        "body_start_page",
        "speaker_labels",
        "header_lines",
        "recognize_page_footers"
    })

    def __init__(
        self,
        registry=None,
        extraction_service=None
    ):

        self.registry = (
            registry
            if registry is not None
            else DocumentRegistry()
        )

        self.extraction_service = (
            extraction_service
            if extraction_service is not None
            else ExtractionService()
        )

        self._common_chunker = ContentChunker()
        self._layout_chunker = LayoutAwareChunker()
        self._fact_extractor = FinancialFactExtractor()

    def _validate_layout(self, document, layout):

        if layout is None:
            return {}

        require(
            isinstance(layout, dict),
            "Invalid document layout policy"
        )

        require(
            document.document_type == "earnings_transcript",
            "Transcript layout supplied for non-transcript"
        )

        require(
            set(layout) <= self.TRANSCRIPT_LAYOUT_FIELDS,
            "Unexpected transcript layout fields"
        )

        return deepcopy(layout)

    def _validate_pages(
        self,
        document,
        records,
        source_mode
    ):

        require(
            isinstance(document, RegisteredDocument),
            "Invalid document registration"
        )

        require(
            document.metadata_status == "declared_unverified",
            "Unexpected document verification state"
        )

        require(
            isinstance(records, list) and bool(records),
            "No extracted pages supplied"
        )

        registered = document.to_dict()

        normalized = []
        pages = []

        for original in records:

            record = deepcopy(original)

            require(
                isinstance(record, dict),
                "Invalid extraction record"
            )

            metadata = record.get("metadata")

            require(
                isinstance(metadata, dict),
                "Missing extraction metadata"
            )

            for field in self.SOURCE_FIELDS:

                require(
                    field in metadata
                    and metadata[field] == registered[field],
                    f"Extraction identity mismatch: {field}"
                )

            # Legacy cached records may omit registration
            # fields introduced during Experiment 181.

            for field, value in registered.items():

                if field in metadata:

                    require(
                        metadata[field] == value,
                        f"Conflicting registration field: {field}"
                    )

                else:

                    require(
                        source_mode == "cached_regression",
                        f"Missing registration field: {field}"
                    )

                    metadata[field] = deepcopy(value)

            page = metadata.get("page")

            require(
                type(page) is int and page > 0,
                "Invalid physical page number"
            )

            require(
                isinstance(record.get("text"), str),
                "Invalid extracted text"
            )

            require(
                isinstance(record.get("extraction_method"), str),
                "Missing extraction method"
            )

            require(
                isinstance(record.get("review_flags"), list)
                and all(
                    isinstance(flag, str)
                    for flag in record["review_flags"]
                ),
                "Invalid extraction review flags"
            )

            require(
                record.get("source_fidelity_verified") is False,
                "Extraction must remain unverified"
            )

            pages.append(page)
            normalized.append(record)

        require(
            len(pages) == len(set(pages)),
            "Duplicate extraction page"
        )

        normalized.sort(
            key=lambda r: r["metadata"]["page"]
        )

        pages = sorted(pages)

        if source_mode == "fresh_extraction":

            require(
                pages == list(range(1, len(pages) + 1)),
                "Incomplete full-document page sequence"
            )

        return normalized, pages

    def _validate_chunk_references(
        self,
        document,
        children,
        parents,
        page_numbers
    ):

        registered = document.to_dict()

        all_records = parents + children

        ids = [
            item["chunk_id"]
            for item in all_records
        ]

        require(
            len(ids) == len(set(ids)),
            "Duplicate staged chunk identity"
        )

        parent_lookup = {
            item["chunk_id"]: item
            for item in parents
        }

        for item in all_records:

            metadata = item["metadata"]

            for field in self.SOURCE_FIELDS:

                require(
                    metadata.get(field) == registered[field],
                    f"Staged source mismatch: {field}"
                )

            require(
                metadata["page"] in page_numbers,
                "Unauthorized staged source page"
            )

            item_pages = metadata.get(
                "pages",
                [metadata["page"]]
            )

            require(
                bool(item_pages)
                and set(item_pages) <= set(page_numbers),
                "Unauthorized staged page range"
            )

            require(
                metadata.get("metadata_status")
                    == "declared_unverified",
                "Unexpected staged metadata status"
            )

            require(
                metadata.get("source_fidelity_verified") is False,
                "Unexpected source verification"
            )

            require(
                metadata.get("activation_ready") is False,
                "Unauthorized chunk activation"
            )

            require(
                isinstance(item["text"], str)
                and bool(item["text"].strip()),
                "Empty staged chunk"
            )

        for child in children:

            metadata = child["metadata"]

            for field in ["parent_id", "parent_turn_id"]:

                reference = metadata.get(field)

                if reference is None:
                    continue

                require(
                    reference in parent_lookup,
                    "Unresolved staged parent reference"
                )

                parent_meta = parent_lookup[
                    reference
                ]["metadata"]

                require(
                    parent_meta["document_id"]
                        == metadata["document_id"]

                    and parent_meta["page"]
                        == metadata["page"],

                    "Cross-source parent reference"
                )

    def _assemble(
        self,
        document,
        records,
        *,
        source_mode,
        transcript_layout=None
    ):

        require(
            source_mode in {
                "fresh_extraction",
                "cached_regression"
            },
            "Unsupported ingestion source mode"
        )

        layout = self._validate_layout(
            document,
            transcript_layout
        )

        records, page_numbers = self._validate_pages(
            document,
            records,
            source_mode
        )

        document_type = document.document_type

        packages = []

        if document_type == "earnings_transcript":

            packages.append(
                self._layout_chunker.chunk_transcript(
                    records,
                    **layout
                )
            )

        elif document_type == "annual_report":

            for record in records:

                packages.append(
                    self._layout_chunker.chunk_annual_page(
                        record
                    )
                )

        else:

            for record in records:

                packages.append(
                    self._common_chunker.chunk_page(
                        record
                    )
                )

        children = []
        parents = []
        audits = []
        flags = []

        for package in packages:

            require(
                package.get("activation_ready") is False,
                "Unexpected chunk package activation"
            )

            require(
                package.get("source_fidelity_verified") is False,
                "Unexpected chunk source verification"
            )

            children.extend(package["children"])
            parents.extend(package["parents"])

            flags.extend(
                package.get("review_flags", [])
            )

            # Preserve the original chunking audit without
            # duplicating the entire child and parent lists.

            audits.append({
                key: deepcopy(value)

                for key, value in package.items()

                if key not in {"children", "parents"}
            })

        self._validate_chunk_references(
            document,
            children,
            parents,
            page_numbers
        )

        if not children:

            flags.append(
                "no_searchable_document_content"
            )

        flags.append(
            "document_metadata_requires_verification"
        )

        flags.append(
            "document_source_fidelity_requires_review"
        )

        if source_mode == "cached_regression":

            flags.append(
                "cached_regression_not_certified_complete"
            )

        financial = self._fact_extractor.extract({
            "children": children,
            "parents": parents,
            "activation_ready": False
        })

        require(
            not financial["verified_financial_records"],
            "Unexpected verified financial records"
        )

        require(
            financial["activation_ready"] is False,
            "Unauthorized financial fact activation"
        )

        package = {
            "pipeline_version": PIPELINE_VERSION,

            "document": document.to_dict(),

            "source_mode": source_mode,

            "coverage": (
                "full_document_extraction"
                if source_mode == "fresh_extraction"
                else "cached_regression_sample"
            ),

            "physical_pages": page_numbers,

            "transcript_layout": layout,

            "extraction_records": records,

            "children": children,
            "parents": parents,

            "chunking_audits": audits,

            "financial_facts": financial,

            "review_flags": list(dict.fromkeys(flags)),

            "status": "staged_unverified",

            "source_fidelity_verified": False,
            "activation_ready": False
        }

        package["package_sha256"] = (
            package_fingerprint(package)
        )

        return package

    def ingest(
        self,
        path,
        *,
        company,
        document_type,
        document_period_end=None,
        publication_date=None,
        transcript_layout=None
    ):

        document, created = self.registry.register(
            path,
            company=company,
            document_type=document_type,
            document_period_end=document_period_end,
            publication_date=publication_date
        )

        # Validate layout before expensive extraction.

        self._validate_layout(
            document,
            transcript_layout
        )

        records = self.extraction_service.extract(
            path,
            document
        )

        package = self._assemble(
            document,
            records,
            source_mode="fresh_extraction",
            transcript_layout=transcript_layout
        )

        return {
            "registration_created": created,
            "package": package
        }

    def stage_cached_sample(
        self,
        document,
        records,
        *,
        transcript_layout=None
    ):

        # Explicit regression interface.
        # Cached samples are not certified as complete
        # fresh-document extractions.

        return self._assemble(
            document,
            records,
            source_mode="cached_regression",
            transcript_layout=transcript_layout
        )

    def validate_package(self, document, package):

        require(
            package.get("package_sha256")
                == package_fingerprint(package),
            "Staging package fingerprint mismatch"
        )

        require(
            package.get("document") == document.to_dict(),
            "Staging document identity mismatch"
        )

        # Replay only inexpensive deterministic operations.
        # No PDF extraction, model invocation or embedding.

        expected = self._assemble(
            document,

            package["extraction_records"],

            source_mode=package["source_mode"],

            transcript_layout=(
                package["transcript_layout"] or None
            )
        )

        require(
            expected == package,
            "Staging package replay mismatch"
        )

        return True
