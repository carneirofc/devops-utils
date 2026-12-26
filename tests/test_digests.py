"""Digests: right answer, bounded output, and a fixed number of requests."""

import json
import re

import httpx
import pytest
from click.testing import CliRunner

from devops_utils.agent import tools
from devops_utils.cli.commands.azdo import azdo
from devops_utils.core.azure_devops import AzureDevOpsClient, list_work_items
from devops_utils.core.azure_devops.digests import (
    digest_backlog,
    digest_build_failure,
    digest_pipelines,
    digest_work_item,
    plain_text,
)
from devops_utils.core.logscan import excerpt, redact

ORG = "https://dev.azure.com/contoso"

BUILD = {
    "id": 9,
    "buildNumber": "2026.1",
    "definition": {"name": "CI"},
    "status": "completed",
    "result": "failed",
    "sourceBranch": "refs/heads/main",
    "queueTime": "2026-01-01T10:00:00Z",
    "finishTime": "2026-01-01T10:30:00Z",
}


def _record(id_, parent, type_, name, result="failed", order=1, log=None, issues=()):
    return {
        "id": id_,
        "parentId": parent,
        "type": type_,
        "name": name,
        "result": result,
        "order": order,
        "log": {"id": log} if log else None,
        "issues": [{"type": "error", "message": message} for message in issues],
    }


TIMELINE = [
    _record("t2", "j", "Task", "Lint", order=3, log=6, issues=["exit code 1"]),
    _record("s", None, "Stage", "Build"),
    _record("p", "s", "Phase", "phase"),
    _record("j", "p", "Job", "Linux"),
    _record("t0", "j", "Task", "Checkout", result="succeeded", log=4),
    _record("t1", "j", "Task", "Test", order=2, log=5, issues=["exit 1", "exit 2"]),
]

LONG_LOG = "\n".join(
    f"2026-01-01T10:00:00.1234567Z {text}"
    for text in [
        *(f"compiling unit {n}" for n in range(3500)),
        "E   AssertionError: expected 3, got 4",
        *(f"tidying {n}" for n in range(300)),
        "##[error]Bash exited with code '1'.",
    ]
)


class FakeAzureDevOps:
    def __init__(self, routes):
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request):
        self.requests.append(request)
        for pattern, answer in self.routes.items():
            if re.search(pattern, request.url.path):
                body = answer(request) if callable(answer) else answer
                if isinstance(body, str):
                    return httpx.Response(200, text=body)
                return httpx.Response(200, json=body)
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    def client(self):
        return AzureDevOpsClient(ORG, "tkn", transport=httpx.MockTransport(self))


def _log(request):
    start = int(request.url.params.get("startLine", 1))
    return "\n".join(LONG_LOG.splitlines()[start - 1 :])


@pytest.fixture
def broken_build():
    return FakeAzureDevOps(
        {
            r"/builds/9/timeline$": {"records": TIMELINE},
            r"/builds/9/logs$": {
                "value": [
                    {"id": 5, "lineCount": len(LONG_LOG.splitlines())},
                    {"id": 6, "lineCount": 2},
                ]
            },
            r"/builds/9/logs/5$": _log,
            r"/builds/9/logs/6$": "all fine\nE501 line too long: error",
            r"/builds/9$": lambda request: BUILD,
            r"/builds$": {"value": [BUILD]},
        }
    )


def test_build_digest_names_the_step_the_error_and_the_log_line(broken_build):
    digest = digest_build_failure(broken_build.client(), "P", 9)
    assert digest["verdict"] == "failed at Build > Linux > Test"
    test, lint = digest["failures"]
    assert lint["step"] == "Build > Linux > Lint"
    assert test["errors"] == ["exit 1"]
    assert "3501: E   AssertionError: expected 3, got 4" in test["log"]
    assert test["log"][-1] == "3802: ##[error]Bash exited with code '1'."
    assert len(json.dumps(digest)) < 3000


def test_build_digest_reads_logs_by_range_in_five_requests(broken_build):
    digest_build_failure(broken_build.client(), "P", 9)
    assert len(broken_build.requests) == 5
    (big_log,) = [r for r in broken_build.requests if r.url.path.endswith("/logs/5")]
    assert big_log.url.params["startLine"] == "1803"


def test_repeated_build_digest_costs_one_request(broken_build):
    client = broken_build.client()
    first = digest_build_failure(client, "P", 9)
    broken_build.requests.clear()
    assert digest_build_failure(client, "P", 9) == first
    assert [r.url.path for r in broken_build.requests] == [
        "/contoso/P/_apis/build/builds/9"
    ]


