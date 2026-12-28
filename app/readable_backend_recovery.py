
"""Non-blocking document research with explicit metadata limitations."""

import hashlib
import inspect
import json
import re

import pymupdf

from pathlib import Path
from fastapi import Request, Header, Query, HTTPException
from starlette.concurrency import run_in_threadpool

from app.document_backend_v2 import MetadataClarification
from app.orchestration.session_documents import (
    SessionDocumentEvidence,
    normalize_text
)
from app.persistent_backend_v4 import PENDING, capture_context
from app.upload_first_backend import create_upload_first_backend


DATE_FIELDS = {
    "document_period_end",
    "publication_date"
}


def canonical(value):

    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False
    ).encode("utf-8")


class ReadableDocumentEvidence(SessionDocumentEvidence):

    def pending_directory(self, session_id, pending_id):

        self._fingerprint(pending_id)

        directory = self._directory(session_id)

        pending = (
            directory / "pending" / pending_id
        ).resolve()

        if not pending.is_relative_to(directory):
            raise ValueError("Invalid document boundary")

        return pending

    def prepare_pending(self, session_id, pending_id):

        pending = self.pending_directory(
            session_id, pending_id
        )

        record = json.loads(
            (pending / "metadata.json").read_text(
                encoding="utf-8"
            )
        )

        metadata = record.get("metadata") or {}
        missing = set(record.get("missing_fields") or [])
        if not isinstance(metadata, dict):
            raise ValueError("Invalid pending metadata")
        # Unknown metadata is not evidence of an unreadable PDF.
        # The native snapshot below checks every page and the source hash.

        manifest = {
            "mode": "native_text_unverified_metadata_v1",
            "source": record["filename"],
            "source_sha256": pending_id,
            "metadata": metadata,
            "missing_fields": sorted(missing)
        }

        package = hashlib.sha256(
            canonical(manifest)
        ).hexdigest()

        snapshot = self.native_snapshot(
            session_id, package, manifest
        )

        if snapshot["status"] != "text_evidence_ready":
            raise ValueError("No usable native text")

        directory = (
            self._directory(session_id) / "native_packages"
        )

        directory.mkdir(parents=True, exist_ok=True)

        target = directory / f"{package}.json"

        temporary = target.with_suffix(".tmp")

        temporary.write_bytes(canonical(manifest))
        temporary.replace(target)

        return {
            "status": "text_evidence_ready",
            "research_ready": True,
            "source": manifest["source"],
            "source_sha256": pending_id,
            "package_sha256": package,
            "pending_id": pending_id,
            "identified_metadata": metadata,
            "unresolved_metadata": sorted(missing),
            "metadata_verified": False,
            "staging_status": "native_text_only",
            "physical_pages": snapshot["physical_pages"],
            "unreadable_text_pages": snapshot[
                "unreadable_text_pages"
            ],
            "evidence_chunks": len(snapshot["chunks"]),
            "native_text_only": True,
            "embedding_index_state": "lazy",
            "global_activation_authorized": False,
            "financial_facts_authorized": False
        }

    def native_snapshot(self, session_id, package, manifest):

        if hashlib.sha256(
            canonical(manifest)
        ).hexdigest() != package:

            raise ValueError("Manifest integrity failure")

        if manifest["mode"] != "native_text_unverified_metadata_v1":
            raise ValueError("Unsupported native evidence mode")

        digest = manifest["source_sha256"]

        pending = self.pending_directory(
            session_id, digest
        )

        path = (pending / "original.pdf").resolve()

        if not path.is_relative_to(pending):
            raise ValueError("Invalid source path")

        raw = path.read_bytes()

        if not 0 < len(raw) <= 50 * 1024**2:
            raise ValueError("Invalid source size")

        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("Source integrity failure")

        document = {
            **manifest["metadata"],
            "company": manifest["metadata"].get("company"),
            "document_type": manifest["metadata"].get("document_type"),
            "document_id": f"native_{package}",
            "source": manifest["source"],
            "source_sha256": digest,
            "document_period_end": manifest["metadata"].get(
                "document_period_end"
            ),
            "publication_date": manifest["metadata"].get(
                "publication_date"
            ),
            "metadata_verified": False
        }

        chunks = []
        empty_pages = []

        with pymupdf.open(
            stream=raw,
            filetype="pdf"
        ) as pdf:

            if pdf.needs_pass or not 1 <= len(pdf) <= 500:
                raise ValueError("Unsupported PDF")

            pages = list(range(1, len(pdf) + 1))

            for page_number in pages:

                text = pdf[page_number - 1].get_text()

                if not text.strip():

                    empty_pages.append(page_number)
                    continue

                for i, piece in enumerate(
                    self._split_native(text), 1
                ):

                    if normalize_text(piece) not in normalize_text(text):
                        raise ValueError("Unsupported source excerpt")

                    chunks.append({
                        "chunk_id": (
                            f"{package}::page_{page_number}::part_{i}"
                        ),
                        "text": piece,
                        "metadata": {
                            **document,
                            "page": page_number,
                            "pages": [page_number],
                            "content_type": "native_page_excerpt",
                            "source_quote_verified": True,
                            "source_fidelity_verified": False,
                            "layout_verified": False,
                            "activation_ready": False,
                            "evidence_scope": "session_document_only"
                        }
                    })

        return {
            "status": (
                "text_evidence_ready"
                if chunks else "review_required"
            ),
            "package_sha256": package,
            "document": document,
            "chunks": chunks,
            "physical_pages": pages,
            "unreadable_text_pages": empty_pages,
            "native_fallback_pages": pages,
            "reused_staged_children": 0,
            "source_integrity_verified": True,
            "native_text_only": True,
            "layout_verified": False,
            "global_activation_authorized": False,
            "financial_facts_authorized": False,
            "review_flags": [
                "unresolved_financial_metadata"
            ]
        }

    def load(self, session_id, package_sha256):

        self._fingerprint(package_sha256)

        directory = self._directory(session_id)

        manifest = (
            directory
            / "native_packages"
            / f"{package_sha256}.json"
        ).resolve()

        if not manifest.is_relative_to(directory):
            raise ValueError("Invalid package boundary")

        if manifest.is_file():

            return self.native_snapshot(
                session_id,
                package_sha256,
                json.loads(manifest.read_text(encoding="utf-8"))
            )

        # Preserve every existing verified ingestion pathway.

        return super().load(session_id, package_sha256)


