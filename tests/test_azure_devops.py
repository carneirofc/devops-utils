"""Tests for the Azure DevOps client and work-item helpers (mocked transport)."""

import base64
import json

import httpx
import pytest

from devops_utils.core.azure_devops import (
    AzureDevOpsClient,
    AzureDevOpsError,
    add_attachment,
    add_build_tags,
    add_link,
    code_search,
    comment_on_pull_request,
    create_work_item,
    find_repo_items,
    get_build,
    get_build_log,
    get_build_timeline,
    get_work_item,
    list_build_logs,
    list_builds,
    list_definitions,
    list_work_items,
    remove_link,
    search_work_items,
    set_tags,
    update_work_item,
)

ORG = "https://dev.azure.com/contoso"

pytestmark = pytest.mark.usefixtures("_writes_approved")


def _client(handler, **kwargs):
    return AzureDevOpsClient(
        org_url=ORG,
        token="tkn",
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def _record(store):
    """Return a MockTransport handler that records requests and echoes JSON."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode() if request.content else ""
        store.append(request)
        # Default: echo an empty work item shell.
        return httpx.Response(
            200, json={"id": 42, "fields": {}, "url": "u", "_body": body}
        )

    return handler


# --------------------------------------------------------------------------- #
# auth + config
# --------------------------------------------------------------------------- #
def test_bearer_auth_header():
    reqs: list[httpx.Request] = []
    create_work_item(_client(_record(reqs)), "Proj", "Task", "hi")
    assert reqs[0].headers["Authorization"] == "Bearer tkn"


def test_pat_auth_header_uses_basic():
    reqs: list[httpx.Request] = []
    create_work_item(_client(_record(reqs), auth_scheme="pat"), "Proj", "Task", "hi")
    expected = "Basic " + base64.b64encode(b":tkn").decode()
    assert reqs[0].headers["Authorization"] == expected


def test_from_env_requires_token(monkeypatch):
    monkeypatch.setenv("AZURE_DEVOPS_ORG_URL", ORG)
    monkeypatch.delenv("AZURE_DEVOPS_TOKEN", raising=False)
    with pytest.raises(ValueError, match="AZURE_DEVOPS_TOKEN"):
        AzureDevOpsClient.from_env()


def test_api_version_injected():
    reqs: list[httpx.Request] = []
    create_work_item(_client(_record(reqs), api_version="6.0"), "Proj", "Task", "hi")
    assert reqs[0].url.params["api-version"] == "6.0"


def test_non_2xx_raises():
    def handler(request):
        return httpx.Response(404, text="nope")

    with pytest.raises(AzureDevOpsError) as exc:
        create_work_item(_client(handler), "Proj", "Task", "hi")
    assert exc.value.status_code == 404


# --------------------------------------------------------------------------- #
# create / tags
# --------------------------------------------------------------------------- #
def test_create_sends_json_patch():
    reqs: list[httpx.Request] = []
    create_work_item(
        _client(_record(reqs)),
        "Proj",
        "Bug",
        "Title",
        description="desc",
        tags=["a", "b"],
    )
    req = reqs[0]
    assert req.method == "POST"
    assert req.url.path.endswith("/Proj/_apis/wit/workitems/$Bug")
    assert req.headers["Content-Type"] == "application/json-patch+json"
    ops = json.loads(req.content)
    paths = {op["path"]: op["value"] for op in ops}
    assert paths["/fields/System.Title"] == "Title"
    assert paths["/fields/System.Tags"] == "a; b"


def test_set_tags_add_merges_existing():
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"fields": {"System.Tags": "keep; old"}})
        return httpx.Response(200, json={"id": 1, "fields": {}})

    set_tags(_client(handler), 1, ["old", "new"], mode="add")
    patch = [c for c in calls if c.method == "PATCH"][0]
    value = json.loads(patch.content)[0]["value"]
    # existing preserved, duplicate 'old' not repeated, 'new' appended
    assert value == "keep; old; new"


# --------------------------------------------------------------------------- #
# update
# --------------------------------------------------------------------------- #
def test_update_sends_json_patch():
    reqs: list[httpx.Request] = []
    update_work_item(
        _client(_record(reqs)),
        42,
        state="Closed",
        assigned_to="dev@contoso.com",
        title="New title",
        description="<p>d</p>",
    )
    req = reqs[0]
    assert req.method == "PATCH"
    assert req.url.path.endswith("/_apis/wit/workitems/42")
    assert req.headers["Content-Type"] == "application/json-patch+json"
    paths = {op["path"]: op["value"] for op in json.loads(req.content)}
    assert paths == {
        "/fields/System.State": "Closed",
        "/fields/System.AssignedTo": "dev@contoso.com",
        "/fields/System.Title": "New title",
        "/fields/System.Description": "<p>d</p>",
    }


def test_update_single_field_only_patches_that_field():
    reqs: list[httpx.Request] = []
    update_work_item(_client(_record(reqs)), 42, state="Resolved")
    ops = json.loads(reqs[0].content)
    assert ops == [{"op": "add", "path": "/fields/System.State", "value": "Resolved"}]


def test_update_requires_at_least_one_field():
    with pytest.raises(ValueError, match="nothing to update"):
        update_work_item(_client(_record([])), 42)


# --------------------------------------------------------------------------- #
# links (references)
# --------------------------------------------------------------------------- #
def _repo_handler(store):
    def handler(request):
        store.append(request)
        if "git/repositories" in request.url.path:
            return httpx.Response(
                200, json={"id": "repo-guid", "project": {"id": "proj-guid"}}
            )
        return httpx.Response(200, json={"id": 7, "fields": {}})

    return handler


def test_add_commit_link_builds_vstfs_uri():
    reqs: list[httpx.Request] = []
    add_link(
        _client(_repo_handler(reqs)), 7, "commit", "abc123", project="Proj", repo="R"
    )
    patch = [r for r in reqs if r.method == "PATCH"][0]
    rel = json.loads(patch.content)[0]["value"]
    assert rel["rel"] == "ArtifactLink"
    assert rel["url"] == "vstfs:///Git/Commit/proj-guid%2Frepo-guid%2Fabc123"


def test_add_pull_request_link_uri():
    reqs: list[httpx.Request] = []
    add_link(
        _client(_repo_handler(reqs)), 7, "pull_request", "55", project="Proj", repo="R"
    )
    rel = json.loads([r for r in reqs if r.method == "PATCH"][0].content)[0]["value"]
    assert rel["url"] == "vstfs:///Git/PullRequestId/proj-guid%2Frepo-guid%2F55"


def test_add_branch_link_uri():
    reqs: list[httpx.Request] = []
    add_link(
        _client(_repo_handler(reqs)), 7, "branch", "main", project="Proj", repo="R"
    )
    rel = json.loads([r for r in reqs if r.method == "PATCH"][0].content)[0]["value"]
    assert rel["url"] == "vstfs:///Git/Ref/proj-guid%2Frepo-guid%2FGBmain"


def test_hyperlink_link():
    reqs: list[httpx.Request] = []
    add_link(_client(_record(reqs)), 7, "hyperlink", "https://x.test")
    rel = json.loads(reqs[0].content)[0]["value"]
    assert rel == {"rel": "Hyperlink", "url": "https://x.test"}


def test_work_item_link_uses_related():
    reqs: list[httpx.Request] = []
    add_link(_client(_record(reqs)), 7, "work_item", "99")
    rel = json.loads(reqs[0].content)[0]["value"]
    assert rel["rel"] == "System.LinkTypes.Related"
    assert rel["url"].endswith("/_apis/wit/workItems/99")


@pytest.mark.parametrize(
    ("kind", "relation"),
    [
        ("parent", "System.LinkTypes.Hierarchy-Reverse"),
        ("child", "System.LinkTypes.Hierarchy-Forward"),
        ("predecessor", "System.LinkTypes.Dependency-Reverse"),
        ("successor", "System.LinkTypes.Dependency-Forward"),
    ],
)
def test_hierarchy_and_dependency_link_relations(kind, relation):
    reqs: list[httpx.Request] = []
    add_link(_client(_record(reqs)), 7, kind, "99")
    rel = json.loads(reqs[0].content)[0]["value"]
    assert rel["rel"] == relation
    assert rel["url"].endswith("/_apis/wit/workItems/99")


def test_add_build_link_uri_needs_no_repo():
    reqs: list[httpx.Request] = []
    add_link(_client(_record(reqs)), 7, "build", "1234")
    assert len(reqs) == 1  # no repo-resolution GET
    rel = json.loads(reqs[0].content)[0]["value"]
    assert rel["rel"] == "ArtifactLink"
    assert rel["url"] == "vstfs:///Build/Build/1234"
    assert rel["attributes"]["name"] == "Build"


def test_commit_link_requires_project_and_repo():
    with pytest.raises(ValueError, match="requires both"):
        add_link(_client(_record([])), 7, "commit", "abc")


def test_invalid_link_kind():
    with pytest.raises(ValueError, match="kind must be one of"):
        add_link(_client(_record([])), 7, "bogus", "x")


# --------------------------------------------------------------------------- #
# attachments (2-step)
# --------------------------------------------------------------------------- #
def test_add_attachment_two_step(tmp_path):
    f = tmp_path / "log.txt"
    f.write_bytes(b"hello")
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        if request.url.path.endswith("/_apis/wit/attachments"):
            return httpx.Response(201, json={"id": "att", "url": "https://att.test/1"})
        return httpx.Response(200, json={"id": 7, "fields": {}})

    add_attachment(_client(handler), 7, str(f), comment="see log")

    upload = calls[0]
    assert upload.method == "POST"
    assert upload.url.params["fileName"] == "log.txt"
    assert upload.content == b"hello"

    patch = calls[1]
    rel = json.loads(patch.content)[0]["value"]
    assert rel["rel"] == "AttachedFile"
    assert rel["url"] == "https://att.test/1"
    assert rel["attributes"]["comment"] == "see log"


# --------------------------------------------------------------------------- #
# search (WIQL)
# --------------------------------------------------------------------------- #
def test_search_uses_wiql_contains():
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        if request.url.path.endswith("/_apis/wit/wiql"):
            return httpx.Response(200, json={"workItems": [{"id": 3}]})
        return httpx.Response(
            200,
            json={"value": [{"id": 3, "fields": {"System.Title": "found"}}]},
        )

    results = search_work_items(_client(handler), "Proj", "needle", types=["Bug"])
    wiql = json.loads(calls[0].content)["query"]
    assert "CONTAINS 'needle'" in wiql
    assert "[System.WorkItemType] IN ('Bug')" in wiql
    assert results == [
        {
            "id": 3,
            "type": None,
            "title": "found",
            "state": None,
            "assigned_to": None,
            "tags": None,
            "area_path": None,
            "iteration_path": None,
            "url": None,
        }
    ]


def test_wiql_escapes_single_quotes():
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"workItems": []})

    search_work_items(_client(handler), "Proj", "O'Brien")
    wiql = json.loads(calls[0].content)["query"]
    assert "O''Brien" in wiql


# --------------------------------------------------------------------------- #
# parent at creation / relation reads / unlink
# --------------------------------------------------------------------------- #
def test_create_with_parent_adds_hierarchy_relation():
    reqs: list[httpx.Request] = []
    create_work_item(_client(_record(reqs)), "Proj", "Task", "T", parent=12)
    ops = json.loads(reqs[0].content)
    rel_ops = [op for op in ops if op["path"] == "/relations/-"]
    assert len(rel_ops) == 1
    rel = rel_ops[0]["value"]
    assert rel["rel"] == "System.LinkTypes.Hierarchy-Reverse"
    assert rel["url"].endswith("/_apis/wit/workItems/12")


def test_create_without_parent_has_no_relation_op():
    reqs: list[httpx.Request] = []
    create_work_item(_client(_record(reqs)), "Proj", "Task", "T")
    assert all(op["path"] != "/relations/-" for op in json.loads(reqs[0].content))


def test_get_with_relations_expands_and_trims():
    reqs: list[httpx.Request] = []

    def handler(request):
        reqs.append(request)
        return httpx.Response(
            200,
            json={
                "id": 7,
                "fields": {},
                "url": "u",
                "relations": [
                    {
                        "rel": "System.LinkTypes.Hierarchy-Reverse",
                        "url": f"{ORG}/_apis/wit/workItems/3",
                    },
                    {
                        "rel": "System.LinkTypes.Hierarchy-Forward",
                        "url": f"{ORG}/_apis/wit/workItems/9",
                    },
                    {
                        "rel": "Hyperlink",
                        "url": "https://x.test",
                        "attributes": {"comment": "c"},
                    },
                    {
                        "rel": "AttachedFile",
                        "url": "https://att.test/1",
                        "attributes": {"name": "log.txt"},
                    },
                    {"rel": "ArtifactLink", "url": "vstfs:///Git/Commit/p%2Fr%2Fabc"},
                    {"rel": "ArtifactLink", "url": "vstfs:///Build/Build/1234"},
                    {"rel": "Weird.Custom", "url": "https://y.test"},
                ],
            },
        )

    item = get_work_item(_client(handler), 7, relations=True)
    assert reqs[0].url.params["$expand"] == "relations"
    assert [(r["kind"], r["target"]) for r in item["relations"]] == [
        ("parent", 3),
        ("child", 9),
        ("hyperlink", "https://x.test"),
        ("attachment", "https://att.test/1"),
        ("commit", "vstfs:///Git/Commit/p%2Fr%2Fabc"),
        ("build", "vstfs:///Build/Build/1234"),
        ("Weird.Custom", "https://y.test"),
    ]
    assert item["relations"][2]["comment"] == "c"
    assert item["relations"][3]["name"] == "log.txt"


def test_get_without_relations_omits_key_and_expand():
    reqs: list[httpx.Request] = []
    item = get_work_item(_client(_record(reqs)), 7)
    assert "relations" not in item
    assert "$expand" not in reqs[0].url.params


_FULL_FIELDS = {
    "System.WorkItemType": "Bug",
    "System.Title": "ação",
    "System.Description": "<p>descrição</p>",
    "Microsoft.VSTS.Scheduling.DueDate": "2026-08-01T00:00:00Z",
    "Custom.RiskLevel": "High",
}


def _full_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"id": 7, "url": "u", "fields": _FULL_FIELDS})


def test_get_full_returns_raw_fields_alongside_trimmed_keys():
    item = get_work_item(_client(_full_handler), 7, full=True)
    assert item["fields"] == _FULL_FIELDS
    # The trimmed shape is untouched — existing callers keep working.
    assert item["title"] == "ação"
    assert item["type"] == "Bug"


def test_get_without_full_omits_fields_key():
    assert "fields" not in get_work_item(_client(_full_handler), 7)


def test_get_full_composes_with_relations():
    reqs: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        reqs.append(request)
        return httpx.Response(
            200,
            json={
                "id": 7,
                "fields": _FULL_FIELDS,
                "relations": [
                    {
                        "rel": "System.LinkTypes.Hierarchy-Reverse",
                        "url": f"{ORG}/_apis/wit/workItems/3",
                    }
                ],
            },
        )

    item = get_work_item(_client(handler), 7, relations=True, full=True)
    assert reqs[0].url.params["$expand"] == "relations"
    # No mutually exclusive ``fields=`` selector is sent — both come from the
    # same response body.
    assert "fields" not in reqs[0].url.params
    assert item["fields"]["Custom.RiskLevel"] == "High"
    assert item["relations"][0]["target"] == 3


def test_remove_parent_link_by_index_with_test_guard():
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "id": 7,
                    "fields": {},
                    "relations": [
                        {"rel": "AttachedFile", "url": "https://att.test/1"},
                        {
                            "rel": "System.LinkTypes.Hierarchy-Reverse",
                            "url": f"{ORG}/_apis/wit/workItems/3",
                        },
                    ],
                },
            )
        return httpx.Response(200, json={"id": 7, "fields": {}})

    remove_link(_client(handler), 7, "parent", "3")
    patch = [c for c in calls if c.method == "PATCH"][0]
    ops = json.loads(patch.content)
    assert ops == [
        {
            "op": "test",
            "path": "/relations/1/url",
            "value": f"{ORG}/_apis/wit/workItems/3",
        },
        {"op": "remove", "path": "/relations/1"},
    ]


def test_remove_link_missing_relation_raises():
    def handler(request):
        return httpx.Response(200, json={"id": 7, "fields": {}, "relations": []})

    with pytest.raises(ValueError, match="no 'parent' relation"):
        remove_link(_client(handler), 7, "parent", "3")


def test_remove_commit_link_resolves_repo():
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        if "git/repositories" in request.url.path:
            return httpx.Response(
                200, json={"id": "repo-guid", "project": {"id": "proj-guid"}}
            )
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "id": 7,
                    "fields": {},
                    "relations": [
                        {
                            "rel": "ArtifactLink",
                            "url": "vstfs:///Git/Commit/proj-guid%2Frepo-guid%2Fabc123",
                        }
                    ],
                },
            )
        return httpx.Response(200, json={"id": 7, "fields": {}})

    remove_link(_client(handler), 7, "commit", "abc123", project="Proj", repo="R")
    patch = [c for c in calls if c.method == "PATCH"][0]
    ops = json.loads(patch.content)
    assert ops[1] == {"op": "remove", "path": "/relations/0"}


def test_remove_build_link():
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "id": 7,
                    "fields": {},
                    "relations": [
                        {"rel": "ArtifactLink", "url": "vstfs:///Build/Build/1234"}
                    ],
                },
            )
        return httpx.Response(200, json={"id": 7, "fields": {}})

    remove_link(_client(handler), 7, "build", "1234")
    patch = [c for c in calls if c.method == "PATCH"][0]
    assert json.loads(patch.content)[1] == {"op": "remove", "path": "/relations/0"}


# --------------------------------------------------------------------------- #
# builds
# --------------------------------------------------------------------------- #
RAW_BUILD = {
    "id": 1234,
    "buildNumber": "20260720.1",
    "definition": {"id": 12, "name": "CI"},
    "status": "completed",
    "result": "succeeded",
    "sourceBranch": "refs/heads/main",
    "requestedFor": {"displayName": "Dev"},
    "queueTime": "2026-07-20T10:00:00Z",
    "finishTime": "2026-07-20T10:05:00Z",
    "_links": {"web": {"href": "https://b.test/1234"}},
}

TRIMMED_BUILD = {
    "id": 1234,
    "number": "20260720.1",
    "definition": "CI",
    "status": "completed",
    "result": "succeeded",
    "branch": "refs/heads/main",
    "requested_for": "Dev",
    "queue_time": "2026-07-20T10:00:00Z",
    "finish_time": "2026-07-20T10:05:00Z",
    "web_url": "https://b.test/1234",
}


def test_list_builds_params_and_trim():
    reqs: list[httpx.Request] = []

    def handler(request):
        reqs.append(request)
        return httpx.Response(200, json={"count": 1, "value": [RAW_BUILD]})

    builds = list_builds(
        _client(handler),
        "Proj",
        definitions=[12, 13],
        branch="main",
        statuses=["completed"],
        results=["succeeded", "failed"],
        top=5,
    )
    req = reqs[0]
    assert req.url.path.endswith("/Proj/_apis/build/builds")
    assert req.url.params["$top"] == "5"
    assert req.url.params["definitions"] == "12,13"
    assert req.url.params["branchName"] == "refs/heads/main"
    assert req.url.params["statusFilter"] == "completed"
    assert req.url.params["resultFilter"] == "succeeded,failed"
    assert builds == [TRIMMED_BUILD]


def test_list_builds_keeps_full_refs():
    reqs: list[httpx.Request] = []

    def handler(request):
        reqs.append(request)
        return httpx.Response(200, json={"count": 0, "value": []})

    list_builds(_client(handler), "Proj", branch="refs/tags/v1")
    assert reqs[0].url.params["branchName"] == "refs/tags/v1"


def test_get_build_path_and_trim():
    reqs: list[httpx.Request] = []

    def handler(request):
        reqs.append(request)
        return httpx.Response(200, json=RAW_BUILD)

    build = get_build(_client(handler), "Proj", 1234)
    assert reqs[0].url.path.endswith("/Proj/_apis/build/builds/1234")
    assert build == TRIMMED_BUILD


def test_add_build_tags_posts_raw_list():
    reqs: list[httpx.Request] = []

    def handler(request):
        reqs.append(request)
        return httpx.Response(200, json={"count": 2, "value": ["ok", "release"]})

    tags = add_build_tags(_client(handler), "Proj", 1234, ["ok", "release"])
    req = reqs[0]
    assert req.method == "POST"
    assert req.url.path.endswith("/Proj/_apis/build/builds/1234/tags")
    assert json.loads(req.content) == ["ok", "release"]
    assert tags == ["ok", "release"]


def test_add_build_tags_requires_tags():
    with pytest.raises(ValueError, match="tags must not be empty"):
        add_build_tags(_client(_record([])), "Proj", 1234, [])


# --------------------------------------------------------------------------- #
# pull-request comments
# --------------------------------------------------------------------------- #
def test_pr_comment_creates_active_thread():
    reqs: list[httpx.Request] = []

    def handler(request):
        reqs.append(request)
        return httpx.Response(
            200, json={"id": 147, "status": "active", "comments": [{"id": 1}]}
        )

    result = comment_on_pull_request(_client(handler), "Proj", "R", 22, "LGTM")
    req = reqs[0]
    assert req.method == "POST"
    assert req.url.path.endswith(
        "/Proj/_apis/git/repositories/R/pullRequests/22/threads"
    )
    body = json.loads(req.content)
    assert body["status"] == 1
    assert body["comments"] == [
        {"parentCommentId": 0, "content": "LGTM", "commentType": 1}
    ]
    assert result == {"thread_id": 147, "comment_id": 1, "status": "active"}


def test_pr_comment_replies_to_existing_thread():
    reqs: list[httpx.Request] = []

    def handler(request):
        reqs.append(request)
        return httpx.Response(200, json={"id": 2, "content": "reply"})

    result = comment_on_pull_request(
        _client(handler), "Proj", "R", 22, "reply", thread_id=147
    )
    req = reqs[0]
    assert req.url.path.endswith("/pullRequests/22/threads/147/comments")
    assert json.loads(req.content) == {
        "parentCommentId": 0,
        "content": "reply",
        "commentType": 1,
    }
    assert result == {"thread_id": 147, "comment_id": 2, "status": None}


def test_list_work_items_stay_trimmed():
    """``full`` must never leak into batch responses — one item's worth of raw
    fields is useful, fifty descriptions per ``list`` call is a token disaster.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/wiql"):
            return httpx.Response(200, json={"workItems": [{"id": 7}]})
        return httpx.Response(
            200, json={"value": [{"id": 7, "url": "u", "fields": _FULL_FIELDS}]}
        )

    items = list_work_items(_client(handler), "Proj")
    assert set(items[0]) == {
        "id",
        "type",
        "title",
        "state",
        "assigned_to",
        "tags",
        "area_path",
        "iteration_path",
        "url",
    }


# --------------------------------------------------------------------------- #
# work-item research filters (tags / @Me)
# --------------------------------------------------------------------------- #
def test_list_work_items_tags_and_me_macro():
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"workItems": []})

    list_work_items(
        _client(handler), "Proj", assigned_to="@Me", tags=["backend", "urgent"]
    )
    wiql = json.loads(calls[0].content)["query"]
    assert "[System.AssignedTo] = @Me" in wiql
    assert "'@Me'" not in wiql  # the macro must stay unquoted
    assert "[System.Tags] CONTAINS 'backend'" in wiql
    assert "[System.Tags] CONTAINS 'urgent'" in wiql


