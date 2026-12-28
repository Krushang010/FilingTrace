"""Persistent, unverified document staging using SQLite."""

from contextlib import contextmanager
from pathlib import Path

import json
import sqlite3

from app.ingestion.registry import RegisteredDocument
from app.ingestion.pipeline import IngestionPipeline


SCHEMA_VERSION = 1


class StagingIntegrityError(ValueError):
    pass


def canonical_json(value):

    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False
    )


class StagingStore:

    def __init__(self, database_path):

        self.path = Path(database_path)

        self._pipeline = IngestionPipeline()

        with self._connection() as conn:

            version = conn.execute(
                "PRAGMA user_version"
            ).fetchone()[0]

            if version not in {0, SCHEMA_VERSION}:

                raise StagingIntegrityError(
                    "Unsupported database schema version"
                )

            conn.executescript("""
                BEGIN IMMEDIATE;

                CREATE TABLE IF NOT EXISTS documents (
                    document_id TEXT PRIMARY KEY,
                    source_sha256 TEXT NOT NULL UNIQUE,
                    metadata_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS staged_packages (
                    package_sha256 TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL,
                    package_json TEXT NOT NULL,

                    status TEXT NOT NULL
                        CHECK(status = 'staged_unverified'),

                    FOREIGN KEY(document_id)
                        REFERENCES documents(document_id)
                );

                PRAGMA user_version = 1;

                COMMIT;
            """)


    @contextmanager
    def _connection(self):

        conn = sqlite3.connect(
            self.path,
            timeout=10
        )

        try:

            conn.execute("PRAGMA foreign_keys = ON")

            with conn:
                yield conn

        finally:

            conn.close()


    def _validate(self, package):

        if (
            package.get("status") != "staged_unverified"
            or package.get("activation_ready") is not False
            or package.get("source_fidelity_verified") is not False
        ):

            raise StagingIntegrityError(
                "Only unverified staging packages are permitted"
            )

        document = RegisteredDocument(
            **package["document"]
        )

        self._pipeline.validate_package(
            document,
            package
        )

        return document


    def stage(self, package):

        document = self._validate(package)

        document_json = canonical_json(
            document.to_dict()
        )

        package_json = canonical_json(package)

        package_hash = package["package_sha256"]

        with self._connection() as conn:

            conn.execute("BEGIN IMMEDIATE")

            existing = conn.execute(
                """
                SELECT metadata_json
                FROM documents
                WHERE document_id = ?
                """,
                (document.document_id,)
            ).fetchone()

            if existing is None:

                conn.execute(
                    """
                    INSERT INTO documents
                    VALUES (?, ?, ?)
                    """,
                    (
                        document.document_id,
                        document.source_sha256,
                        document_json
                    )
                )

            elif existing[0] != document_json:

                raise StagingIntegrityError(
                    "Conflicting registered document metadata"
                )

            existing_package = conn.execute(
                """
                SELECT package_json
                FROM staged_packages
                WHERE package_sha256 = ?
                """,
                (package_hash,)
            ).fetchone()

            if existing_package is not None:

                if existing_package[0] != package_json:

                    raise StagingIntegrityError(
                        "Conflicting package identity"
                    )

                return False

            conn.execute(
                """
                INSERT INTO staged_packages
                VALUES (?, ?, ?, ?)
                """,
                (
                    package_hash,
                    document.document_id,
                    package_json,
                    "staged_unverified"
                )
            )

        return True


    def get(self, package_hash):

        with self._connection() as conn:

            row = conn.execute(
                """
                SELECT p.package_json,
                       d.metadata_json

                FROM staged_packages p

                JOIN documents d
                  ON p.document_id = d.document_id

                WHERE p.package_sha256 = ?
                """,
                (package_hash,)
            ).fetchone()

        if row is None:
            raise KeyError(package_hash)

        package = json.loads(row[0])

        if package["package_sha256"] != package_hash:

            raise StagingIntegrityError(
                "Stored package identity mismatch"
            )

        if canonical_json(package["document"]) != row[1]:

            raise StagingIntegrityError(
                "Stored document metadata mismatch"
            )

        self._validate(package)

        return package


    def counts(self):

        with self._connection() as conn:

            return {
                "documents": conn.execute(
                    "SELECT COUNT(*) FROM documents"
                ).fetchone()[0],

                "packages": conn.execute(
                    "SELECT COUNT(*) FROM staged_packages"
                ).fetchone()[0]
            }
