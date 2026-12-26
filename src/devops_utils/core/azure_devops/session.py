"""Process-wide HTTP state shared by clients of one organization and token.

Creating an ``httpx.Client`` loads the CA bundle, and its first request pays a
TCP and TLS handshake. A long-lived MCP server used to pay both on every call,
so clients with the same organization and credentials share one pool here,
together with the server's back-off requests and a small memory cache. Nothing
is written to disk.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Hashable, Mapping
from functools import lru_cache
from http.cookiejar import DefaultCookiePolicy
from typing import Any

MAX_CONNECTIONS = 4
KEEPALIVE_SECONDS = 30.0
REQUEST_TIMEOUT_SECONDS = 30.0
MAX_THROTTLE_WAIT_SECONDS = 30.0
MAX_REMEMBERED = 64


class ThrottledError(RuntimeError):
    """The server asked for a longer pause than a caller should sit through."""


class Session:
    """A connection pool, its throttle state, and a bounded memory cache."""

    def __init__(self, transport: Any | None = None) -> None:
        import httpx

        self.http = httpx.Client(
            timeout=REQUEST_TIMEOUT_SECONDS,
            transport=transport,
            follow_redirects=False,
            limits=httpx.Limits(
                max_connections=MAX_CONNECTIONS,
                max_keepalive_connections=MAX_CONNECTIONS,
                keepalive_expiry=KEEPALIVE_SECONDS,
            ),
        )
        self.http.cookies.jar.set_policy(DefaultCookiePolicy(allowed_domains=[]))
        self._lock = threading.Lock()
        self._resume_at = 0.0
        self._remembered: OrderedDict[Hashable, Any] = OrderedDict()

    def wait_for_turn(self) -> None:
        """Sleep out a pause the server asked for, or refuse if it is too long."""
        remaining = self._resume_at - time.monotonic()
        if remaining > MAX_THROTTLE_WAIT_SECONDS:
            raise ThrottledError(
                f"Azure DevOps asked for no requests for another {remaining:.0f}s; "
                "try again after that"
            )
        if remaining > 0:
            time.sleep(remaining)

    def note_throttle(self, headers: Mapping[str, str]) -> bool:
        """Record a ``Retry-After`` header, which can accompany a success too."""
        try:
            seconds = float(headers.get("Retry-After", ""))
        except ValueError:
            return False
        with self._lock:
            self._resume_at = max(self._resume_at, time.monotonic() + seconds)
        return True

    def recall(self, key: Hashable) -> Any | None:
        """Return what :meth:`remember` stored under ``key``, if still held."""
        with self._lock:
            if key not in self._remembered:
                return None
            self._remembered.move_to_end(key)
            return self._remembered[key]

    def remember(self, key: Hashable, value: Any) -> None:
        """Keep ``value`` in memory, dropping the least recently used one."""
        with self._lock:
            self._remembered[key] = value
            self._remembered.move_to_end(key)
            while len(self._remembered) > MAX_REMEMBERED:
                self._remembered.popitem(last=False)


@lru_cache(maxsize=4)
def shared_session(org_url: str, authorization: str) -> Session:
    """Return the process-wide session for one organization and credential."""
    return Session()
