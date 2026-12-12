"""Persistent SQLite storage for short links.

Every operation opens its own short-lived connection with a small busy
timeout, commits on success, and rolls back and closes on any error. All
statements are parameterised. Code collisions are handled with
``ON CONFLICT(code) DO NOTHING`` so an existing link is never overwritten;
generation is retried a bounded number of times before giving up.
"""

from __future__ import annotations

import contextlib
import secrets
import sqlite3
import string
from collections.abc import Iterator
from pathlib import Path

__all__ = ["CodesExhausted", "LinkStore", "StorageError", "generate_code"]

_BUSY_TIMEOUT_SECONDS = 5.0
_CODE_LENGTH = 8
_CODE_ALPHABET = string.ascii_letters + string.digits
_MAX_INSERT_ATTEMPTS = 10
_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS links (
    code TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0
)
"""
_INSERT_SQL = "INSERT INTO links (code, url, count) VALUES (?, ?, 0) ON CONFLICT(code) DO NOTHING"
_REDIRECT_SQL = "UPDATE links SET count = count + 1 WHERE code = ? RETURNING url"
_STATS_SQL = "SELECT count FROM links WHERE code = ?"


class StorageError(Exception):
    """Raised when the database cannot serve an operation.

    Messages carry storage context only, never link destinations.
    """


class CodesExhausted(StorageError):
    """Raised when no unused short code could be generated."""


def generate_code() -> str:
    """Return a cryptographically random 8-character code."""
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LENGTH))


class LinkStore:
    """SQLite-backed store of short codes and their destinations."""

    def __init__(self, database_path: Path) -> None:
        self._database_path = database_path

    def initialize(self) -> None:
        """Create the parent directory and schema if they do not exist."""
        try:
            self._database_path.parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as connection:
                connection.execute(_CREATE_TABLE_SQL)
        except (OSError, sqlite3.Error) as exc:
            raise StorageError(f"failed to initialise link storage: {exc}") from exc

    def create(self, url: str) -> str:
        """Store ``url`` under a fresh code and return that code."""
        for _ in range(_MAX_INSERT_ATTEMPTS):
            code = generate_code()
            try:
                with self._connect() as connection:
                    cursor = connection.execute(_INSERT_SQL, (code, url))
            except sqlite3.Error as exc:
                raise StorageError(f"failed to store link: {exc}") from exc
            if cursor.rowcount == 1:
                return code
        raise CodesExhausted("no unused short code could be generated")

    def redirect(self, code: str) -> str | None:
        """Atomically count a hit on ``code`` and return its destination."""
        try:
            with self._connect() as connection:
                cursor = connection.execute(_REDIRECT_SQL, (code,))
                row = cursor.fetchone()
        except sqlite3.Error as exc:
            raise StorageError(f"failed to resolve link: {exc}") from exc
        return None if row is None else str(row[0])

    def stats(self, code: str) -> int | None:
        """Return the hit count for ``code`` without incrementing it."""
        try:
            with self._connect() as connection:
                cursor = connection.execute(_STATS_SQL, (code,))
                row = cursor.fetchone()
        except sqlite3.Error as exc:
            raise StorageError(f"failed to read usage count: {exc}") from exc
        return None if row is None else int(row[0])

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self._database_path, timeout=_BUSY_TIMEOUT_SECONDS)
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()