def test_list_work_items_me_macro_case_insensitive():
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"workItems": []})

    list_work_items(_client(handler), "Proj", assigned_to="@me")
    wiql = json.loads(calls[0].content)["query"]
    assert "[System.AssignedTo] = @Me" in wiql


def test_list_work_items_literal_assignee_stays_quoted():
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"workItems": []})

    list_work_items(_client(handler), "Proj", assigned_to="dev@contoso.com")
    wiql = json.loads(calls[0].content)["query"]
    assert "[System.AssignedTo] = 'dev@contoso.com'" in wiql


def test_search_work_items_supports_assignee_and_tags():
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"workItems": []})

    search_work_items(
        _client(handler), "Proj", "needle", assigned_to="@Me", tags=["a'b"]
    )
    wiql = json.loads(calls[0].content)["query"]
    assert "[System.AssignedTo] = @Me" in wiql
    assert "[System.Tags] CONTAINS 'a''b'" in wiql


def test_list_work_items_filters_by_parent():
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"workItems": []})

    list_work_items(_client(handler), "Proj", parent=1400)
    wiql = json.loads(calls[0].content)["query"]
    assert "[System.Parent] = 1400" in wiql


def test_search_work_items_filters_by_parent():
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"workItems": []})

    search_work_items(_client(handler), "Proj", "needle", parent=1400)
    wiql = json.loads(calls[0].content)["query"]
    assert "[System.Parent] = 1400" in wiql


