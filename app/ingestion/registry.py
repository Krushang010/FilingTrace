"""Document identity, registration and declared metadata."""

from dataclasses import dataclass, asdict
from datetime import date
from pathlib import Path

import hashlib
import re


SUPPORTED_DOCUMENT_TYPES = frozenset({
    "annual_report",
    "investor_presentation",
    "earnings_transcript",
    "rating_update",
    "rating_withdrawal"
})

PERIOD_DOCUMENT_TYPES = frozenset({
    "annual_report",
    "investor_presentation",
    "earnings_transcript"
})

# Provisional local application safety limit.
DEFAULT_MAX_BYTES = 50 * 1024 * 1024


class DocumentRegistrationError(ValueError):
    pass


class DocumentIdentityError(DocumentRegistrationError):
    pass


def require(condition, message):

    if not condition:
        raise DocumentRegistrationError(message)


def normalize_date(value, field):

    if value is None:
        return None

    require(
        isinstance(value, str)
        and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value),
        f"{field} must use YYYY-MM-DD"
    )

    try:
        return date.fromisoformat(value).isoformat()

    except ValueError as error:
        raise DocumentRegistrationError(
            f"Invalid {field}"
        ) from error


def read_pdf_bytes(path, max_bytes=DEFAULT_MAX_BYTES):

    require(
        type(max_bytes) is int and max_bytes > 0,
        "Invalid file size limit"
    )

    path = Path(path)

    require(
        path.is_file(),
        "Document file not found"
    )

    require(
        path.suffix.casefold() == ".pdf",
        "Only PDF documents are currently supported"
    )

    # Read at most the authorized byte budget plus one.
    # Do not trust the filesystem size check alone.

    with path.open("rb") as file:
        data = file.read(max_bytes + 1)

    require(
        len(data) <= max_bytes,
        "Document exceeds the size limit"
    )

    # Initial signature check only.
    # Full structural validation belongs to extraction.

    require(
        re.match(rb"%PDF-[12]\.\d", data) is not None,
        "Invalid PDF signature"
    )

    return data


@dataclass(frozen=True)
class RegisteredDocument:

    document_id: str
    source_sha256: str
    company: str
    source: str
    document_type: str
    document_period_end: str | None
    publication_date: str | None
    size_bytes: int
    metadata_status: str = "declared_unverified"

    def to_dict(self):
        return asdict(self)


class DocumentRegistry:

    def __init__(self, max_bytes=DEFAULT_MAX_BYTES):

        require(
            type(max_bytes) is int and max_bytes > 0,
            "Invalid registration size limit"
        )

        self._max_bytes = max_bytes
        self._documents = {}

    def register(
        self,
        path,
        *,
        company,
        document_type,
        document_period_end=None,
        publication_date=None
    ):

        require(
            isinstance(company, str)
            and bool(company.strip()),
            "Company is required"
        )

        company = " ".join(company.split())

        require(
            isinstance(document_type, str)
            and document_type in SUPPORTED_DOCUMENT_TYPES,
            "Unsupported document type"
        )

        period_end = normalize_date(
            document_period_end,
            "document_period_end"
        )

        published = normalize_date(
            publication_date,
            "publication_date"
        )

        if document_type in PERIOD_DOCUMENT_TYPES:

            require(
                period_end is not None,
                "Reporting period is required"
            )

        else:

            require(
                published is not None,
                "Publication date is required for rating documents"
            )

        path = Path(path)

        data = read_pdf_bytes(
            path,
            max_bytes=self._max_bytes
        )

        source_hash = hashlib.sha256(data).hexdigest()

        record = RegisteredDocument(
            document_id=f"doc_{source_hash}",
            source_sha256=source_hash,
            company=company,
            source=path.name,
            document_type=document_type,
            document_period_end=period_end,
            publication_date=published,
            size_bytes=len(data)
        )

        existing = self._documents.get(source_hash)

        if existing is not None:

            # A renamed file may represent the same
            # document. Conflicting financial metadata
            # must not silently overwrite registration.

            identity_fields = (
                "company",
                "document_type",
                "document_period_end",
                "publication_date"
            )

            for field in identity_fields:

                if getattr(existing, field) != getattr(record, field):

                    raise DocumentIdentityError(
                        f"Conflicting document metadata: {field}"
                    )

            return existing, False

        self._documents[source_hash] = record

        return record, True

    def get(self, source_sha256):

        return self._documents.get(source_sha256)

    def records(self):

        return tuple(self._documents.values())

    def __len__(self):

        return len(self._documents)


def read_verified_pdf(path, record, max_bytes=DEFAULT_MAX_BYTES):

    # Extraction must consume these exact verified bytes,
    # rather than reopen the original path independently.

    data = read_pdf_bytes(path, max_bytes=max_bytes)

    actual_hash = hashlib.sha256(data).hexdigest()

    if (
        actual_hash != record.source_sha256
        or len(data) != record.size_bytes
        or record.document_id != f"doc_{actual_hash}"
    ):

        raise DocumentIdentityError(
            "Document content changed after registration"
        )

    return data
