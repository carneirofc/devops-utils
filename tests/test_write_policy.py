"""Nothing changes upstream unless a human agreed to that exact change."""

import json
import threading

import httpx
import pytest

from devops_utils.agent import tools
from devops_utils.agent.approvals import approval_for, describe_change
from devops_utils.core.azure_devops import AzureDevOpsClient, AzureDevOpsError
from devops_utils.core.azure_devops.client import (
    AzureDevOpsConnectionError,
    WriteOutcomeUnknownError,
    segment,
)
from devops_utils.core.azure_devops.policy import (
    RequestRefusedError,
    WriteApproval,
    WriteNotApprovedError,
    approved_writes,
    classify,
)
from devops_utils.core.azure_devops.session import ThrottledError
from devops_utils.mcp import server

ORG = "https://dev.azure.com/contoso"

WRITE_CALLS = {
    "azdo_apply_plan": {
        "plan": {
            "project": "P",
            "items": [
                {"ref": "a", "type": "Feature", "title": "A", "state": "Closed"},
                {"type": "Task", "title": "B", "parent": "ref:a", "comments": ["c"]},
                {"id": 7, "state": "Active"},
            ],
        }
    },
    "azdo_create_work_item": {"project": "P", "work_item_type": "Bug", "title": "t"},
    "azdo_comment_work_item": {"work_item_id": 7, "text": "hi"},
    "azdo_set_work_item_tags": {"work_item_id": 7, "tags": ["a"]},
    "azdo_update_work_item": {"work_item_id": 7, "state": "Active"},
    "azdo_add_work_item_link": {
        "work_item_id": 7,
        "kind": "commit",
        "value": "abc",
        "project": "P",
        "repo": "R",
    },
    "azdo_remove_work_item_link": {
        "work_item_id": 7,
        "kind": "build",
        "value": "9",
    },
    "azdo_add_work_item_attachment": {"work_item_id": 7, "file_path": __file__},
    "azdo_tag_build": {"project": "P", "build_id": 9, "tags": ["a"]},
    "azdo_comment_pull_request": {
        "project": "P",
        "repo": "R",
        "pull_request_id": 3,
        "text": "hi",
    },
}

READ_CALLS = {
    "azdo_list_repositories": {},
    "azdo_find_repo_files": {"project": "P", "repo": "R"},
    "azdo_code_search": {"project": "P", "text": "x"},
    "azdo_list_work_items": {"project": "P"},
    "azdo_search_work_items": {"project": "P", "text": "x"},
    "azdo_get_work_item": {"work_item_id": 7, "relations": True, "full": True},
    "azdo_list_build_definitions": {"project": "P"},
    "azdo_list_builds": {"project": "P"},
    "azdo_get_build": {"project": "P", "build_id": 9},
    "azdo_get_build_timeline": {"project": "P", "build_id": 9},
    "azdo_list_build_logs": {"project": "P", "build_id": 9},
    "azdo_get_build_log": {"project": "P", "build_id": 9, "log_id": 1},
}


class FakeServer:
    """Answers every request and keeps what it received."""

    def __init__(self, respond=None):
        self.requests: list[httpx.Request] = []
        self._respond = respond

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self._respond:
            response: httpx.Response = self._respond(request)
            return response
        if request.url.path.endswith("/wiql"):
            return httpx.Response(200, json={"workItems": [{"id": 7}]})
        relations = [{"rel": "ArtifactLink", "url": "vstfs:///Build/Build/9"}]
        return httpx.Response(
            200,
            json={
                "id": 100 + len(self.requests),
                "rev": 3,
                "url": "https://x/1",
                "fields": {},
                "relations": relations,
                "project": {"id": "pid"},
            },
        )

    @property
    def writes(self) -> list[httpx.Request]:
        return [
            request
            for request in self.requests
            if classify(
                request.method,
                request.url.raw_path.decode()
                .partition("?")[0]
                .removeprefix("/contoso"),
            )
        ]

    def client(self) -> AzureDevOpsClient:
        return AzureDevOpsClient(ORG, "tkn", transport=httpx.MockTransport(self))


