"""Persistent, version-aware individual embedding cache."""

from contextlib import contextmanager
from pathlib import Path

import hashlib
import json
import sqlite3
import numpy as np


CACHE_SCHEMA_VERSION = 1

CACHE_APPLICATION_ID = 0x45424331


class EmbeddingCacheError(ValueError):
    pass


def sha256(data):

    return hashlib.sha256(data).hexdigest()


def canonical_json(value):

    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False
    )


class EmbeddingCache:

    def __init__(
        self,
        database_path,
        *,
        namespace,
        provider,
        model,
        dimensions,
        input_version,
        model_epoch
    ):

        configuration = {
            "namespace": namespace,
            "provider": provider,
            "model": model,
            "dimensions": dimensions,
            "input_version": input_version,
            "model_epoch": model_epoch,
            "normalization": "l2",
            "dtype": "float32_le",
            "cache_schema_version": CACHE_SCHEMA_VERSION
        }

        for field in [
            "namespace",
            "provider",
            "model",
            "input_version",
            "model_epoch"
        ]:

            value = configuration[field]

            if (
                not isinstance(value, str)
                or not value.strip()
            ):

                raise EmbeddingCacheError(
                    f"Invalid configuration: {field}"
                )

        if type(dimensions) is not int or dimensions <= 0:

            raise EmbeddingCacheError(
                "Invalid embedding dimensions"
            )

        self.path = Path(database_path)
        self._configuration = configuration

        with self._connection() as conn:

            conn.execute("BEGIN IMMEDIATE")

            application_id = conn.execute(
                "PRAGMA application_id"
            ).fetchone()[0]

            version = conn.execute(
                "PRAGMA user_version"
            ).fetchone()[0]

            tables = conn.execute("""
                SELECT name
                FROM sqlite_master
                WHERE type = 'table'
                AND name NOT LIKE 'sqlite_%'
            """).fetchall()

            if application_id == 0 and version == 0:

                if tables:

                    raise EmbeddingCacheError(
                        "Unexpected existing database tables"
                    )

                conn.execute("""
                    CREATE TABLE embeddings (
                        cache_key TEXT PRIMARY KEY,
                        descriptor_json TEXT NOT NULL,
                        vector_blob BLOB NOT NULL,
                        vector_sha256 TEXT NOT NULL
                    )
                """)

                conn.execute(
                    f"PRAGMA application_id = "
                    f"{CACHE_APPLICATION_ID}"
                )

                conn.execute(
                    f"PRAGMA user_version = "
                    f"{CACHE_SCHEMA_VERSION}"
                )

            elif (
                application_id != CACHE_APPLICATION_ID
                or version != CACHE_SCHEMA_VERSION
            ):

                raise EmbeddingCacheError(
                    "Incompatible cache database"
                )

            elif set(tables) != {("embeddings",)}:

                raise EmbeddingCacheError(
                    "Invalid cache database schema"
                )


    @contextmanager
    def _connection(self):

        conn = sqlite3.connect(
            self.path,
            timeout=10
        )

        try:

            with conn:
                yield conn

        finally:

            conn.close()


    def configuration(self):

        return dict(self._configuration)


    def descriptor(self, text):

        if not isinstance(text, str) or not text.strip():

            raise EmbeddingCacheError(
                "Embedding input must be non-empty text"
            )

        # Do not strip, lowercase or otherwise normalize
        # the input before fingerprinting it.
        # The exact model input determines cache identity.

        return {
            **self._configuration,

            "input_sha256": sha256(
                text.encode("utf-8")
            )
        }


    def key(self, text):

        return sha256(
            canonical_json(
                self.descriptor(text)
            ).encode("utf-8")
        )


    def _validate_vector(self, vector):

        vector = np.asarray(vector)

        expected_shape = (
            self._configuration["dimensions"],
        )

        if vector.shape != expected_shape:

            raise EmbeddingCacheError(
                "Incorrect embedding dimensions"
            )

        if vector.dtype.kind != "f" or vector.dtype.itemsize != 4:

            raise EmbeddingCacheError(
                "Expected float32 embedding"
            )

        if not np.isfinite(vector).all():

            raise EmbeddingCacheError(
                "Non-finite embedding values"
            )

        norm = np.linalg.norm(
            vector.astype(np.float64)
        )

        if not np.isclose(
            norm,
            1.0,
            atol=1e-5,
            rtol=0
        ):

            raise EmbeddingCacheError(
                "Expected unit-normalized embedding"
            )

        # Canonical binary representation.
        return np.ascontiguousarray(
            vector,
            dtype="<f4"
        )


    def _decode(self, row, expected_descriptor):

        descriptor_json, blob, stored_hash = row

        if descriptor_json != expected_descriptor:

            raise EmbeddingCacheError(
                "Cache descriptor mismatch"
            )

        if sha256(blob) != stored_hash:

            raise EmbeddingCacheError(
                "Cached vector checksum mismatch"
            )

        expected_bytes = (
            self._configuration["dimensions"] * 4
        )

        if len(blob) != expected_bytes:

            raise EmbeddingCacheError(
                "Invalid cached vector length"
            )

        vector = np.frombuffer(
            blob,
            dtype="<f4"
        ).copy()

        return self._validate_vector(vector)


    def get(self, text):

        key = self.key(text)

        descriptor = canonical_json(
            self.descriptor(text)
        )

        with self._connection() as conn:

            row = conn.execute(
                """
                SELECT descriptor_json,
                       vector_blob,
                       vector_sha256
                FROM embeddings
                WHERE cache_key = ?
                """,
                (key,)
            ).fetchone()

        if row is None:

            return None

        return self._decode(row, descriptor)


    def put(self, text, vector):

        vector = self._validate_vector(vector)

        key = self.key(text)

        descriptor = canonical_json(
            self.descriptor(text)
        )

        blob = vector.tobytes()

        vector_hash = sha256(blob)

        with self._connection() as conn:

            conn.execute("BEGIN IMMEDIATE")

            existing = conn.execute(
                """
                SELECT descriptor_json,
                       vector_blob,
                       vector_sha256
                FROM embeddings
                WHERE cache_key = ?
                """,
                (key,)
            ).fetchone()

            if existing is not None:

                previous = self._decode(
                    existing,
                    descriptor
                )

                if previous.tobytes() != blob:

                    # Never silently overwrite an existing
                    # computation with a different vector.

                    raise EmbeddingCacheError(
                        "Conflicting vector for cache identity"
                    )

                return False

            conn.execute(
                """
                INSERT INTO embeddings
                VALUES (?, ?, ?, ?)
                """,
                (
                    key,
                    descriptor,
                    sqlite3.Binary(blob),
                    vector_hash
                )
            )

        return True


    def count(self):

        with self._connection() as conn:

            return conn.execute(
                "SELECT COUNT(*) FROM embeddings"
            ).fetchone()[0]
