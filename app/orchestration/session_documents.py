
"""Session-scoped document evidence without global knowledge activation."""

import re
import hashlib
from pathlib import Path
from copy import deepcopy

import pymupdf

from app.backend import session_directory
from app.storage.staging_store import StagingStore
from app.document_intake import (
    classify_document,
    extract_metadata_sample
)
from app.ingestion.registry import (
    PERIOD_DOCUMENT_TYPES
)


def normalize_text(text):
    return " ".join(text.split())


def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


TRANSCRIPT_TITLE = re.compile(
    r"\b(?:"
    r"transcript\s+of\s+(?:the\s+)?[^\n]{0,100}"
    r"(?:earnings|conference|analyst|investor)\s+call"
    r"|"
    r"(?:earnings|conference|analyst|investor)\s+"
    r"(?:conference\s+)?call\s+transcript"
    r")\b",
    re.I
)


def transcript_type_candidate(pages):

    for page, text in pages.items():

        normalized = normalize_text(text)
        match = TRANSCRIPT_TITLE.search(normalized)

        if match:
            return {
                "value": "earnings_transcript",
                "page": page,
                "quote": match.group(0)
            }

    return None


def classify_session_document(application, path):

    result = classify_document(application, path)

    if "document_type" not in result.get("missing_fields", []):
        return result

    if "readable_document_text" in result.get("missing_fields", []):
        return result

    candidate = transcript_type_candidate(
        extract_metadata_sample(path)
    )

    if candidate is None:
        return result

    result = deepcopy(result)
    metadata = result.setdefault("metadata", {})

    metadata["document_type"] = candidate["value"]

    required = {"company", "document_type"}

    if metadata["document_type"] in PERIOD_DOCUMENT_TYPES:
        required.add("document_period_end")

    missing = sorted(required.difference(metadata))

    result.update({
        "status": (
            "metadata_identified"
            if not missing
            else "clarification_required"
        ),
        "missing_fields": missing,
        "metadata_verified": False,
        "classification_fallback": candidate
    })

    return result


class SessionDocumentEvidence:

    def __init__(self, root, *, max_chars=1800):

        if type(max_chars) is not int or not 500 <= max_chars <= 4000:
            raise ValueError("Invalid evidence chunk budget")

        self.root = Path(root).resolve()
        self.max_chars = max_chars

    def _directory(self, session_id):

        if not isinstance(session_id, str) or not session_id:
            raise ValueError("Invalid session identity")

        directory = session_directory(
            self.root, session_id
        ).resolve()

        if not directory.is_relative_to(self.root):
            raise ValueError("Invalid session directory")

        return directory

    @staticmethod
    def _fingerprint(value):

        if not isinstance(value, str) or not re.fullmatch(
            r"[0-9a-f]{64}", value
        ):
            raise ValueError("Invalid document fingerprint")

        return value

    def _split_native(self, text):

        text = text.strip()
        chunks = []

        while text:

            if len(text) <= self.max_chars:
                chunks.append(text)
                break

            boundary = text.rfind(
                "\n", 0, self.max_chars + 1
            )

            if boundary < 1:
                boundary = text.rfind(
                    " ", 0, self.max_chars + 1
                )

            if boundary < 1:
                boundary = self.max_chars

            chunks.append(text[:boundary].strip())
            text = text[boundary:].lstrip()

        return [chunk for chunk in chunks if chunk]

    def _validated_staged_children(self, package, page, text):

        native = normalize_text(text)

        candidates = []
        coverage = []

        for child in package["children"]:

            metadata = child["metadata"]

            if metadata.get("pages", [metadata["page"]]) != [page]:
                continue

            if metadata["page"] != page:
                continue

            normalized = normalize_text(child["text"])

            offset = native.find(normalized)

            if normalized and offset >= 0:

                candidates.append(child)

                coverage.append((
                    offset,
                    offset + len(normalized)
                ))

        # Reuse staged chunks only if their combined text covers
        # the readable native page without substantive gaps.

        if not coverage:
            return []

        covered = 0

        for start, end in sorted(coverage):

            if start > covered and native[covered:start].strip():
                return []

            covered = max(covered, end)

        if native[covered:].strip():
            return []

        return candidates

    def load(self, session_id, package_sha256):

        package_sha256 = self._fingerprint(package_sha256)

        directory = self._directory(session_id)
        database = directory / "staging.db"

        if not database.is_file():
            raise KeyError("Session document unavailable")

        package = StagingStore(database).get(package_sha256)

        if (
            package["status"] != "staged_unverified"
            or package["activation_ready"] is not False
            or package["source_mode"] != "fresh_extraction"
        ):
            raise ValueError("Unsupported document evidence state")

        document = package["document"]

        source_hash = self._fingerprint(
            document["source_sha256"]
        )

        source_path = (
            directory / "sources" / (source_hash + ".pdf")
        ).resolve()

        if not source_path.is_relative_to(directory):
            raise ValueError("Invalid document source path")

        if not source_path.is_file():
            raise ValueError("Original source unavailable")

        if source_path.stat().st_size > 50 * 1024**2:
            raise ValueError("Document exceeds source limit")

        source_bytes = source_path.read_bytes()

        if digest_bytes(source_bytes) != source_hash:
            raise ValueError("Original document integrity mismatch")

        chunks = []
        empty_pages = []
        fallback_pages = []
        reused_children = 0

        with pymupdf.open(
            stream=source_bytes,
            filetype="pdf"
        ) as pdf:

            if pdf.needs_pass or not 1 <= len(pdf) <= 500:
                raise ValueError("Unsupported PDF structure")

            pages = list(range(1, len(pdf) + 1))

            if pages != package["physical_pages"]:
                raise ValueError("Source page inventory mismatch")

            for page in pages:

                text = pdf[page - 1].get_text()

                if not text.strip():
                    empty_pages.append(page)
                    continue

                selected = self._validated_staged_children(
                    package, page, text
                )

                if selected:

                    pieces = [
                        item["text"] for item in selected
                    ]

                    reused_children += len(selected)

                else:

                    # Separate native-text view. Never change the
                    # original structured extraction or repair values.

                    pieces = self._split_native(text)
                    fallback_pages.append(page)

                normalized_page = normalize_text(text)

                for position, piece in enumerate(pieces, 1):

                    if normalize_text(piece) not in normalized_page:
                        raise ValueError("Unsupported source excerpt")

                    metadata = deepcopy(document)

                    metadata.update({
                        "page": page,
                        "pages": [page],
                        "content_type": "native_page_excerpt",
                        "source_quote_verified": True,
                        "source_fidelity_verified": False,
                        "activation_ready": False,
                        "evidence_scope": "session_document_only",
                        "layout_verified": False
                    })

                    identifier = (
                        f"{document['document_id']}::"
                        f"{package_sha256[:16]}::"
                        f"native_page_{page}::part_{position}"
                    )

                    chunks.append({
                        "chunk_id": identifier,
                        "text": piece,
                        "metadata": metadata
                    })

        return {
            "status": (
                "text_evidence_ready"
                if chunks
                else "review_required"
            ),
            "package_sha256": package_sha256,
            "document": deepcopy(document),
            "chunks": chunks,
            "physical_pages": pages,
            "unreadable_text_pages": empty_pages,
            "native_fallback_pages": fallback_pages,
            "reused_staged_children": reused_children,
            "source_integrity_verified": True,
            "native_text_only": True,
            "layout_verified": False,
            "global_activation_authorized": False,
            "financial_facts_authorized": False,
            "review_flags": list(package["review_flags"])
        }