# ============================================================
# 2. Narrow integration with existing document endpoints
# ============================================================

def create_readable_backend(application, **options):

    api = create_upload_first_backend(
        application, **options
    )

    registry = api.state.sessions

    def find_post(path):

        matches = [
            route for route in api.router.routes
            if getattr(route, "path", None) == path
            and "POST" in (getattr(route, "methods", None) or set())
        ]

        if len(matches) != 1:
            raise RuntimeError(f"Unexpected endpoint: {path}")

        return matches[0]

    ask_route = find_post("/documents/ask")
    upload_route = find_post("/documents/auto-upload")
    clarify_route = find_post("/documents/clarify")

    research = inspect.getclosurevars(
        ask_route.endpoint
    ).nonlocals["research"]

    if not isinstance(research.evidence, SessionDocumentEvidence):
        raise RuntimeError("Unexpected evidence service")

    evidence = ReadableDocumentEvidence(
        options["data_root"]
    )

    research.evidence = evidence

    original_plan = research._plan_summary

    def plan(snapshot):
        if snapshot["document"].get("company"):
            return original_plan(snapshot)

        from copy import deepcopy
        from app.context.service import build_compact_context

        chunks = deepcopy(snapshot["chunks"])
        doc = snapshot["document"]
        info = {
            "company": None, "source": doc["source"],
            "source_sha256": doc["source_sha256"],
            "document_type": doc.get("document_type"),
            "document_period_end": doc.get("document_period_end"),
            "publication_date": doc.get("publication_date"),
            "scope": "session_native_text_only",
            "original_pdf_completeness_verified": False,
            "indexed_chunks": len(chunks), "processed_chunks": 0,
            "batches": 0, "verified_batches": 0, "represented_batches": 0,
            "verified_claims": 0, "released_claims": 0,
            "maximum_model_calls": 0, "status": "clarification_required"
        }
        groups, current = [], []
        for i, chunk in enumerate(chunks, 1):
            chunk["evidence_id"] = f"E{i}"
            if len(build_compact_context([chunk])) > 18000:
                info["reason"] = "An intact evidence unit exceeds the batch budget."
                return info, []
            if current and (len(current) >= research.batch_chunks or
                            len(build_compact_context(current + [chunk])) > 18000):
                groups.append(current)
                current = []
            current.append(chunk)
        if current:
            groups.append(current)
        if not groups or len(groups) > research.max_batches:
            info["reason"] = "Document exceeds the approved summary budget or contains no text."
            return info, []
        info.update(batches=len(groups), maximum_model_calls=len(groups)+2,
                    status="ready", source_identity="recorded_fingerprint")
        return info, groups

    research._plan_summary = plan

    api.state.readable_evidence = evidence
    api.state.document_research_service = research

    original_upload = upload_route.endpoint
    original_clarify = clarify_route.endpoint

    api.router.routes.remove(upload_route)

    @api.post("/documents/auto-upload")
    async def upload(
        request: Request,
        x_session_id: str = Header(),
        filename: str = Query(min_length=5, max_length=150)
    ):

        result = await original_upload(
            request=request,
            x_session_id=x_session_id,
            filename=filename
        )

        missing = set(result.get("missing_fields", []))

        if (
            result.get("status") == "clarification_required"
            and result.get("pending_id")
        ):

            try:
                prepared = await run_in_threadpool(
                    evidence.prepare_pending,
                    x_session_id,
                    result["pending_id"]
                )
            except (ValueError, FileNotFoundError):
                # Keep pending bytes and report a genuine readability problem.
                return {
                    **result,
                    "status": "unreadable_document",
                    "research_ready": False,
                    "message": "No usable native PDF text could be prepared."
                }

            prepared["classification_llm_tokens"] = result.get(
                "llm_tokens", 0
            )

            # Complete the existing durable upload checkpoint.
            # Do not create a second request or repeat classification.

            envelope = PENDING.get()

            if not envelope or envelope["checkpoint"] is None:
                raise RuntimeError("Missing durable upload checkpoint")

            with registry._lock:

                session = registry._entries[
                    x_session_id
                ]["session"]

                session._clear_active()
                session._document_last = None

                envelope["checkpoint"]["context"].update(
                    capture_context(session, x_session_id)
                )

            return prepared

        return result

    api.router.routes.insert(0, api.router.routes.pop())

    api.router.routes.remove(clarify_route)

    @api.post("/documents/clarify")
    def clarify(
        body: MetadataClarification,
        x_session_id: str = Header()
    ):

        if body.metadata:

            return original_clarify(
                body=body,
                x_session_id=x_session_id
            )

        # Recover an already classified, readable pending PDF
        # without inventing the missing date.

        with registry.lease(x_session_id) as session:

            try:

                prepared = evidence.prepare_pending(
                    x_session_id,
                    body.pending_id
                )

            except FileNotFoundError:

                raise HTTPException(
                    404, "Pending document unavailable"
                ) from None

            except ValueError:

                raise HTTPException(
                    422, "No usable native PDF text could be prepared"
                ) from None

            session._clear_active()
            session._document_last = None
            session._document_session_id = x_session_id

            return prepared

    api.router.routes.insert(0, api.router.routes.pop())

    return api
