"""A local stand-in for Azure DevOps that answers with invented data."""

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from threading import Thread
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

PUBLIC_URL = "https://azure.example.com/Contoso"
FAILED_BUILD = 8841
FAILED_LOG = 12

BACKLOG = [
    (1432, "Bug", "Active", "Alex Doe", "Checkout times out after 30 seconds"),
    (1431, "Bug", "New", None, "Cart badge keeps the old item count"),
    (1428, "User Story", "Active", "Sam Lee", "Save a delivery address"),
    (1427, "Task", "Active", "Sam Lee", "Validate postal codes per country"),
    (1425, "User Story", "Resolved", "Kim Park", "Filter products by colour"),
    (1421, "User Story", "New", "Alex Doe", "Email the receipt after payment"),
    (1420, "Task", "New", "Kim Park", "Add a retry to the payment client"),
    (1417, "Bug", "Resolved", "Alex Doe", "Discount code rejects lower case"),
    (1409, "Feature", "Active", "Kim Park", "Faster product search"),
    (1402, "Epic", "Active", "Kim Park", "Checkout that never loses an order"),
]

LOG_LINES = """\
Starting: Run integration tests
Task         : Command line
pytest tests/integration -q
tests/integration/test_payment.py::test_guest_payment
Connecting to Host=db.example.com;Username=shop;Password=not-a-real-password
E   TimeoutError: payment gateway did not answer within 30s
tests/integration/test_payment.py:88: TimeoutError
1 failed, 48 passed in 94.21s
##[error]Bash exited with code '1'.
""".splitlines()

_new_ids = count(1433)


def _work_item(
    item_id: int,
    kind: str | None = None,
    state: str | None = None,
    assignee: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    return {
        "id": item_id,
        "url": f"{PUBLIC_URL}/_apis/wit/workItems/{item_id}",
        "fields": {
            "System.WorkItemType": kind,
            "System.State": state,
            "System.AssignedTo": {"displayName": assignee} if assignee else None,
            "System.Title": title,
        },
    }


def _build() -> dict[str, Any]:
    return {
        "id": FAILED_BUILD,
        "buildNumber": "20261118.3",
        "definition": {"name": "shop-api"},
        "status": "completed",
        "result": "failed",
        "sourceBranch": "refs/heads/main",
        "requestedFor": {"displayName": "Alex Doe"},
        "queueTime": "2026-11-18T09:12:40Z",
        "finishTime": "2026-11-18T09:19:05Z",
        "_links": {
            "web": {"href": f"{PUBLIC_URL}/Shop/_build/results?buildId={FAILED_BUILD}"}
        },
    }


def _record(
    record_id: str, parent: str | None, kind: str, name: str, **extra: Any
) -> dict[str, Any]:
    return {
        "id": record_id,
        "parentId": parent,
        "type": kind,
        "name": name,
        "state": "completed",
        "result": "failed",
        "order": 1,
        **extra,
    }


def _timeline() -> dict[str, Any]:
    return {
        "records": [
            _record("stage", None, "Stage", "Test"),
            _record("job", "stage", "Job", "Integration"),
            _record(
                "step",
                "job",
                "Task",
                "Run integration tests",
                log={"id": FAILED_LOG},
                issues=[
                    {"type": "error", "message": "Bash exited with code '1'."},
                ],
            ),
        ]
    }


def _log_text() -> str:
    return "\n".join(
        f"2026-11-18T09:18:{second:02}.0000000Z {line}"
        for second, line in enumerate(LOG_LINES)
    )


def answer(method: str, path: str, query: dict[str, list[str]]) -> Any:
    """Return the body for one request; an unknown one raises ``LookupError``."""
    builds = r".*/_apis/build/builds"
    items = r".*/_apis/wit/workitems"
    if method == "GET":
        if re.fullmatch(builds, path):
            return {"value": [_build()]}
        if re.fullmatch(rf"{builds}/{FAILED_BUILD}", path):
            return _build()
        if path.endswith("/timeline"):
            return _timeline()
        if path.endswith("/logs"):
            return {"value": [{"id": FAILED_LOG, "lineCount": len(LOG_LINES)}]}
        if path.endswith(f"/logs/{FAILED_LOG}"):
            return _log_text()
        if re.fullmatch(items, path):
            wanted = {int(item_id) for item_id in query["ids"][0].split(",")}
            return {"value": [_work_item(*row) for row in BACKLOG if row[0] in wanted]}
    if method == "POST" and path.endswith("/_apis/wit/wiql"):
        return {"workItems": [{"id": row[0]} for row in BACKLOG]}
    if method == "POST" and re.fullmatch(rf"{items}/\$.+", path):
        return _work_item(next(_new_ids))
    if method == "PATCH" and (found := re.fullmatch(rf"{items}/(\d+)", path)):
        return _work_item(int(found[1]))
    raise LookupError(f"{method} {path}")


class _Handler(BaseHTTPRequestHandler):
    def _reply(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        url = urlsplit(self.path)
        try:
            body = answer(self.command, unquote(url.path), parse_qs(url.query))
            status = 200
        except LookupError as exc:
            body, status = {"message": f"not mocked: {exc}"}, 404
        is_text = isinstance(body, str)
        content = (body if is_text else json.dumps(body)).encode()
        self.send_response(status)
        self.send_header(
            "Content-Type", "text/plain" if is_text else "application/json"
        )
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    do_GET = do_POST = do_PATCH = _reply

    def log_message(self, format: str, *args: Any) -> None:
        pass


@contextmanager
def serve() -> Iterator[str]:
    """Serve on a free loopback port and yield the organization URL."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/Contoso"
    finally:
        server.shutdown()
        server.server_close()
