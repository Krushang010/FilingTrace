"""Persistent, document-scoped Qdrant vector storage.

Document authorization remains the responsibility of the backend.
"""

from pathlib import Path
from hashlib import sha256
from uuid import uuid5, NAMESPACE_URL

import json
import re
import numpy as np

from qdrant_client import QdrantClient, models
from app.backend import session_directory


class SessionVectorError(ValueError):
    pass


def digest(value):

    encoded = json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False
    ).encode("utf-8")

    return sha256(encoded).hexdigest()


class SessionVectorStore:

    COLLECTION = "v1"

    def __init__(
        self,
        root,
        session_id,
        package_sha256,
        configuration
    ):

        if not isinstance(session_id, str) or not session_id.strip():
            raise SessionVectorError("Invalid session identity")

        if not re.fullmatch(r"[0-9a-f]{64}", package_sha256):
            raise SessionVectorError("Invalid document identity")

        required = {
            "namespace",
            "provider",
            "model",
            "dimensions",
            "input_version",
            "model_epoch",
            "normalization"
        }

        if not required.issubset(configuration):
            raise SessionVectorError("Incomplete embedding configuration")

        self.dimensions = configuration["dimensions"]

        if (
            type(self.dimensions) is not int
            or self.dimensions <= 0
            or configuration["normalization"] != "l2"
        ):
            raise SessionVectorError("Invalid embedding configuration")

        self.package = package_sha256
        self.configuration_hash = digest(configuration)

        index_key = digest([
            package_sha256,
            self.configuration_hash
        ])

        self.path = (
            session_directory(root, session_id)
            / "qv2"
            / index_key[:32]
        )

        # Account for Qdrant's nested SQLite journal file.
        database_path = (
            self.path.resolve()
            / "collection"
            / self.COLLECTION
            / "storage.sqlite-journal"
        )

        if len(str(database_path)) > 240:
            raise SessionVectorError(
                "Vector storage path exceeds safe path budget"
            )

        self.path.mkdir(parents=True, exist_ok=True)

        # Retain the complete identity despite the shorter path.
        identity_path = self.path / "identity.json"

        identity = {
            "package_sha256": self.package,
            "configuration_hash": self.configuration_hash,
            "index_key": index_key
        }

        try:

            with identity_path.open(
                "x",
                encoding="utf-8"
            ) as file:

                json.dump(
                    identity,
                    file,
                    sort_keys=True
                )

        except FileExistsError:
            pass

        try:

            recorded = json.loads(
                identity_path.read_text(encoding="utf-8")
            )

        except (OSError, ValueError) as exc:

            raise SessionVectorError(
                "Unreadable vector storage identity"
            ) from exc

        if recorded != identity:
            raise SessionVectorError(
                "Vector storage identity mismatch"
            )

        self.client = QdrantClient(path=str(self.path))

        try:

            if not self.client.collection_exists(self.COLLECTION):

                created = self.client.create_collection(
                    collection_name=self.COLLECTION,
                    vectors_config=models.VectorParams(
                        size=self.dimensions,
                        distance=models.Distance.DOT
                    )
                )

                if not created:
                    raise SessionVectorError(
                        "Collection creation failed"
                    )

            config = self.client.get_collection(
                self.COLLECTION
            ).config.params.vectors

            if (
                config.size != self.dimensions
                or config.distance != models.Distance.DOT
            ):
                raise SessionVectorError(
                    "Incompatible persistent index"
                )

        except BaseException:
            self.close()
            raise

    def close(self):

        if self.client is not None:
            self.client.close()
            self.client = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _require_open(self):

        if self.client is None:
            raise SessionVectorError("Vector store closed")

    def _vector(self, value):

        vector = np.asarray(value, dtype=np.float32)

        if (
            vector.shape != (self.dimensions,)
            or not np.isfinite(vector).all()
            or not np.isclose(
                np.linalg.norm(vector),
                1.0,
                atol=1e-5,
                rtol=0
            )
        ):
            raise SessionVectorError(
                "Invalid normalized embedding"
            )

        return vector

    def _describe(self, chunks):

        output = {}

        for chunk in chunks:

            chunk_id = chunk["chunk_id"]
            text = chunk["text"]

            if (
                not isinstance(chunk_id, str)
                or not chunk_id.strip()
                or not isinstance(text, str)
                or not text.strip()
            ):
                raise SessionVectorError("Invalid evidence chunk")

            point_id = str(uuid5(
                NAMESPACE_URL,
                digest([
                    self.package,
                    self.configuration_hash,
                    chunk_id
                ])
            ))

            if point_id in output:
                raise SessionVectorError("Duplicate chunk identity")

            payload = {
                "package_sha256": self.package,
                "configuration_hash": self.configuration_hash,
                "chunk_id": chunk_id,
                "text_sha256": sha256(
                    text.encode("utf-8")
                ).hexdigest()
            }

            output[point_id] = (payload, text)

        return output

    def _existing(self, descriptions):

        existing = {}

        ids = list(descriptions)

        for offset in range(0, len(ids), 64):

            records = self.client.retrieve(
                collection_name=self.COLLECTION,
                ids=ids[offset:offset + 64],
                with_payload=True,
                with_vectors=False
            )

            for record in records:

                point_id = str(record.id)

                if (
                    point_id not in descriptions
                    or record.payload != descriptions[point_id][0]
                    or point_id in existing
                ):
                    raise SessionVectorError(
                        "Stored evidence identity mismatch"
                    )

                existing[point_id] = record

        return existing

    def ensure(self, chunks, embed):

        """Index only missing evidence chunks."""

        self._require_open()

        descriptions = self._describe(chunks)
        existing = self._existing(descriptions)

        missing = [
            point_id
            for point_id in descriptions
            if point_id not in existing
        ]

        for offset in range(0, len(missing), 64):

            batch = missing[offset:offset + 64]

            texts = [
                descriptions[point_id][1]
                for point_id in batch
            ]

            vectors = np.asarray(
                embed(texts),
                dtype=np.float32
            )

            if vectors.shape != (
                len(batch),
                self.dimensions
            ):
                raise SessionVectorError(
                    "Embedding response shape mismatch"
                )

            points = [
                models.PointStruct(
                    id=point_id,
                    vector=self._vector(vector).tolist(),
                    payload=descriptions[point_id][0]
                )
                for point_id, vector in zip(batch, vectors)
            ]

            self.client.upsert(
                collection_name=self.COLLECTION,
                points=points,
                wait=True
            )

        if len(self._existing(descriptions)) != len(descriptions):
            raise SessionVectorError(
                "Incomplete vector persistence"
            )

        return {
            "requested": len(descriptions),
            "reused": len(existing),
            "indexed": len(missing)
        }

    def rank(self, chunks, query, *, k=10):

        """Search only the provided, authorized evidence chunks."""

        self._require_open()

        if type(k) is not int or k <= 0:
            raise SessionVectorError("Invalid retrieval limit")

        descriptions = self._describe(chunks)
        query = self._vector(query)

        if not descriptions:
            return []

        if len(self._existing(descriptions)) != len(descriptions):
            raise SessionVectorError(
                "Requested evidence has not been indexed"
            )

        positions = {
            point_id: i
            for i, point_id in enumerate(descriptions)
        }

        hits = self.client.query_points(
            collection_name=self.COLLECTION,
            query=query.tolist(),
            query_filter=models.Filter(
                must=[
                    models.HasIdCondition(
                        has_id=list(descriptions)
                    )
                ]
            ),
            search_params=models.SearchParams(
                exact=True
            ),
            limit=len(descriptions),
            with_payload=True,
            with_vectors=False
        ).points

        if len(hits) != len(descriptions):
            raise SessionVectorError(
                "Incomplete retrieval results"
            )

        results = []
        seen = set()

        for hit in hits:

            point_id = str(hit.id)

            if (
                point_id not in descriptions
                or point_id in seen
                or hit.payload != descriptions[point_id][0]
                or not np.isfinite(hit.score)
            ):
                raise SessionVectorError(
                    "Retrieval integrity violation"
                )

            seen.add(point_id)

            results.append({
                "chunk_id": hit.payload["chunk_id"],
                "score": float(hit.score),
                "position": positions[point_id]
            })

        # Preserve deterministic ordering when scores tie.
        results.sort(
            key=lambda item: (
                -item["score"],
                item["position"]
            )
        )

        return results[:k]

    def count(self):

        self._require_open()

        return self.client.count(
            collection_name=self.COLLECTION,
            exact=True
        ).count

