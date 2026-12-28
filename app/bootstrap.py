"""Verified shared resources and request-scoped service assembly."""

from pathlib import Path
from copy import deepcopy
from types import SimpleNamespace

import hashlib
import json
import re

from app.storage.frozen_data import (
    load_frozen_v2,
    DataIntegrityError
)

from app.retrieval.service import RetrievalService
from app.retrieval.recovery import RecoveryIndexes, RecoveryService
from app.financial.service import FinancialService
from app.context.service import ContextService

from app.generation.gateway import (
    ModelGateway,
    load_frozen_model_settings
)

from app.generation.service import GenerationService
from app.verification.service import VerificationService

from app.orchestration.routing import RoutingService
from app.orchestration.nodes import IntegratedNodeService
from app.orchestration.graph import HybridWorkflow


FREEZE_RELATIVE = (
    "data/processed/evaluation/system_v2/freeze_178"
)

FROZEN_MANIFEST_SHA256 = (
    "46872d96895328b8942ddbfa6ababb512"
    "c8f3717ea8897b65a86bb9acafd5c76"
)

PAGE_RECORD_FIELDS = frozenset({
    "company",
    "source",
    "source_sha256",
    "document_type",
    "aliases",
    "printed_to_physical",
    "verified_physical_pages"
})


def require(condition, message):

    if not condition:
        raise DataIntegrityError(message)


def read_verified_source_policy(freeze):

    freeze = Path(freeze)

    manifest_bytes = (
        freeze / "manifest.json"
    ).read_bytes()

    require(
        hashlib.sha256(manifest_bytes).hexdigest()
        == FROZEN_MANIFEST_SHA256,

        "Frozen manifest identity mismatch"
    )

    manifest = json.loads(manifest_bytes)

    relative = "configuration/source_policy.json"

    entry = manifest["files"][relative]

    policy_bytes = (
        freeze / relative
    ).read_bytes()

    require(
        len(policy_bytes) == entry["size_bytes"],

        "Source policy size mismatch"
    )

    require(
        hashlib.sha256(policy_bytes).hexdigest()
        == entry["sha256"],

        "Source policy hash mismatch"
    )

    return json.loads(policy_bytes)


def find_page_registry(policy):

    # The policy artifact is already hash-verified.
    # Locate the actual registry by its complete record
    # contract, rather than guessing a dictionary key.

    candidates = []

    def visit(value):

        if isinstance(value, list):

            if value and all(
                isinstance(record, dict)
                and PAGE_RECORD_FIELDS <= set(record)

                for record in value
            ):

                candidates.append(value)
                return

            for item in value:
                visit(item)

        elif isinstance(value, dict):

            for item in value.values():
                visit(item)

    visit(policy)

    require(
        len(candidates) == 1,

        "Expected exactly one verified page registry"
    )

    return deepcopy(candidates[0])


def normalize_page_registry(records):

    normalized = []
    seen = set()

    for record in records:

        require(
            PAGE_RECORD_FIELDS <= set(record),

            "Incomplete page registry record"
        )

        for field in [
            "company", "source", "document_type"
        ]:

            require(
                isinstance(record[field], str)
                and bool(record[field].strip()),

                "Invalid page registry metadata"
            )

        require(
            isinstance(record["source_sha256"], str)
            and re.fullmatch(
                r"[0-9a-f]{64}",
                record["source_sha256"]
            ) is not None,

            "Invalid source fingerprint"
        )

        aliases = record["aliases"]

        require(
            isinstance(aliases, list)
            and bool(aliases)
            and all(
                isinstance(alias, str)
                and bool(alias.strip())
                and alias == alias.strip().casefold()

                for alias in aliases
            ),

            "Invalid document aliases"
        )

        pages = record["verified_physical_pages"]

        require(
            isinstance(pages, list)
            and bool(pages)
            and all(
                type(page) is int and page > 0
                for page in pages
            )
            and len(pages) == len(set(pages)),

            "Invalid verified physical pages"
        )

        raw_mapping = record["printed_to_physical"]

        require(
            isinstance(raw_mapping, dict),

            "Invalid printed slide mapping"
        )

        mapping = {}

        # JSON serializes integer dictionary keys as
        # strings. Restore their original Python type.

        for printed, physical in raw_mapping.items():

            valid_key = (
                type(printed) is int and printed > 0
            ) or (
                isinstance(printed, str)
                and re.fullmatch(
                    r"[1-9][0-9]*", printed
                ) is not None
            )

            require(
                valid_key
                and type(physical) is int
                and physical in pages,

                "Unverified slide-to-page mapping"
            )

            printed_number = int(printed)

            require(
                printed_number not in mapping,

                "Duplicate printed slide mapping"
            )

            mapping[printed_number] = physical

        identity = (
            record["company"],
            record["source_sha256"]
        )

        require(
            identity not in seen,

            "Duplicate source registry record"
        )

        seen.add(identity)

        normalized.append({
            **deepcopy(record),
            "printed_to_physical": mapping
        })

    return normalized