@pytest.fixture
def upstream(monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(tools, "_azdo_client", fake.client)
    return fake


def test_every_write_tool_is_exercised_here():
    assert set(WRITE_CALLS) == {fn.__name__ for fn in server.WRITE_TOOLS}


@pytest.mark.parametrize("name", [n for n in WRITE_CALLS if n != "azdo_apply_plan"])
def test_write_tool_without_approval_changes_nothing(name, upstream):
    with pytest.raises(WriteNotApprovedError):
        getattr(tools, name)(**WRITE_CALLS[name])
    assert upstream.writes == []


def test_plan_without_approval_changes_nothing(upstream):
    results = tools.azdo_apply_plan(**WRITE_CALLS["azdo_apply_plan"])
    assert {result["status"] for result in results} == {"failed"}
    assert upstream.writes == []


@pytest.mark.parametrize("name", WRITE_CALLS)
def test_write_tool_runs_under_its_own_approval(name, upstream):
    arguments = WRITE_CALLS[name]
    with approved_writes(approval_for(name, arguments)):
        result = getattr(tools, name)(**arguments)
    assert upstream.writes
    if name == "azdo_apply_plan":
        assert [r["status"] for r in result] == ["created", "created", "updated"]


@pytest.mark.parametrize("name", READ_CALLS)
def test_read_tool_never_sends_a_write(name, upstream):
    getattr(tools, name)(**READ_CALLS[name])
    assert upstream.requests
    assert upstream.writes == []


def test_approval_does_not_cover_another_work_item(upstream):
    with (
        approved_writes(approval_for("azdo_comment_work_item", {"work_item_id": 7})),
        pytest.raises(WriteNotApprovedError, match="work item 8"),
    ):
        tools.azdo_comment_work_item(8, "hi")
    assert upstream.requests == []


def test_approval_covers_one_create_only(upstream):
    arguments = WRITE_CALLS["azdo_create_work_item"]
    with approved_writes(approval_for("azdo_create_work_item", arguments)):
        tools.azdo_create_work_item(**arguments)
        with pytest.raises(WriteNotApprovedError):
            tools.azdo_create_work_item(**arguments)
    assert len(upstream.writes) == 1


def test_approval_ends_with_its_block(upstream):
    with approved_writes(approval_for("azdo_comment_work_item", {"work_item_id": 7})):
        pass
    with pytest.raises(WriteNotApprovedError):
        tools.azdo_comment_work_item(7, "hi")


def test_approval_does_not_reach_other_threads(upstream):
    outcome: list[type] = []

    def attempt():
        try:
            tools.azdo_comment_work_item(7, "hi")
        except WriteNotApprovedError as exc:
            outcome.append(type(exc))

    with approved_writes(WriteApproval("x", work_items={7})):
        thread = threading.Thread(target=attempt)
        thread.start()
        thread.join()
    assert outcome == [WriteNotApprovedError]


def test_unregistered_tool_gets_an_empty_approval():
    approval = approval_for("azdo_new_tool", {"work_item_id": 7})
    assert approval == WriteApproval(change="azdo_new_tool")


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("DELETE", "_apis/wit/workitems/7"),
        ("PUT", "P/_apis/git/repositories/R"),
        ("PATCH", "P/_apis/build/builds/9"),
        ("POST", "P/_apis/build/builds"),
        ("POST", "P/_apis/wit/wiql/../queries/Shared"),
        ("POST", "_apis/wit/workitemsdelete"),
        ("PATCH", "../other/_apis/wit/workitems/7"),
        ("OPTIONS", "_apis"),
    ],
)
@pytest.mark.usefixtures("_writes_approved")
def test_unsupported_requests_are_refused_even_when_approved(method, path):
    fake = FakeServer()
    with pytest.raises(RequestRefusedError):
        fake.client().request(method, path)
    assert fake.requests == []


def test_token_is_not_sent_to_another_host():
    fake = FakeServer()
    with pytest.raises(RequestRefusedError, match="evil"):
        fake.client().request("GET", "_apis/x", base_url="https://evil.example/contoso")
    assert fake.requests == []


@pytest.mark.parametrize("name", ["..", ".", "", " "])
def test_segment_rejects_names_that_change_the_path(name):
    with pytest.raises(ValueError):
        segment(name)


def test_names_cannot_escape_their_path_segment(upstream):
    tools.azdo_get_build("../../other?x=", 9)
    assert upstream.requests[0].url.raw_path.startswith(
        b"/contoso/..%2F..%2Fother%3Fx%3D/_apis/build/builds/9"
    )


@pytest.mark.usefixtures("_writes_approved")
def test_timed_out_write_is_sent_once_and_reported_as_unknown():
    def respond(request):
        raise httpx.ReadTimeout("slow", request=request)

    fake = FakeServer(respond)
    with pytest.raises(WriteOutcomeUnknownError, match="may have been applied"):
        fake.client().request("PATCH", "_apis/wit/workitems/7", json=[])
    assert len(fake.requests) == 1


