"""HTTP client for the Azure DevOps REST API (cloud + on-prem Server).

The ``httpx`` import is deferred so importing the package never requires the
``azure`` extra when these tools are unused (mirrors :mod:`devops_utils.mcp.server`).

Credentials are **never** read from the machine (no ``az`` CLI, credential files
or Windows credential store). The bearer token is supplied out-of-band through
the ``AZURE_DEVOPS_TOKEN`` environment variable.
"""

from __future__ import annotations

import base64
import json as jsonlib
import os
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from devops_utils.core.azure_devops.policy import (
    RequestRefusedError,
    WriteKind,
    WriteRequest,
    authorize,
    record_created,
)

if TYPE_CHECKING:
    from devops_utils.core.azure_devops.session import Session

DEFAULT_API_VERSION = "7.1"
MAX_RESPONSE_BYTES = 64 * 1024 * 1024
MAX_ERROR_CHARS = 2000
MAX_PARALLEL_READS = 4
READ_RETRIES = 2
_RETRYABLE_STATUS = frozenset({429, 503})

# Environment variables the client reads its configuration from.
ENV_ORG_URL = "AZURE_DEVOPS_ORG_URL"
ENV_TOKEN = "AZURE_DEVOPS_TOKEN"  # nosec B105 - env var name, not a secret
ENV_AUTH_SCHEME = "AZURE_DEVOPS_AUTH_SCHEME"
ENV_API_VERSION = "AZURE_DEVOPS_API_VERSION"


class AzureDevOpsError(RuntimeError):
    """Raised when the Azure DevOps API does not answer with a usable result."""

    def __init__(self, status_code: int, method: str, url: str, body: str) -> None:
        self.status_code = status_code
        self.method = method
        self.url = url
        self.body = body
        super().__init__(f"{method} {url} -> HTTP {status_code}: {body}")


class AzureDevOpsConnectionError(RuntimeError):
    """The connection failed before a response arrived."""


class WriteOutcomeUnknownError(AzureDevOpsConnectionError):
    """A write was sent but never answered, so it may have been applied."""


def _require_httpx() -> "Any":
    try:
        import httpx
    except ModuleNotFoundError as exc:  # pragma: no cover - trivial guard
        raise SystemExit(
            "The Azure DevOps tools require the 'azure' extra. "
            "Install it with: pip install devops-utils[azure]"
        ) from exc
    return httpx


