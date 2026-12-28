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