@pytest.mark.usefixtures("_writes_approved")
def test_throttled_write_is_not_repeated(monkeypatch):
    fake = FakeServer(lambda r: httpx.Response(429, headers={"Retry-After": "0"}))
    with pytest.raises(AzureDevOpsError):
        fake.client().request("PATCH", "_apis/wit/workitems/7", json=[])
    assert len(fake.requests) == 1


def test_throttled_read_waits_as_told_then_succeeds(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(
        "devops_utils.core.azure_devops.session.time.sleep", slept.append
    )
    fake = FakeServer(
        lambda r: (
            httpx.Response(429, headers={"Retry-After": "5"})
            if len(fake.requests) == 1
            else httpx.Response(200, json={"ok": True})
        )
    )
    assert fake.client().request("GET", "_apis/x") == {"ok": True}
    assert len(fake.requests) == 2
    assert slept and 4 < slept[0] <= 5


def test_long_throttle_stops_further_requests():
    fake = FakeServer(
        lambda r: httpx.Response(200, json={}, headers={"Retry-After": "600"})
    )
    client = fake.client()
    client.request("GET", "_apis/x")
    with pytest.raises(ThrottledError):
        client.request("GET", "_apis/x")
    assert len(fake.requests) == 1


def test_slow_read_is_not_repeated():
    def respond(request):
        raise httpx.ReadTimeout("slow", request=request)

    fake = FakeServer(respond)
    with pytest.raises(AzureDevOpsConnectionError):
        fake.client().request("GET", "_apis/x")
    assert len(fake.requests) == 1


@pytest.mark.parametrize("status", [200, 203, 302])
def test_sign_in_page_is_an_error_not_an_empty_result(status):
    fake = FakeServer(lambda r: httpx.Response(status, html="<html>Sign in</html>"))
    with pytest.raises(AzureDevOpsError, match="AZURE_DEVOPS_TOKEN"):
        fake.client().request("GET", "P/_apis/build/builds")


def test_oversized_response_is_cut_off(monkeypatch):
    monkeypatch.setattr("devops_utils.core.azure_devops.client.MAX_RESPONSE_BYTES", 10)
    fake = FakeServer(lambda r: httpx.Response(200, text="x" * 100))
    with pytest.raises(AzureDevOpsError, match="narrow the request"):
        fake.client().request("GET", "_apis/x")


def test_plan_description_shows_everything_that_will_change():
    described = describe_change(
        "azdo_apply_plan",
        {
            "plan": {
                "defaults": {"area_path": "P\\Team"},
                "items": [
                    {"id": 7, "description": "<p>new</p>", "comments": ["note"]},
                    {"id": 8, "title": "t", "tags": ["x"]},
                ],
            }
        },
    )
    for shown in ("<p>new</p>", "P\\\\Team", "note", "'tags' is not applied"):
        assert shown in described


def test_replacing_tags_warns_about_the_removal():
    arguments = {"work_item_id": 7, "tags": ["a"], "mode": "replace"}
    assert "removes every tag" in describe_change("azdo_set_work_item_tags", arguments)


def test_adding_tags_is_guarded_by_the_revision_read(upstream):
    arguments = WRITE_CALLS["azdo_set_work_item_tags"]
    with approved_writes(approval_for("azdo_set_work_item_tags", arguments)):
        tools.azdo_set_work_item_tags(**arguments)
    operations = json.loads(upstream.writes[0].content)
    assert operations[0] == {"op": "test", "path": "/rev", "value": 3}


def test_half_applied_plan_item_reports_the_id_it_created(monkeypatch):
    def respond(request):
        if request.method == "POST":
            return httpx.Response(200, json={"id": 55, "url": "u", "fields": {}})
        return httpx.Response(400, json={"message": "bad state"})

    fake = FakeServer(respond)
    monkeypatch.setattr(tools, "_azdo_client", fake.client)
    plan = {
        "project": "P",
        "items": [{"type": "Bug", "title": "t", "state": "Nope"}],
    }
    with approved_writes(approval_for("azdo_apply_plan", {"plan": plan})):
        (result,) = tools.azdo_apply_plan(plan)
    assert result["status"] == "failed"
    assert result["id"] == 55
    assert result["partially_applied"] is True
    assert "bad state" in result["error"]
