
"""Persistent local research threads."""

import json
import re
import sqlite3

from pathlib import Path
from time import time
from secrets import token_urlsafe
from contextlib import contextmanager


class RevisionConflict(RuntimeError):
    pass


class ResearchStore:

    def __init__(self, path):

        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

        with self.connect() as db:

            db.execute("PRAGMA journal_mode=WAL")

            db.executescript("""
                CREATE TABLE IF NOT EXISTS chats (
                    chat_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    context_json TEXT NOT NULL DEFAULT '{}',
                    documents_json TEXT NOT NULL DEFAULT '[]',
                    request_count INTEGER NOT NULL DEFAULT 0,
                    revision INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS turns (
                    turn_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id TEXT NOT NULL,
                    question TEXT NOT NULL,
                    response_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    FOREIGN KEY(chat_id)
                        REFERENCES chats(chat_id)
                        ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_turns_chat
                    ON turns(chat_id, turn_id);
            """)

    @contextmanager
    def connect(self):

        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")

        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def encode(value):

        return json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False
        )

    def create(self, title="New research", chat_id=None):

        chat_id = token_urlsafe(32) if chat_id is None else chat_id

        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", chat_id):
            raise ValueError("Invalid research thread identity")

        now = time()

        with self.connect() as db:

            db.execute(
                """
                INSERT INTO chats (
                    chat_id, title, created_at, updated_at
                ) VALUES (?, ?, ?, ?)
                """,
                (chat_id, title, now, now)
            )

        return chat_id

    def list_chats(self):

        with self.connect() as db:

            return [
                dict(row) for row in db.execute(
                    """
                    SELECT chat_id, title, updated_at, revision
                    FROM chats
                    ORDER BY updated_at DESC
                    """
                )
            ]

    def load(self, chat_id):

        with self.connect() as db:

            db.execute("BEGIN")

            row = db.execute(
                "SELECT * FROM chats WHERE chat_id = ?",
                (chat_id,)
            ).fetchone()

            if row is None:
                raise KeyError("Research thread unavailable")

            result = dict(row)

            result["context"] = json.loads(
                result.pop("context_json")
            )

            result["documents"] = json.loads(
                result.pop("documents_json")
            )

            result["history"] = [
                (turn["question"], json.loads(turn["response_json"]))
                for turn in db.execute(
                    """
                    SELECT question, response_json
                    FROM turns WHERE chat_id = ?
                    ORDER BY turn_id
                    """,
                    (chat_id,)
                )
            ]

            return result

    def checkpoint(
        self,
        chat_id,
        *,
        revision,
        title,
        context,
        documents,
        request_count,
        turn=None
    ):

        if type(revision) is not int or revision < 0:
            raise ValueError("Invalid revision")

        if type(request_count) is not int or request_count < 0:
            raise ValueError("Invalid request count")

        if not isinstance(context, dict):
            raise ValueError("Invalid research context")

        if not isinstance(documents, list) or not all(
            isinstance(doc, dict) for doc in documents
        ):
            raise ValueError("Invalid document references")

        if turn is not None:
            question, response = turn

            if not isinstance(question, str) or not question.strip():
                raise ValueError("Invalid question")

            if not isinstance(response, dict):
                raise ValueError("Invalid response")

        with self.connect() as db:

            updated = db.execute(
                """
                UPDATE chats
                SET title = ?,
                    context_json = ?,
                    documents_json = ?,
                    request_count = ?,
                    revision = revision + 1,
                    updated_at = ?
                WHERE chat_id = ?
                  AND revision = ?
                  AND request_count <= ?
                """,
                (
                    title,
                    self.encode(context),
                    self.encode(documents),
                    request_count,
                    time(),
                    chat_id,
                    revision,
                    request_count
                )
            )

            if updated.rowcount != 1:
                raise RevisionConflict(
                    "Missing thread, stale revision or request-count regression"
                )

            if turn is not None:

                db.execute(
                    """
                    INSERT INTO turns (
                        chat_id, question, response_json, created_at
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        chat_id,
                        question,
                        self.encode(response),
                        time()
                    )
                )

        return revision + 1
