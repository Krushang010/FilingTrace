from pathlib import Path
from dataclasses import dataclass
from collections import Counter
import hashlib
import json

import numpy as np


class DataIntegrityError(RuntimeError):
    """Raised when persisted knowledge assets fail validation."""


def require(condition, message):
    if not condition:
        raise DataIntegrityError(message)


def load_json(path):
    with path.open("r", encoding="utf-8-sig") as file:
        return json.load(file)


def load_jsonl(path):
    with path.open("r", encoding="utf-8-sig") as file:
        return [
            json.loads(line)
            for line in file
            if line.strip()
        ]


def sha256_file(path):
    digest = hashlib.sha256()

    with path.open("rb") as file:
        for block in iter(
            lambda: file.read(1024**2), b""
        ):
            digest.update(block)

    return digest.hexdigest()


def evidence_hash(chunk):
    # Preserve the exact Experiment 164 hash contract.

    content = {
        key: value
        for key, value in chunk.items()
        if key != "evidence_id"
    }

    canonical = json.dumps(
        content,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False
    )

    return hashlib.sha256(
        canonical.encode("utf-8")
    ).hexdigest()


def vector_hash(vectors):
    return hashlib.sha256(
        memoryview(
            np.ascontiguousarray(vectors)
        ).cast("B")
    ).hexdigest()


@dataclass
class FrozenKnowledgeBase:
    corpus: list
    vectors: np.ndarray
    parents: list
    financial_records: list
    financial_registry: dict
    retrieval_config: dict
    index_by_id: dict
    trusted_chunk_hashes: dict
    diagnostics: dict