def test_list_work_items_filters_by_area_and_iteration_path():
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"workItems": []})

    list_work_items(
        _client(handler),
        "Proj",
        area_path="Proj\\Team A",
        iteration_path="Proj\\Sprint 3",
    )
    wiql = json.loads(calls[0].content)["query"]
    assert "[System.AreaPath] UNDER 'Proj\\Team A'" in wiql
    assert "[System.IterationPath] UNDER 'Proj\\Sprint 3'" in wiql


def test_search_work_items_filters_by_area_and_iteration_path():
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"workItems": []})

    search_work_items(
        _client(handler),
        "Proj",
        "needle",
        area_path="Proj\\Team A",
        iteration_path="Proj\\Sprint 3",
    )
    wiql = json.loads(calls[0].content)["query"]
    assert "[System.AreaPath] UNDER 'Proj\\Team A'" in wiql
    assert "[System.IterationPath] UNDER 'Proj\\Sprint 3'" in wiql


# --------------------------------------------------------------------------- #
# create / update: area/iteration path + custom fields
# --------------------------------------------------------------------------- #
def test_create_work_item_sets_custom_fields():
    reqs: list[httpx.Request] = []

    def handler(request):
        reqs.append(request)
        return httpx.Response(200, json={"id": 1, "fields": {}, "url": "u"})

    create_work_item(
        _client(handler),
        "Proj",
        "Bug",
        "Title",
        area_path="Proj\\Team A",
        iteration_path="Proj\\Sprint 3",
        fields={"Custom.RiskLevel": "High"},
    )
    ops = json.loads(reqs[0].content)
    assert {
        "op": "add",
        "path": "/fields/System.AreaPath",
        "value": "Proj\\Team A",
    } in ops
    assert {
        "op": "add",
        "path": "/fields/System.IterationPath",
        "value": "Proj\\Sprint 3",
    } in ops
    assert {
        "op": "add",
        "path": "/fields/Custom.RiskLevel",
        "value": "High",
    } in ops