def load_verified_page_registry(root, retrieval):

    freeze = Path(root) / FREEZE_RELATIVE

    policy = read_verified_source_policy(freeze)

    records = normalize_page_registry(
        find_page_registry(policy)
    )

    # Cross-check each authorized page against the
    # active, already verified knowledge base.

    for record in records:

        for page in record["verified_physical_pages"]:

            scope = {
                "company": record["company"],
                "document_types": [record["document_type"]],
                "accounting_basis": None,
                "explicit_source": None,
                "source_sha256": record["source_sha256"],
                "allowed_pdf_pages": [page]
            }

            chunks = retrieval.select_exact_page(scope)

            require(
                bool(chunks),

                "Verified page has no authorized evidence"
            )

            require(
                all(
                    chunk["metadata"]["source"]
                    == record["source"]

                    for chunk in chunks
                ),

                "Page registry source mismatch"
            )

    return records


class ApplicationResources:

    def __init__(self, root):

        self.root = Path(root).resolve()

        # Initialize shared verified resources once.

        self.knowledge_base = load_frozen_v2(
            self.root
        )

        self.settings, self.prompts = (
            load_frozen_model_settings(self.root)
        )

        self.retrieval = RetrievalService(
            self.knowledge_base
        )

        self.financial = FinancialService(
            self.knowledge_base
        )

        self.context = ContextService(
            self.knowledge_base
        )

        # Explicitly reuse the existing sparse index.
        # No second BM25 index is constructed.

        self.recovery_indexes = RecoveryIndexes(
            self.knowledge_base,
            self.retrieval._bm25
        )

        self._page_registry = (
            load_verified_page_registry(
                self.root,
                self.retrieval
            )
        )

    def page_registry(self):

        return deepcopy(self._page_registry)

    def create_request(self, provider):

        # Provider creation remains the caller's
        # responsibility. No credentials are loaded here.

        gateway = ModelGateway(
            provider,
            self.settings
        )

        router = RoutingService(
            self.knowledge_base,
            gateway,
            self.prompts
        )

        verifier = VerificationService(
            gateway,
            self.prompts,
            self.knowledge_base.trusted_chunk_hashes
        )

        generator = GenerationService(
            gateway,
            verifier,
            self.prompts
        )

        recovery = RecoveryService(
            self.recovery_indexes,
            self.retrieval,
            self.context,
            gateway,
            verifier,
            generator.validate_state
        )

        nodes = IntegratedNodeService(
            self.retrieval,
            recovery,
            self.recovery_indexes,
            verifier,
            generator,
            self.prompts,
            self.page_registry()
        )

        workflow = HybridWorkflow(nodes)

        return SimpleNamespace(
            gateway=gateway,
            router=router,
            verifier=verifier,
            generator=generator,
            recovery=recovery,
            nodes=nodes,
            workflow=workflow
        )

    def diagnostics(self):

        return {
            "corpus_chunks": len(self.knowledge_base.corpus),
            "embedding_shape": tuple(
                self.knowledge_base.vectors.shape
            ),
            "financial_records": len(
                self.knowledge_base.financial_registry
            ),
            "frozen_prompts": len(self.prompts),
            "verified_page_records": len(self._page_registry),
            "shared_bm25_index": (
                self.recovery_indexes._sparse
                is self.retrieval._bm25
            ),
            "recovery_indexes":
                self.recovery_indexes.diagnostics(),
            "credentials_loaded": False,
            "notebook_dependencies": False
        }
