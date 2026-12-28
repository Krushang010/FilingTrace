
"""Local research backend with bounded document staging."""

from hashlib import sha256
from inspect import getfile
from importlib.metadata import version
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory

import os
import re
import pymupdf

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api import create_api
from app.ingestion.extraction import ExtractionService
from app.storage.frozen_data import sha256_file
from app.storage.processing_cache import (
    CachedIngestionService,
    ProcessingCache
)
from app.storage.staging_store import StagingStore


def session_directory(root, session_id):
    return Path(root) / sha256(session_id.encode()).hexdigest()


class UploadStager:

    def __init__(
        self, root, max_bytes,
        structured_converter=None,
        converter_identity=None
    ):

        if (
            type(max_bytes) is not int
            or not 1 <= max_bytes <= 50 * 1024**2
        ):
            raise ValueError("Invalid upload limit")

        if structured_converter is not None and not (
            isinstance(converter_identity, str)
            and converter_identity.strip()
        ):
            raise ValueError("Explicit converter identity required")

        self.root = Path(root).resolve()
        self.max_bytes = max_bytes
        self.converter = structured_converter

        self.converter_identity = (
            converter_identity
            if structured_converter is not None
            else "native_fallback_only"
        )

        self.splitter_version = version("langchain-text-splitters")

        self.versions = {
            p.name: sha256_file(p)
            for p in Path(
                getfile(ExtractionService)
            ).parent.glob("*.py")
        }

    def stage(self, directory, path, metadata):

        cache = ProcessingCache(directory / "processing.db")

        service = CachedIngestionService(
            cache,
            namespace="session_upload_v1",
            parser_identity={
                "modules": self.versions,
                "pymupdf": pymupdf.VersionBind,
                "converter": self.converter_identity,
                "max_bytes": self.max_bytes,
                "max_pages": 500
            },
            chunker_identity={
                "modules": self.versions,
                "text_splitters": self.splitter_version
            },
            extractor=ExtractionService(
                structured_converter=self.converter,
                max_bytes=self.max_bytes,
                max_pages=500
            )
        )

        package = service.ingest(path, **metadata)["package"]

        document = package["document"]
        digest = document["source_sha256"]

        if sha256_file(path) != digest:
            raise RuntimeError("Source changed")

        # Preserve original bytes for evidence review.
        source_dir = directory / "sources"
        source_dir.mkdir(exist_ok=True)

        target = source_dir / (digest + ".pdf")

        if not target.exists():
            os.replace(path, target)

        if sha256_file(target) != digest:
            raise RuntimeError("Stored source mismatch")

        store = StagingStore(directory / "staging.db")

        created = store.stage(package)
        package_hash = package["package_sha256"]

        recovered = store.get(package_hash)

        if (
            recovered["activation_ready"] is not False
            or recovered["status"] != "staged_unverified"
        ):
            raise RuntimeError("Invalid staging boundary")

        return {
            "status": "staged_unverified",
            "activation_ready": False,
            "document_id": document["document_id"],
            "source": document["source"],
            "source_sha256": digest,
            "package_sha256": package_hash,
            "staged_package_created": created,
            "package_cache_hit": service.events[-1]["package_hit"],
            "indexed_for_research": False
        }


def create_backend(
    application, *,
    data_root,
    max_upload_bytes=50 * 1024**2,
    structured_converter=None,
    converter_identity=None,
    **api_options
):

    # Shared converter concurrency is not yet production validated.
    if structured_converter is not None and api_options.get("max_parallel", 1) != 1:
        raise ValueError("Structured uploads require serial admission")

    core = create_api(application, **api_options)
    registry = core.state.sessions

    stager = UploadStager(
        data_root,
        max_upload_bytes,
        structured_converter,
        converter_identity
    )

    uploads = FastAPI(
        title="Financial RAG Document Staging",
        debug=False
    )

    root = FastAPI(
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        debug=False
    )

    root.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["localhost", "127.0.0.1", "testserver"]
    )

    root.state.sessions = registry

    @uploads.exception_handler(RequestValidationError)
    async def invalid_request(request, error):
        return JSONResponse(
            {"detail": "Invalid upload metadata"},
            status_code=422
        )

    @uploads.post("/upload")
    async def upload(
        request: Request,
        x_session_id: str = Header(),
        filename: str = Query(min_length=5, max_length=150),
        company: str = Query(min_length=1, max_length=200),
        document_type: str = Query(min_length=1, max_length=40),
        document_period_end: str | None = Query(
            default=None, max_length=10
        ),
        publication_date: str | None = Query(
            default=None, max_length=10
        )
    ):

        if (
            not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9 ._-]*\.pdf",
                filename,
                re.I
            )
            or PureWindowsPath(filename).is_reserved()
        ):
            raise HTTPException(422, "Invalid PDF filename")

        content_type = (
            request.headers.get("content-type", "")
            .split(";")[0].strip().lower()
        )

        if content_type != "application/pdf":
            raise HTTPException(415, "PDF body required")

        length = request.headers.get("content-length")

        if length is not None:

            if not length.isdecimal():
                raise HTTPException(400, "Invalid content length")

            if int(length) > stager.max_bytes:
                raise HTTPException(413, "PDF exceeds upload budget")

        with registry.lease(x_session_id):

            directory = session_directory(stager.root, x_session_id)
            directory.mkdir(parents=True, exist_ok=True)

            try:
                with TemporaryDirectory(dir=directory) as temp:

                    path = Path(temp) / filename
                    count = 0

                    with path.open("wb") as file:

                        async for part in request.stream():
                            count += len(part)

                            if count > stager.max_bytes:
                                raise HTTPException(
                                    413, "PDF exceeds upload budget"
                                )

                            file.write(part)

                    if not count:
                        raise HTTPException(422, "Empty PDF")

                    # Extraction runs outside the async event loop.
                    return await run_in_threadpool(
                        stager.stage,
                        directory,
                        path,
                        {
                            "company": company,
                            "document_type": document_type,
                            "document_period_end": document_period_end,
                            "publication_date": publication_date
                        }
                    )

            except HTTPException:
                raise

            except ValueError:
                raise HTTPException(
                    422, "Document could not be staged safely"
                ) from None

            except Exception:
                raise HTTPException(
                    500, "Document staging failed safely"
                ) from None

    # Separate upload budget; existing JSON request budget unchanged.
    root.mount("/documents", uploads)
    root.mount("/", core)

    return root


def serve_local(api, port=8000):
    import uvicorn

    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid local server port")

    uvicorn.run(
        api,
        host="127.0.0.1",
        port=port,
        access_log=False
    )