def load_frozen_v2(root: Path) -> FrozenKnowledgeBase:

    root = Path(root).resolve()

    freeze = (
        root
        / "data/processed/evaluation/system_v2/freeze_178"
    )

    # ---------------------------------------------
    # A. Establish trusted configuration
    # ---------------------------------------------

    manifest_path = freeze / "manifest.json"

    require(
        sha256_file(manifest_path) ==
        "46872d96895328b8942ddbfa6ababb512"
        "c8f3717ea8897b65a86bb9acafd5c76",
        "System V2 manifest integrity mismatch"
    )

    manifest = load_json(manifest_path)

    def verified_snapshot_json(relative):

        entry = manifest["files"][relative]
        path = freeze / relative

        require(
            path.is_file(),
            f"Missing snapshot file: {relative}"
        )

        require(
            path.stat().st_size == entry["size_bytes"]
            and sha256_file(path) == entry["sha256"],
            f"Snapshot integrity mismatch: {relative}"
        )

        return load_json(path)

    dependencies = verified_snapshot_json(
        "configuration/data_dependency_manifest.json"
    )

    registry_snapshot = verified_snapshot_json(
        "configuration/financial_registry.json"
    )

    expected_hashes = {
        **{
            path: entry["sha256"]
            for path, entry in dependencies[
                "original_v1_dependencies"
            ].items()
        },
        **dependencies["correction_dependencies"]
    }

    # ---------------------------------------------
    # B. Verify all eight input assets
    # ---------------------------------------------

    retrieval = root / "data/processed/retrieval/v5"

    correction = (
        root
        / "data/processed/evaluation/phase10/source_fidelity_165"
    )

    assets = {
        "corpus": retrieval / "search_corpus.jsonl",
        "vectors": retrieval / "dense_vectors.npz",
        "parents": retrieval / "parent_store.jsonl",
        "financial_records":
            retrieval / "financial_records.jsonl",
        "retrieval_config":
            retrieval / "retrieval_config.json",
        "correction_bundle":
            correction / "correction_bundle_v1.json",
        "corrected_parents":
            correction / "corrected_parents_v1.json",
        "corrected_vectors":
            correction / "corrected_embeddings_v1.npz"
    }

    for name, path in assets.items():

        relative = path.relative_to(root).as_posix()

        require(
            path.is_file(),
            f"Missing data asset: {name}"
        )

        require(
            sha256_file(path) == expected_hashes[relative],
            f"Data integrity mismatch: {name}"
        )

    # ---------------------------------------------
    # C. Load the original knowledge store
    # ---------------------------------------------

    corpus = load_jsonl(assets["corpus"])
    parents = load_jsonl(assets["parents"])

    financial_records = load_jsonl(
        assets["financial_records"]
    )

    retrieval_config = load_json(
        assets["retrieval_config"]
    )

    with np.load(
        assets["vectors"],
        allow_pickle=False
    ) as archive:

        vectors = np.array(
            archive["vectors"],
            copy=True,
            order="C"
        )

        vector_ids = archive["chunk_ids"].tolist()

        embedding_model = archive["model"].item()

    target_corpus = dependencies["active_corpus"]
    target_vectors = dependencies["active_vectors"]

    corpus_ids = [
        chunk["chunk_id"]
        for chunk in corpus
    ]

    require(
        len(corpus_ids) == target_corpus["chunk_count"],
        "Unexpected corpus size"
    )

    require(
        len(set(corpus_ids)) == len(corpus_ids),
        "Duplicate corpus identifiers"
    )

    require(
        corpus_ids == vector_ids,
        "Corpus and embedding rows are misaligned"
    )

    require(
        corpus_ids == target_corpus["ordered_chunk_ids"],
        "Corpus order differs from frozen V2"
    )

    require(
        list(vectors.shape) == target_vectors["shape"],
        "Unexpected embedding shape"
    )

    require(
        str(vectors.dtype) == target_vectors["dtype"],
        "Unexpected embedding dtype"
    )

    require(
        embedding_model ==
        retrieval_config["embedding"]["model"],
        "Embedding model mismatch"
    )

    require(
        np.isfinite(vectors).all(),
        "Non-finite embedding values"
    )

    index_by_id = {
        chunk_id: index
        for index, chunk_id in enumerate(corpus_ids)
    }

    # ---------------------------------------------
    # D. Validate and apply correction overlays
    # ---------------------------------------------

    bundle = load_json(assets["correction_bundle"])
    patches = bundle["corrections"]

    trusted_hashes = target_corpus[
        "trusted_chunk_hashes"
    ]

    patch_ids = [
        patch["chunk_id"]
        for patch in patches
    ]

    require(
        len(patch_ids) == len(set(patch_ids)) == 2,
        "Unexpected correction identifiers"
    )

    require(
        set(patch_ids) <= set(index_by_id),
        "Correction references unknown chunks"
    )

    # Identify exactly which base chunks differ from V2.

    base_mismatches = {
        chunk["chunk_id"]
        for chunk in corpus
        if evidence_hash(chunk) !=
        trusted_hashes[chunk["chunk_id"]]
    }

    require(
        base_mismatches == set(patch_ids),
        "Unexpected differences between base and V2 corpus"
    )

    with np.load(
        assets["corrected_vectors"],
        allow_pickle=False
    ) as archive:

        corrected_vectors = archive["vectors"].copy()

        correction_fingerprint = str(
            archive["fingerprint"].item()
        )

    require(
        corrected_vectors.shape ==
        (len(patches), vectors.shape[1]),
        "Corrected embedding shape mismatch"
    )

    require(
        corrected_vectors.dtype == vectors.dtype,
        "Corrected embedding dtype mismatch"
    )

    require(
        np.isfinite(corrected_vectors).all(),
        "Invalid corrected embedding values"
    )

    patch_audit = []

    for patch_index, patch in enumerate(patches):

        chunk_id = patch["chunk_id"]
        position = index_by_id[chunk_id]

        corrected_chunk = patch["corrected_chunk"]

        require(
            corrected_chunk["chunk_id"] == chunk_id,
            "Correction changed chunk identity"
        )

        require(
            evidence_hash(corrected_chunk) ==
            trusted_hashes[chunk_id],
            f"Corrected evidence hash mismatch: {chunk_id}"
        )

        patch_audit.append({
            "chunk_id": chunk_id,
            "metric": patch["metric"],
            "original_hash_matches": (
                evidence_hash(corpus[position]) ==
                patch["original_hash"]
            ),
            "corrected_hash_matches": (
                evidence_hash(corrected_chunk) ==
                patch["corrected_hash"]
            )
        })

        corpus[position] = corrected_chunk

        vectors[position] = corrected_vectors[
            patch_index
        ]

    # ---------------------------------------------
    # E. Apply the corrected parent record
    # ---------------------------------------------

    corrected_parents = load_json(
        assets["corrected_parents"]
    )

    parent_positions = {
        parent["chunk_id"]: index
        for index, parent in enumerate(parents)
    }

    require(
        len(parent_positions) == len(parents),
        "Duplicate parent identifiers"
    )

    require(
        {
            parent["parent_id"]
            for parent in corrected_parents
        } == set(bundle["affected_parent_ids"]),
        "Corrected parent identity mismatch"
    )

    for parent in corrected_parents:

        parent_id = parent["chunk_id"]

        require(
            parent_id in parent_positions,
            f"Unknown corrected parent: {parent_id}"
        )

        parents[parent_positions[parent_id]] = parent

    # ---------------------------------------------
    # F. Verify reconstructed V2 data
    # ---------------------------------------------

    reconstructed_hashes = {
        chunk["chunk_id"]: evidence_hash(chunk)
        for chunk in corpus
    }

    require(
        reconstructed_hashes == trusted_hashes,
        "Reconstructed corpus differs from frozen V2"
    )

    reconstructed_vector_hash = vector_hash(vectors)

    require(
        reconstructed_vector_hash ==
        target_vectors["sha256"],
        "Reconstructed embeddings differ from frozen V2. "
        f"Actual SHA256: {reconstructed_vector_hash}"
    )

    # Restore the V2 financial registry's tuple keys.
    # Keep persisted record values unchanged for now.

    financial_registry = {
        tuple(entry["lookup_key"]): entry["record"]
        for entry in registry_snapshot["records"]
    }

    require(
        len(financial_registry) ==
        len(registry_snapshot["records"]) ==
        len(financial_records) == 16,
        "Financial registry size or uniqueness mismatch"
    )

    require(
        len(parents) ==
        retrieval_config["knowledge_store"]["parent_records"],
        "Parent record count mismatch"
    )

    # Prevent accidental in-place embedding modifications.

    vectors.setflags(write=False)

    diagnostics = {
        "verified_assets": len(assets),
        "corpus_count": len(corpus),
        "parent_count": len(parents),
        "financial_record_count": len(financial_records),
        "financial_registry_count": len(financial_registry),
        "corrected_chunks": len(patches),
        "corrected_parents": len(corrected_parents),
        "patch_audit": patch_audit,
        "embedding_model": embedding_model,
        "embedding_shape": list(vectors.shape),
        "embedding_dtype": str(vectors.dtype),
        "embedding_sha256": reconstructed_vector_hash,
        "correction_cache_fingerprint":
            correction_fingerprint,
        "embedding_read_only": not vectors.flags.writeable,
        "company_distribution": dict(Counter(
            chunk["metadata"]["company"]
            for chunk in corpus
        )),
        "corpus_integrity": True,
        "embedding_integrity": True,
        "api_calls": 0
    }

    return FrozenKnowledgeBase(
        corpus=corpus,
        vectors=vectors,
        parents=parents,
        financial_records=financial_records,
        financial_registry=financial_registry,
        retrieval_config=retrieval_config,
        index_by_id=index_by_id,
        trusted_chunk_hashes=trusted_hashes,
        diagnostics=diagnostics
    )