def test_update_work_item_sets_area_iteration_and_custom_fields():
    reqs: list[httpx.Request] = []

    def handler(request):
        reqs.append(request)
        return httpx.Response(200, json={"id": 1, "fields": {}, "url": "u"})

    update_work_item(
        _client(handler),
        1,
        area_path="Proj\\Team B",
        iteration_path="Proj\\Sprint 4",
        fields={"Custom.RiskLevel": "Low"},
    )
    ops = json.loads(reqs[0].content)
    assert {
        "op": "add",
        "path": "/fields/System.AreaPath",
        "value": "Proj\\Team B",
    } in ops
    assert {
        "op": "add",
        "path": "/fields/System.IterationPath",
        "value": "Proj\\Sprint 4",
    } in ops
    assert {"op": "add", "path": "/fields/Custom.RiskLevel", "value": "Low"} in ops


# --------------------------------------------------------------------------- #
# build definitions / timeline / logs
# --------------------------------------------------------------------------- #
def test_list_definitions_params_and_trim():
    reqs: list[httpx.Request] = []

    def handler(request):
        reqs.append(request)
        return httpx.Response(
            200,
            json={
                "value": [
                    {
                        "id": 7,
                        "name": "CI",
                        "path": "\\",
                        "type": "build",
                        "queueStatus": "enabled",
                        "_links": {"web": {"href": "http://w"}},
                    }
                ]
            },
        )

    result = list_definitions(_client(handler), "Proj", name="CI*", top=5)
    req = reqs[0]
    assert req.url.path.endswith("/Proj/_apis/build/definitions")
    assert req.url.params["name"] == "CI*"
    assert req.url.params["$top"] == "5"
    assert result == [
        {
            "id": 7,
            "name": "CI",
            "path": "\\",
            "type": "build",
            "queue_status": "enabled",
            "web_url": "http://w",
        }
    ]