def test_rerun_build_is_not_answered_from_memory(broken_build):
    client = broken_build.client()
    digest_build_failure(client, "P", 9)
    broken_build.routes[r"/builds/9$"] = {**BUILD, "finishTime": "2026-01-01T12:00:00Z"}
    broken_build.requests.clear()
    digest_build_failure(client, "P", 9)
    assert len(broken_build.requests) > 1


def test_running_build_is_never_remembered(broken_build):
    broken_build.routes[r"/builds/9$"] = {**BUILD, "status": "inProgress"}
    client = broken_build.client()
    digest_build_failure(client, "P", 9)
    broken_build.requests.clear()
    digest_build_failure(client, "P", 9)
    assert len(broken_build.requests) == 5


def test_build_digest_finds_the_newest_failure(broken_build):
    digest = digest_build_failure(
        broken_build.client(), "P", definition=3, branch="main"
    )
    assert digest["build"]["id"] == 9
    query = broken_build.requests[0].url.params
    assert (query["resultFilter"], query["definitions"]) == ("failed", "3")


def test_failed_job_without_a_failed_task_is_reported():
    server = FakeAzureDevOps(
        {
            r"/timeline$": {
                "records": [
                    _record("j", None, "Job", "Linux", issues=["agent lost"]),
                    _record("t", "j", "Task", "Test", result="canceled"),
                ]
            },
            r"/logs$": {"value": []},
            r"/builds/9$": BUILD,
        }
    )
    (failure,) = digest_build_failure(server.client(), "P", 9)["failures"]
    assert failure == {"step": "Linux", "errors": ["agent lost"]}


def _run(id_, result, definition="CI", branch="refs/heads/main"):
    return {
        **BUILD,
        "id": id_,
        "result": result,
        "definition": {"name": definition},
        "sourceBranch": branch,
        "status": "completed" if result else "inProgress",
    }


def test_pipeline_digest_puts_broken_first_and_finds_the_breaking_run():
    server = FakeAzureDevOps(
        {
            r"/builds$": {
                "value": [
                    _run(6, None),
                    _run(5, "failed"),
                    _run(4, "canceled"),
                    _run(3, "failed"),
                    _run(2, "succeeded"),
                    _run(1, "failed"),
                    _run(7, "succeeded", definition="AA"),
                    _run(8, "succeeded", branch="refs/pull/1/merge"),
                    _run(9, "succeeded", branch="refs/pull/2/merge"),
                ]
            }
        }
    )
    digest = digest_pipelines(server.client(), "P")
    assert len(server.requests) == 1
    assert digest["failing"] == 1
    broken, *healthy = digest["pipelines"]
    assert broken["failing_since"]["id"] == 3
    assert broken["failing_since"]["failures_in_a_row"] == 2
    assert broken["latest"]["result"] == "inProgress"
    assert broken["median_minutes"] == 30
    assert [(p["pipeline"], p["branch"], p["runs"]) for p in healthy] == [
        ("AA", "main", 1),
        ("CI", "(pull requests)", 2),
    ]


def _work_item(id_, parent=None, **fields):
    return {
        "id": id_,
        "url": "u",
        "fields": {
            "System.Title": f"item {id_}",
            "System.State": "Active",
            "System.WorkItemType": "Task",
            **({"System.Parent": parent} if parent else {}),
            **fields,
        },
    }


def _batch(items):
    def answer(request):
        ids = [int(i) for i in request.url.params["ids"].split(",")]
        assert len(ids) <= 200
        return {"value": [items.get(i) for i in ids]}

    return answer


def test_work_item_digest_resolves_the_hierarchy_in_batches():
    link = "https://dev.azure.com/contoso/_apis/wit/workItems/"
    detail = _work_item(
        5,
        **{
            "System.Description": "<p>Fix&nbsp;it</p><ul><li>one</li><li>two</li></ul>",
            "System.CommentCount": 2,
        },
    )
    detail["relations"] = [
        {"rel": "System.LinkTypes.Hierarchy-Reverse", "url": f"{link}4"},
        *(
            {"rel": "System.LinkTypes.Hierarchy-Forward", "url": f"{link}{n}"}
            for n in (12, 11, 13)
        ),
        {"rel": "ArtifactLink", "url": "vstfs:///Git/Commit/p%2Fr%2Fabc123"},
    ]
    items = {n: _work_item(n) for n in (1, 11, 12)}
    items[4] = _work_item(4, parent=1)
    server = FakeAzureDevOps({r"/workitems/5$": detail, r"/workitems$": _batch(items)})

    digest = digest_work_item(server.client(), 5)

    assert digest["description"] == "Fix it\n- one\n- two"
    assert [a["id"] for a in digest["ancestors"]] == [4, 1]
    assert [c["id"] for c in digest["children"]] == [11, 12, 13]
    assert digest["children"][0]["title"] == "item 11"
    assert digest["references"] == [{"kind": "commit", "target": "abc123"}]
    assert digest["comment_count"] == 2
    assert len(server.requests) == 3


