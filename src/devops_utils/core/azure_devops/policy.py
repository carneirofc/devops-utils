"""Decide which requests may reach Azure DevOps.

The client is read-only by default. Every request falls into one of three
groups:

- a **read**: any ``GET``, plus the two query endpoints that use ``POST``;
- a **known write**: one of the endpoints in :class:`WriteKind`, allowed only
  inside :func:`approved_writes` and only for the targets the approval names;
- **anything else**, ``DELETE`` included: refused, approved or not.

The approval lives in a context variable, so it ends with the ``with`` block and
does not leak into threads or later calls.
"""

from __future__ import annotations

import re
from collections.abc import Container, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import Enum


class RequestRefusedError(PermissionError):
    """The client refused to send a request; nothing reached the server."""


class WriteNotApprovedError(RequestRefusedError):
    """A write was attempted without an approval that covers it."""


class WriteKind(Enum):
    """Every change this package is able to make upstream."""

    CREATE_WORK_ITEM = "create a work item"
    UPDATE_WORK_ITEM = "update work item"
    UPLOAD_ATTACHMENT = "upload an attachment"
    TAG_BUILD = "tag build"
    COMMENT_PULL_REQUEST = "comment on pull request"


@dataclass(frozen=True)
class WriteRequest:
    """One classified write and the id it targets, when it has one."""

    kind: WriteKind
    target: int | None = None

    def __str__(self) -> str:
        suffix = "" if self.target is None else f" {self.target}"
        return f"{self.kind.value}{suffix}"


@dataclass
class WriteApproval:
    """The exact changes a human agreed to.

    ``creates`` and ``uploads`` are budgets that each request uses up. The id
    containers name what may be changed. A work item created under the approval
    joins it, so its own state, links and comments can follow.
    """

    change: str
    creates: int = 0
    uploads: int = 0
    work_items: Container[int] = frozenset()
    builds: Container[int] = frozenset()
    pull_requests: Container[int] = frozenset()
    _created: set[int] = field(default_factory=set)

    def consume(self, write: WriteRequest) -> bool:
        """Use the approval for ``write``; ``False`` when it is not covered."""
        match write.kind:
            case WriteKind.CREATE_WORK_ITEM:
                self.creates -= 1
                return self.creates >= 0
            case WriteKind.UPLOAD_ATTACHMENT:
                self.uploads -= 1
                return self.uploads >= 0
            case WriteKind.UPDATE_WORK_ITEM:
                return write.target in self.work_items or write.target in self._created
            case WriteKind.TAG_BUILD:
                return write.target in self.builds
            case WriteKind.COMMENT_PULL_REQUEST:
                return write.target in self.pull_requests

    def record_created(self, work_item_id: int) -> None:
        self._created.add(work_item_id)


_current: ContextVar[WriteApproval | None] = ContextVar(
    "devops_utils_write_approval", default=None
)


@contextmanager
def approved_writes(approval: WriteApproval) -> Iterator[WriteApproval]:
    """Allow the writes ``approval`` names until the block ends."""
    token = _current.set(approval)
    try:
        yield approval
    finally:
        _current.reset(token)


_READ_POSTS = (
    re.compile(r"/[^/]+/_apis/wit/wiql", re.IGNORECASE),
    re.compile(r"/[^/]+/_apis/search/codesearchresults", re.IGNORECASE),
)

_WRITES = (
    (
        "POST",
        re.compile(r"/[^/]+/_apis/wit/workitems/(?:\$|%24)[^/]+", re.IGNORECASE),
        WriteKind.CREATE_WORK_ITEM,
    ),
    (
        "PATCH",
        re.compile(r"/_apis/wit/workitems/(?P<target>\d+)", re.IGNORECASE),
        WriteKind.UPDATE_WORK_ITEM,
    ),
    (
        "POST",
        re.compile(r"/_apis/wit/attachments", re.IGNORECASE),
        WriteKind.UPLOAD_ATTACHMENT,
    ),
    (
        "POST",
        re.compile(r"/[^/]+/_apis/build/builds/(?P<target>\d+)/tags", re.IGNORECASE),
        WriteKind.TAG_BUILD,
    ),
    (
        "POST",
        re.compile(
            r"/[^/]+/_apis/git/repositories/[^/]+/pullrequests/(?P<target>\d+)"
            r"/threads(?:/\d+/comments)?",
            re.IGNORECASE,
        ),
        WriteKind.COMMENT_PULL_REQUEST,
    ),
)


def classify(method: str, path: str) -> WriteRequest | None:
    """Return the write ``method path`` performs, or ``None`` for a read.

    ``path`` is the final, still percent-encoded path relative to the
    organization URL. An unknown request raises :class:`RequestRefusedError`.
    """
    if method == "GET":
        return None
    if method == "POST" and any(read.fullmatch(path) for read in _READ_POSTS):
        return None
    for verb, pattern, kind in _WRITES:
        if method == verb and (found := pattern.fullmatch(path)):
            target = found.groupdict().get("target")
            return WriteRequest(kind, int(target) if target else None)
    raise RequestRefusedError(
        f"refused {method} {path}: not a known Azure DevOps read or supported write"
    )


def authorize(method: str, path: str) -> WriteRequest | None:
    """Classify a request and refuse a write the current approval does not cover."""
    write = classify(method, path)
    if write is None:
        return None
    approval = _current.get()
    if approval is None:
        raise WriteNotApprovedError(
            f"refused to {write}: writes need an explicit approval. Use the CLI or "
            "MCP confirmation, or wrap the call in approved_writes(WriteApproval(...))"
        )
    if not approval.consume(write):
        raise WriteNotApprovedError(
            f"refused to {write}: the approved change was {approval.change!r}"
        )
    return write


def record_created(work_item_id: int) -> None:
    """Extend the current approval to a work item it just created."""
    if approval := _current.get():
        approval.record_created(work_item_id)