def test_get_build_timeline_sorts_and_trims():
    def handler(request):
        assert request.url.path.endswith("/Proj/_apis/build/builds/9/timeline")
        return httpx.Response(
            200,
            json={
                "records": [
                    {
                        "id": "b",
                        "order": 2,
                        "type": "Task",
                        "name": "Test",
                        "state": "completed",
                        "result": "failed",
                        "log": {"id": 12},
                        "issues": [{"type": "error", "message": "boom", "data": {}}],
                    },
                    {
                        "id": "a",
                        "order": 1,
                        "type": "Stage",
                        "name": "Build",
                        "state": "completed",
                        "result": "succeeded",
                    },
                ]
            },
        )

    records = get_build_timeline(_client(handler), "Proj", 9)
    assert [rec["id"] for rec in records] == ["a", "b"]
    failed = records[1]
    assert failed["log_id"] == 12
    assert failed["issues"] == [{"type": "error", "message": "boom"}]
    assert "_order" not in failed


def test_list_build_logs_trims():
    def handler(request):
        assert request.url.path.endswith("/Proj/_apis/build/builds/9/logs")
        return httpx.Response(
            200, json={"value": [{"id": 1, "lineCount": 250, "type": "Container"}]}
        )

    assert list_build_logs(_client(handler), "Proj", 9) == [
        {"id": 1, "line_count": 250}
    ]


