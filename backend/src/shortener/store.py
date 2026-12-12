"""SQLite persistence for the URL shortener.

Each operation opens its own short-lived connection and closes it again, so
concurrent writers never hold a lock between statements; a busy timeout
makes them wait for the lock instead of failing immediately. All statements
are parameterized, the ``code`` primary key uses SQLite's default BINARY
collation (codes are case-sensitive), and a redirect hit is counted and the
original URL retrieved in a single ``UPDATE ... RETURNING`` statement.

Every SQLite failure is reported as :class:`StorageError` with a static,
input-free message; the underlying error is logged (never returned) so
callers can answer 503 without leaking storage internals.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TypeVar

logger = logging.getLogger(__name__)

# Seconds to wait for a competing writer before giving up.
_BUSY_TIMEOUT_SECONDS = 5.0

# The ``code`` column keeps SQLite's default BINARY collation, which makes
# the primary key case-sensitive.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS urls (
    code TEXT NOT NULL PRIMARY KEY,
    url TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0
)
"""

# A colliding insert changes no rows; that is the collision signal.
_INSERT_SQL = (
    "INSERT INTO urls (code, url, count) VALUES (?, ?, 0) ON CONFLICT(code) DO NOTHING"
)

# Atomic increment and original-URL retrieval in one statement.
_RECORD_REDIRECT_SQL = (
    "UPDATE urls SET count = count + 1 WHERE code = ? RETURNING count, url"
)

_SELECT_COUNT_SQL = "SELECT count FROM urls WHERE code = ?"

T = TypeVar("T")


class StorageError(Exception):
    """A SQLite operation failed; the message is static and input-free."""


class UrlStore:
    """Persistent URL/code mapping and usage counts."""

    def __init__(self, database_path: Path) -> None:
        self._database_path = database_path

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        # isolation_level=None turns off implicit transactions: every
        # statement commits on its own, which is atomic enough for the
        # single-statement operations this store runs.
        connection = sqlite3.connect(
            self._database_path,
            timeout=_BUSY_TIMEOUT_SECONDS,
            isolation_level=None,
        )
        try:
            yield connection
        finally:
            connection.close()

    def _run(self, operation: str, work: Callable[[sqlite3.Connection], T]) -> T:
        try:
            with self._connection() as connection:
                return work(connection)
        except sqlite3.Error as exc:
            # The sqlite message never contains bound parameters (no URLs),
            # but keep it out of any response anyway.
            logger.error("sqlite %s failed: %s: %s", operation, type(exc).__name__, exc)
            raise StorageError(f"database {operation} failed") from None

    def initialize(self) -> None:
        """Create the schema if it does not exist yet."""
        self._run("initialize", lambda connection: connection.execute(_SCHEMA))

    def insert_code(self, code: str, url: str) -> bool:
        """Insert ``code``/``url``; return ``False`` if ``code`` exists."""

        def work(connection: sqlite3.Connection) -> bool:
            cursor = connection.execute(_INSERT_SQL, (code, url))
            return cursor.rowcount > 0

        return self._run("insert", work)

    def record_redirect(self, code: str) -> tuple[int, str] | None:
        """Count one hit on ``code`` and return ``(count, url)``.

        Returns ``None`` for an unknown code. The increment and the URL
        retrieval happen in one statement, so they cannot disagree.
        """

        def work(connection: sqlite3.Connection) -> tuple[int, str] | None:
            row = connection.execute(_RECORD_REDIRECT_SQL, (code,)).fetchone()
            if row is None:
                return None
            return int(row[0]), str(row[1])

        return self._run("redirect count", work)

    def get_count(self, code: str) -> int | None:
        """Return the usage count for ``code`` without incrementing it.

        Returns ``None`` for an unknown code.
        """

        def work(connection: sqlite3.Connection) -> int | None:
            row = connection.execute(_SELECT_COUNT_SQL, (code,)).fetchone()
            if row is None:
                return None
            return int(row[0])

        return self._run("stats read", work)
