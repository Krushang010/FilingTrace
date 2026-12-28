"""Verified PDF extraction and conservative fidelity diagnostics."""

from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import re
import pymupdf

from app.ingestion.registry import (
    read_verified_pdf,
    DEFAULT_MAX_BYTES,
    SUPPORTED_DOCUMENT_TYPES
)


STRUCTURED_DOCUMENT_TYPES = frozenset({
    "annual_report",
    "investor_presentation"
})

DEFAULT_MAX_PAGES = 500


class DocumentExtractionError(ValueError):
    pass


def numeric_inventory(text):

    # Diagnostic comparison only.
    # Preserve signs, decimals, commas and percentages.

    pattern = r"(?<!\w)[+\-−]?\d+(?:,\d+)*(?:\.\d+)?%?"

    return Counter(re.findall(pattern, text))


def compare_numeric_content(native_text, extracted_text):

    native = numeric_inventory(native_text)
    extracted = numeric_inventory(extracted_text)

    missing = native - extracted
    additional = extracted - native

    native_count = sum(native.values())

    matched_count = sum(
        (native & extracted).values()
    )

    return {
        "native_numeric_count": native_count,
        "extracted_numeric_count": sum(extracted.values()),

        "numeric_retention": (
            matched_count / native_count
            if native_count else None
        ),

        "missing_numeric_tokens": dict(missing),
        "additional_numeric_tokens": dict(additional),

        "numeric_discrepancy": bool(
            missing or additional
        )
    }


class ExtractionService:

    def __init__(
        self,
        structured_converter=None,
        *,
        max_pages=DEFAULT_MAX_PAGES,
        max_bytes=DEFAULT_MAX_BYTES
    ):

        if type(max_pages) is not int or max_pages <= 0:
            raise ValueError("Invalid page limit")

        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError("Invalid byte limit")

        self._converter = structured_converter
        self._max_pages = max_pages
        self._max_bytes = max_bytes

    @staticmethod
    def preferred_parser(document_type):

        if document_type not in SUPPORTED_DOCUMENT_TYPES:
            raise DocumentExtractionError(
                "Unsupported document type"
            )

        if document_type in STRUCTURED_DOCUMENT_TYPES:
            return "docling"

        return "pymupdf"

    def _open_verified_pdf(self, data):

        try:

            pdf = pymupdf.open(
                stream=data,
                filetype="pdf"
            )

        except Exception as error:

            raise DocumentExtractionError(
                "PDF structural validation failed"
            ) from error

        if pdf.needs_pass:

            pdf.close()

            raise DocumentExtractionError(
                "Password-protected PDF is unsupported"
            )

        if pdf.is_repaired:

            pdf.close()

            raise DocumentExtractionError(
                "PDF required structural repair"
            )

        if not 0 < pdf.page_count <= self._max_pages:

            pdf.close()

            raise DocumentExtractionError(
                "PDF page count outside permitted limits"
            )

        return pdf

    def _extract_structured_page(self, path, page_number):

        result = self._converter.convert(
            path,
            page_range=(page_number, page_number)
        )

        status = getattr(
            result.status,
            "value",
            result.status
        )

        return {
            "text": result.document.export_to_markdown(),
            "status": str(status),
            "tables": len(result.document.tables)
        }

    def extract(self, path, registered_document):

        # Consume exactly the bytes that were registered.
        # Do not independently reopen an unverified PDF.

        data = read_verified_pdf(
            path,
            registered_document,
            max_bytes=self._max_bytes
        )

        parser = self.preferred_parser(
            registered_document.document_type
        )

        if parser == "docling" and self._converter is None:

            raise DocumentExtractionError(
                "Structured converter is not configured"
            )

        pages = []

        with self._open_verified_pdf(data) as pdf:

            with TemporaryDirectory() as directory:

                verified_path = None

                if parser == "docling":

                    # The converter receives a temporary
                    # copy of the already verified bytes.

                    verified_path = (
                        Path(directory) / "verified_source.pdf"
                    )

                    verified_path.write_bytes(data)

                for page in pdf:

                    page_number = page.number + 1

                    native_text = page.get_text()

                    image_count = len(
                        page.get_images(full=True)
                    )

                    drawing_count = len(
                        page.get_drawings()
                    )

                    flags = []

                    selected_text = native_text
                    actual_parser = parser

                    parser_status = "native_text_extracted"
                    table_count = None
                    structured_text = None
                    parser_error_type = None

                    if parser == "docling":

                        try:

                            result = self._extract_structured_page(
                                verified_path,
                                page_number
                            )

                            structured_text = result["text"]
                            parser_status = result["status"]
                            table_count = result["tables"]

                            if not isinstance(structured_text, str):

                                raise TypeError(
                                    "Invalid structured text"
                                )

                            if (
                                parser_status == "success"
                                and structured_text.strip()
                            ):

                                selected_text = structured_text

                            else:

                                actual_parser = "pymupdf"

                                flags.append(
                                    "structured_extraction_incomplete"
                                )

                        except Exception as error:

                            actual_parser = "pymupdf"
                            selected_text = native_text

                            parser_status = (
                                "structured_extraction_failed"
                            )

                            parser_error_type = (
                                type(error).__name__
                            )

                            flags.append(
                                "structured_extraction_failed"
                            )

                    if not selected_text.strip():

                        flags.append("empty_extracted_text")

                    if image_count or drawing_count:

                        flags.append(
                            "visual_content_requires_assessment"
                        )

                    # Compare the structured output against
                    # native text, including incomplete output.

                    comparison_text = (
                        structured_text
                        if isinstance(structured_text, str)
                        else selected_text
                    )

                    numeric_diagnostics = compare_numeric_content(
                        native_text,
                        comparison_text
                    )

                    if numeric_diagnostics["numeric_discrepancy"]:

                        flags.append(
                            "numeric_content_discrepancy"
                        )

                    metadata = {
                        **registered_document.to_dict(),
                        "page": page_number
                    }

                    pages.append({
                        "metadata": metadata,

                        "native_text": native_text,
                        "structured_text": structured_text,
                        "text": selected_text,

                        "preferred_parser": parser,
                        "extraction_method": actual_parser,

                        "status": parser_status,

                        "tables": table_count,
                        "image_count": image_count,
                        "drawing_count": drawing_count,

                        "parser_error_type": parser_error_type,

                        "numeric_diagnostics":
                            numeric_diagnostics,

                        "review_flags": flags,

                        "review_required": bool(flags),

                        # Neither parser output nor matching
                        # numbers establish source accuracy.
                        "source_fidelity_verified": False
                    })

                if len(pages) != pdf.page_count:

                    raise DocumentExtractionError(
                        "Incomplete page extraction inventory"
                    )

        return pages