def test_get_build_log_line_range_and_text():
    reqs: list[httpx.Request] = []

    def handler(request):
        reqs.append(request)
        return httpx.Response(
            200, text="line1\nline2", headers={"Content-Type": "text/plain"}
        )

    content = get_build_log(
        _client(handler), "Proj", 9, 12, start_line=50, end_line=250
    )
    req = reqs[0]
    assert req.url.path.endswith("/Proj/_apis/build/builds/9/logs/12")
    assert req.url.params["startLine"] == "50"
    assert req.url.params["endLine"] == "250"
    assert content == "line1\nline2"


def test_get_build_log_json_value_fallback():
    def handler(request):
        return httpx.Response(200, json={"count": 2, "value": ["l1", "l2"]})

    assert get_build_log(_client(handler), "Proj", 9, 12) == "l1\nl2"


# --------------------------------------------------------------------------- #
# repo search tiers
# --------------------------------------------------------------------------- #
def test_list_repositories_name_filter():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "value": [
                    {"id": "1", "name": "web-api", "project": {"name": "P"}},
                    {"id": "2", "name": "infra", "project": {"name": "P"}},
                ]
            },
        )

    from devops_utils.core.azure_devops import list_repositories

    names = [
        r["name"] for r in list_repositories(_client(handler), "P", name_filter="API")
    ]
    assert names == ["web-api"]