def _backlog_server(count):
    items = {n: _work_item(n) for n in range(1, count + 1)}
    return FakeAzureDevOps(
        {
            r"/wiql$": {"workItems": [{"id": n} for n in items]},
            r"/workitems$": _batch(items),
        }
    )


def test_backlog_digest_counts_everything_but_lists_a_few():
    server = _backlog_server(450)
    digest = digest_backlog(server.client(), "P", top=450, show=2)
    assert digest["counted"] == 450
    assert digest["more_items_not_counted"] is True
    assert digest["by_state"] == {"Active": 450}
    assert digest["by_assignee"] == {"(none)": 450}
    assert digest["rows"] == [
        [1, "Task", "Active", None, "item 1"],
        [2, "Task", "Active", None, "item 2"],
    ]
    assert len(server.requests) == 4


def test_listing_over_200_items_is_split_and_keeps_its_order():
    server = _backlog_server(450)
    listed = list_work_items(server.client(), "P", top=450)
    assert [item["id"] for item in listed] == list(range(1, 451))


def test_deleted_items_are_left_out_of_a_listing():
    server = FakeAzureDevOps(
        {
            r"/wiql$": {"workItems": [{"id": 1}, {"id": 2}]},
            r"/workitems$": _batch({1: _work_item(1)}),
        }
    )
    assert [item["id"] for item in list_work_items(server.client(), "P")] == [1]


@pytest.mark.parametrize(
    ("line", "kept"),
    [
        ("Authorization: Bearer abcdefghijklmnopqrstu", "Bearer ***"),
        ("git clone https://me:hunter22@host/x", "https://me:***@host/x"),
        ('DB_PASSWORD="hunter22"', 'DB_PASSWORD="***"'),
        ("AccountKey=abcdefghijklmnop1234==", "AccountKey=***"),
    ],
)
def test_redact_masks_credentials(line, kept):
    assert kept in redact(line)


def test_redact_keeps_ordinary_compiler_errors():
    message = "SyntaxError: unexpected token: foo in secret.ts"
    assert redact(message) == message


def test_excerpt_ignores_success_counts_and_repeats():
    log = "\n".join(
        ["Build: 0 errors, 0 failed"]
        + [f"error in file {n}" if n % 10 == 0 else "ok" for n in range(100)]
    )
    found = excerpt(log)
    assert [line for line in found.lines if "error in" in line] == [
        "2: error in file 0"
    ]


def test_excerpt_is_bounded_and_counts_what_it_left_out():
    log = "\n".join(
        f"{word} error" if n % 20 == 0 else "ok"
        for n, word in enumerate(
            f"{chr(97 + n % 26)}{chr(97 + n // 26 % 26)}" for n in range(2000)
        )
    )
    found = excerpt(log, max_lines=40)
    assert len(found.lines) <= 40
    assert found.omitted_matches > 0


def test_excerpt_falls_back_to_the_end_of_a_quiet_log():
    found = excerpt("\n".join(f"line {n}" for n in range(100)))
    assert found.lines[-1] == "100: line 99"
    assert len(found.lines) == 15


def test_plain_text_drops_markup_and_scripts():
    assert plain_text("<div>a <b>b</b></div><script>x()</script><br>c") == "a b\nc"


def test_cli_digest_forwards_and_reports_errors_on_one_line(monkeypatch):
    monkeypatch.setattr(
        tools, "azdo_digest_work_item", lambda work_item_id: {"id": work_item_id}
    )
    result = CliRunner().invoke(azdo, ["digest", "item", "5", "-o", "id"])
    assert (result.exit_code, result.stdout) == (0, "5\n")

    def missing(work_item_id):
        raise ValueError("Missing required environment variable(s): X")

    monkeypatch.setattr(tools, "azdo_digest_work_item", missing)
    result = CliRunner().invoke(azdo, ["digest", "item", "5"])
    assert result.exit_code == 1
    assert result.stderr == "Error: Missing required environment variable(s): X\n"