class AzureDevOpsClient:
    """Thin wrapper over ``httpx`` for the Azure DevOps REST API.

    Args:
        org_url: Base URL. Cloud ``https://dev.azure.com/{org}`` or on-prem
            ``https://server/tfs/{collection}``. A trailing slash is stripped.
        token: Bearer token or Personal Access Token (see ``auth_scheme``).
        auth_scheme: ``"bearer"`` sends ``Authorization: Bearer <token>``;
            ``"pat"`` sends ``Authorization: Basic base64(":" + token)`` which is
            how Azure DevOps expects a raw PAT.
        api_version: REST ``api-version`` query value. Lower it for older
            on-prem servers (e.g. ``"6.0"``).
    """

    def __init__(
        self,
        org_url: str,
        token: str,
        auth_scheme: str = "bearer",
        api_version: str = DEFAULT_API_VERSION,
        transport: "Any | None" = None,
    ) -> None:
        if not org_url or not org_url.strip():
            raise ValueError("org_url is required")
        if not token or not token.strip():
            raise ValueError("token is required")
        scheme = auth_scheme.strip().lower()
        if scheme not in ("bearer", "pat"):
            raise ValueError(
                f"auth_scheme must be 'bearer' or 'pat', got {auth_scheme!r}"
            )

        self.org_url = org_url.strip().rstrip("/")
        self.token = token.strip()
        self.auth_scheme = scheme
        self.api_version = api_version.strip() or DEFAULT_API_VERSION
        # Optional httpx transport, used by tests to mock the network.
        self._transport = transport
        self._session: Session | None = None

    @classmethod
    def from_env(cls) -> "AzureDevOpsClient":
        """Build a client from environment variables.

        Reads ``AZURE_DEVOPS_ORG_URL`` and ``AZURE_DEVOPS_TOKEN`` (both required),
        and optional ``AZURE_DEVOPS_AUTH_SCHEME`` (default ``bearer``) and
        ``AZURE_DEVOPS_API_VERSION`` (default ``7.1``).
        """
        org_url = os.environ.get(ENV_ORG_URL, "")
        token = os.environ.get(ENV_TOKEN, "")
        missing = [
            name
            for name, value in ((ENV_ORG_URL, org_url), (ENV_TOKEN, token))
            if not value.strip()
        ]
        if missing:
            raise ValueError(
                "Missing required environment variable(s): "
                + ", ".join(missing)
                + ". Set them in the environment or in an env file "
                "(~/.devops-utils.env, ./.env.devops-utils, or the path in "
                "DEVOPS_UTILS_ENV_FILE) before using the Azure DevOps tools."
            )
        return cls(
            org_url=org_url,
            token=token,
            auth_scheme=os.environ.get(ENV_AUTH_SCHEME, "bearer"),
            api_version=os.environ.get(ENV_API_VERSION, DEFAULT_API_VERSION),
        )

    def _auth_header(self) -> str:
        if self.auth_scheme == "pat":
            encoded = base64.b64encode(f":{self.token}".encode()).decode("ascii")
            return f"Basic {encoded}"
        return f"Bearer {self.token}"

    def _url(self, path: str) -> str:
        return f"{self.org_url}/{path.lstrip('/')}"

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any | None = None,
        content: bytes | None = None,
        content_type: str | None = None,
        api_version: str | None = None,
        base_url: str | None = None,
    ) -> Any:
        """Perform a request and return the parsed JSON body (or ``None``).

        ``api-version`` is injected into the query string unless already present.
        ``base_url`` overrides ``org_url`` for cloud code search, the one API on
        a different host; any other host is refused so the token stays home.

        Writes need an approval (see :mod:`~devops_utils.core.azure_devops.policy`)
        and are sent exactly once. Reads are retried when throttled or dropped.

        Raises:
            RequestRefusedError: The request is not allowed; nothing was sent.
            AzureDevOpsError: The server answered with something other than a result.
            AzureDevOpsConnectionError: The connection failed.
        """
        _require_httpx()
        base = (base_url or self.org_url).rstrip("/")
        if base not in (self.org_url, search_base_url(self.org_url)):
            raise RequestRefusedError(f"refused to send the token to {base}")

        query: dict[str, Any] = dict(params or {})
        query.setdefault("api-version", api_version or self.api_version)

        headers = {"Authorization": self._auth_header(), "Accept": "application/json"}
        if content_type:
            headers["Content-Type"] = content_type

        method = method.upper()
        request = self.session.http.build_request(
            method,
            f"{base}/{path.lstrip('/')}",
            params=query,
            json=json,
            content=content,
            headers=headers,
        )
        write = authorize(method, self._relative_path(base, request))
        result = self._send(request, write)
        if write and write.kind is WriteKind.CREATE_WORK_ITEM:
            created = result.get("id") if isinstance(result, dict) else None
            if isinstance(created, int):
                record_created(created)
        return result

    @property
    def session(self) -> Session:
        """The connection pool, shared unless a test transport was injected."""
        if self._session is None:
            from devops_utils.core.azure_devops.session import Session, shared_session

            self._session = (
                Session(self._transport)
                if self._transport is not None
                else shared_session(self.org_url, self._auth_header())
            )
        return self._session

    def gather(self, reads: Sequence[Callable[[], Any]]) -> list[Any]:
        """Run independent reads in parallel, keeping their order.

        Write approvals do not carry over to the worker threads, so a write
        passed here by mistake is refused.
        """
        if len(reads) < 2:
            return [read() for read in reads]
        _ = self.session
        with ThreadPoolExecutor(max_workers=MAX_PARALLEL_READS) as pool:
            return list(pool.map(lambda read: read(), reads))

    @staticmethod
    def _relative_path(base: str, request: Any) -> str:
        import httpx

        root = httpx.URL(base).raw_path.decode("ascii").rstrip("/")
        path: str = request.url.raw_path.decode("ascii").partition("?")[0]
        if not path.startswith(f"{root}/"):
            raise RequestRefusedError(f"refused {path}: outside {base}")
        return path[len(root) :]

    def _send(self, request: Any, write: WriteRequest | None) -> Any:
        import httpx

        attempts = 1 if write else 1 + READ_RETRIES
        for attempt in range(1, attempts + 1):
            self.session.wait_for_turn()
            try:
                response = self.session.http.send(request, stream=True)
                try:
                    body = _read_bounded(response)
                finally:
                    response.close()
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                raise AzureDevOpsConnectionError(
                    f"cannot connect to {request.url.host}: {exc}"
                ) from exc
            except (httpx.RemoteProtocolError, httpx.ReadError) as exc:
                if attempt < attempts:
                    continue
                raise _connection_failure(request, write, exc) from exc
            except httpx.TransportError as exc:
                raise _connection_failure(request, write, exc) from exc

            throttled = self.session.note_throttle(response.headers)
            if (
                throttled
                and response.status_code in _RETRYABLE_STATUS
                and attempt < attempts
            ):
                continue
            return _parse(request, response, body)
        raise AssertionError("unreachable")


