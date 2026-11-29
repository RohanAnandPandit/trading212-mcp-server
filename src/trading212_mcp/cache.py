"""Credential-free Hishel storage with serialized cross-process invalidation.

The network sender is the only component that knows credentials. Cache requests
contain an allowlist of headers; private namespaces never rely on upstream Vary.
A file lock covers request, body consumption, and invalidation across processes.

Caching is TTL-based and ignores HTTP caching headers, so this module uses
Hishel's storage interface (``get_entries`` and ``create_entry``) directly
rather than its RFC 9111 state machine.
"""

import hashlib
import json
import os
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from contextvars import ContextVar
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from filelock import FileLock, Timeout
from hishel import Headers, Request, Response, SqliteStorage

from .errors import RequestError
from .settings import Settings

observations: ContextVar[list[dict[str, object]] | None] = ContextVar(
    "cache_observations", default=None
)
META_KEY = "io.github.RohanAnandPandit.trading212/cache"
RETRIEVED_AT = "x-trading212-retrieved-at"
# Hishel 2 refuses to open a 1.x database, so 2.x entries live in a new file.
# A leftover ``responses.sqlite`` from Hishel 1.x is never read.
RESPONSES_DB = "responses-v2.sqlite"


def private_file(path: Path) -> None:
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    if os.name == "posix":
        path.chmod(0o600)


def read_body(response: Response) -> bytes:
    """Consume a synchronous response stream; Hishel stores bodies as they are read."""
    stream = response.stream
    if stream is None:
        return b""
    if not isinstance(stream, Iterator):
        raise TypeError("Expected a synchronous response stream.")
    return b"".join(stream)


def cache_key(generation: str, method: str, url: str) -> str:
    """Generation keys make pre-mutation private entries unreachable."""
    digest = hashlib.sha256(f"{method} {url}".encode()).hexdigest()
    return f"{generation}:{digest}"


class ResponseCache:
    def __init__(self, settings: Settings, base_url: str, authorization: str) -> None:
        digest = hashlib.sha256(
            json.dumps([base_url, authorization], separators=(",", ":")).encode()
        ).hexdigest()
        self.path = (settings.cache_dir / digest).resolve()
        self.path.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name == "posix":
            self.path.chmod(0o700)
        for name in (RESPONSES_DB, "state.sqlite", "requests.lock"):
            private_file(self.path / name)
        self.lock = FileLock(self.path / "requests.lock", timeout=30)
        self.storage = SqliteStorage(database_path=self.path / RESPONSES_DB)
        self.account_ttl = settings.account_ttl
        self.history_ttl = settings.history_ttl
        self.metadata_ttl = settings.metadata_ttl
        self.closed = False
        with (
            self.lock,
            closing(sqlite3.connect(self.path / "state.sqlite")) as state,
            state,
        ):
            state.execute(
                "CREATE TABLE IF NOT EXISTS generation (id INTEGER PRIMARY KEY CHECK (id=1), value INTEGER NOT NULL)"
            )
            state.execute("INSERT OR IGNORE INTO generation VALUES (1, 0)")

    def request(
        self,
        method: str,
        url: str,
        sender: Callable[[Request], Response],
        validate: Callable[[bytes], object] | None = None,
    ) -> bytes:
        if self.closed:
            raise RequestError("The API client is closed.")
        path = url.split("?", 1)[0]
        metadata = "/equity/metadata/" in path
        ttl = (
            self.metadata_ttl
            if metadata
            else (
                self.history_ttl
                if "/equity/history/" in path and not path.endswith("/exports")
                else self.account_ttl
            )
        )
        request = Request(method=method, url=url, headers=Headers({}))

        def validated_sender(request: Request) -> Response:
            response = sender(request)
            body = read_body(response)
            if validate is not None:
                # Validate before the response can reach Hishel's storage.
                validate(body)
            return replace(response, stream=iter([body]))

        try:
            with self.lock:
                if self.closed:
                    raise RequestError("The API client is closed.")
                with (
                    closing(sqlite3.connect(self.path / "state.sqlite")) as state,
                    state,
                ):
                    row = state.execute(
                        "SELECT value FROM generation WHERE id=1"
                    ).fetchone()
                    generation = "metadata" if metadata else str(row[0])
                try:
                    cache_hit = False
                    if method == "GET" and ttl > 0:
                        key = cache_key(generation, method, url)
                        cached = self._lookup(key, ttl)
                        if cached is not None:
                            response, cache_hit = cached, True
                        else:
                            response = validated_sender(request)
                            if response.status_code == 200:
                                # Hishel stores the body as the returned stream is read.
                                response = self.storage.create_entry(
                                    request, response, key, ttl=ttl
                                ).response
                    else:
                        response = validated_sender(request)
                    # Hishel writes streaming bodies lazily: consume while holding the lock.
                    body = read_body(response)
                    recorded = observations.get()
                    if recorded is not None:
                        fetched = response.headers.get(RETRIEVED_AT)
                        recorded.append(
                            {
                                "cacheHit": cache_hit,
                                "retrievedAt": datetime.fromtimestamp(
                                    float(fetched), UTC
                                ).isoformat()
                                if fetched is not None
                                else datetime.now(UTC).isoformat(),
                                "ttlSeconds": ttl if method == "GET" else 0,
                            }
                        )
                    return body
                finally:
                    if method != "GET":
                        # Conservative even on errors: the server may have applied a mutation.
                        with (
                            closing(
                                sqlite3.connect(self.path / "state.sqlite")
                            ) as state,
                            state,
                        ):
                            state.execute(
                                "UPDATE generation SET value=value+1 WHERE id=1"
                            )
        except Timeout:
            raise RequestError(
                "Another account request is still running; try again."
            ) from None

    def _lookup(self, key: str, ttl: float) -> Response | None:
        # Hishel enforces the TTL each entry was stored with. Also enforce the
        # current policy when a restart or another client lowers the allowed age
        # of persisted entries.
        now = time.time()
        for entry in self.storage.get_entries(key):
            response = entry.response
            try:
                age = now - float(response.headers.get(RETRIEVED_AT, ""))
            except ValueError:
                continue
            if response.status_code == 200 and age < ttl:
                return response
        return None

    def close(self) -> None:
        with self.lock:
            if not self.closed:
                self.storage.close()
                self.closed = True