def test_find_repo_items_glob_and_top():
    reqs: list[httpx.Request] = []

    def handler(request):
        reqs.append(request)
        return httpx.Response(
            200,
            json={
                "value": [
                    {"path": "/", "isFolder": True},
                    {"path": "/azure-pipelines.yml", "size": 10, "commitId": "c1"},
                    {"path": "/src/deep/config.yml", "size": 20, "commitId": "c2"},
                    {"path": "/README.md", "size": 30, "commitId": "c3"},
                ]
            },
        )

    matches = find_repo_items(
        _client(handler), "Proj", "R", path_pattern="*.yml", branch="dev"
    )
    req = reqs[0]
    assert req.url.path.endswith("/Proj/_apis/git/repositories/R/items")
    assert req.url.params["recursionLevel"] == "Full"
    assert req.url.params["versionDescriptor.version"] == "dev"
    # basename match lets *.yml find nested files too
    assert [m["path"] for m in matches] == [
        "azure-pipelines.yml",
        "src/deep/config.yml",
    ]

    top1 = find_repo_items(_client(handler), "Proj", "R", path_pattern="*.yml", top=1)
    assert len(top1) == 1


def test_code_search_cloud_uses_almsearch_host():
    reqs: list[httpx.Request] = []

    def handler(request):
        reqs.append(request)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "path": "/src/app.py",
                        "repository": {"name": "R"},
                        "project": {"name": "Proj"},
                        "matches": {"content": [{"charOffset": 1}, {"charOffset": 9}]},
                    }
                ]
            },
        )

    results = code_search(_client(handler), "Proj", "needle", repo="R", top=5)
    req = reqs[0]
    assert req.url.host == "almsearch.dev.azure.com"
    assert req.url.path.endswith("/Proj/_apis/search/codesearchresults")
    body = json.loads(req.content)
    assert body["searchText"] == "needle"
    assert body["$top"] == 5
    assert body["filters"] == {"Project": ["Proj"], "Repository": ["R"]}
    assert results == [
        {"path": "src/app.py", "repo": "R", "project": "Proj", "matches": 2}
    ]


def test_code_search_onprem_keeps_collection_url():
    reqs: list[httpx.Request] = []

    def handler(request):
        reqs.append(request)
        return httpx.Response(200, json={"results": []})

    client = AzureDevOpsClient(
        org_url="https://tfs.corp.local/tfs/DefaultCollection",
        token="tkn",
        transport=httpx.MockTransport(handler),
    )
    code_search(client, "Proj", "x")
    assert reqs[0].url.host == "tfs.corp.local"
    assert "/tfs/DefaultCollection/" in str(reqs[0].url)


def test_code_search_404_explains_missing_extension():
    def handler(request):
        return httpx.Response(404, text="nope")

    with pytest.raises(AzureDevOpsError, match="Search extension"):
        code_search(_client(handler), "Proj", "x")