def segment(value: object) -> str:
    """Quote ``value`` as exactly one URL path segment.

    Names reach the client from an agent, so ``/``, ``?`` and ``..`` must not be
    able to turn one endpoint into another.
    """
    text = str(value)
    if text.strip() in ("", ".", ".."):
        raise ValueError(f"{text!r} is not a valid Azure DevOps name or id")
    return quote(text, safe="")


def search_base_url(org_url: str) -> str:
    """Derive the Search-service base URL from the org URL.

    Cloud hosts the Search API on ``almsearch.dev.azure.com``; on-prem serves
    it from the collection URL itself.
    """
    return org_url.replace("://dev.azure.com", "://almsearch.dev.azure.com", 1)


def _read_bounded(response: Any) -> bytes:
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > MAX_RESPONSE_BYTES:
            raise AzureDevOpsError(
                response.status_code,
                response.request.method,
                str(response.request.url),
                f"response is larger than {MAX_RESPONSE_BYTES // 1024 // 1024} MiB; "
                "narrow the request, e.g. with a line range",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _connection_failure(
    request: Any, write: WriteRequest | None, exc: Exception
) -> AzureDevOpsConnectionError:
    reason = f"{type(exc).__name__}: {exc}"
    if write is None:
        return AzureDevOpsConnectionError(
            f"{request.method} {request.url} failed: {reason}"
        )
    return WriteOutcomeUnknownError(
        f"no answer to the request to {write} ({reason}). It may have been applied: "
        "check the item before trying again"
    )


def _parse(request: Any, response: Any, body: bytes) -> Any:
    status = response.status_code
    content_type = response.headers.get("Content-Type", "").lower()
    if status in (203, 302) or (status < 300 and content_type.startswith("text/html")):
        raise AzureDevOpsError(
            status,
            request.method,
            str(request.url),
            "got a sign-in page instead of data; check that AZURE_DEVOPS_TOKEN is "
            "valid, not expired, and matches AZURE_DEVOPS_AUTH_SCHEME",
        )
    text = body.decode(response.charset_encoding or "utf-8", errors="replace")
    if status < 200 or status >= 300:
        raise AzureDevOpsError(
            status, request.method, str(request.url), _error_message(text)
        )
    if not body:
        return None
    if content_type.startswith("text/plain"):
        return text
    try:
        return jsonlib.loads(text)
    except ValueError:
        return text


def _error_message(text: str) -> str:
    try:
        parsed = jsonlib.loads(text)
    except ValueError:
        parsed = None
    message = parsed.get("message") if isinstance(parsed, dict) else None
    return str(message or text)[:MAX_ERROR_CHARS]
