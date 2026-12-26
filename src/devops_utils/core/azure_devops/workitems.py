"""Work-item operations against the Azure DevOps REST API.

All functions are pure in the sense that they take an explicit
:class:`AzureDevOpsClient`; nothing here reads global state or machine creds.

Design notes for cross-compat (cloud + on-prem Server):

- Comments use the ``System.History`` field patch, which every server supports,
  rather than the preview-only ``/comments`` endpoint.
- Search uses WIQL ``CONTAINS`` rather than the Search extension (a separate host
  that is not always present on-prem).
"""

from __future__ import annotations

import os
from functools import partial
from typing import Any

from devops_utils.core.azure_devops.client import AzureDevOpsClient, segment
from devops_utils.core.azure_devops.repos import resolve_repo

JSON_PATCH = "application/json-patch+json"
MAX_IDS_PER_REQUEST = 200
MAX_QUERY_RESULTS = 20_000
SUMMARY_FIELDS = (
    "System.WorkItemType",
    "System.Title",
    "System.State",
    "System.AssignedTo",
    "System.Tags",
    "System.AreaPath",
    "System.IterationPath",
)

# Reference kinds accepted by :func:`add_link`.
LINK_KINDS = (
    "commit",
    "pull_request",
    "branch",
    "build",
    "work_item",
    "parent",
    "child",
    "predecessor",
    "successor",
    "hyperlink",
)

# Work-item-to-work-item relation names, keyed by link kind.
WORK_ITEM_RELATIONS = {
    "work_item": "System.LinkTypes.Related",
    "parent": "System.LinkTypes.Hierarchy-Reverse",
    "child": "System.LinkTypes.Hierarchy-Forward",
    "predecessor": "System.LinkTypes.Dependency-Reverse",
    "successor": "System.LinkTypes.Dependency-Forward",
}

# Inverse of WORK_ITEM_RELATIONS, for turning raw relations back into kinds.
_RELATION_KINDS = {rel: kind for kind, rel in WORK_ITEM_RELATIONS.items()}

# vstfs URL prefixes identifying the artifact behind an ArtifactLink.
_ARTIFACT_KINDS = {
    "vstfs:///Git/Commit/": "commit",
    "vstfs:///Git/PullRequestId/": "pull_request",
    "vstfs:///Git/Ref/": "branch",
    "vstfs:///Build/Build/": "build",
}


def _trim(item: dict[str, Any]) -> dict[str, Any]:
    """Shrink a raw work item to the fields agents care about."""
    fields = item.get("fields", {}) if isinstance(item, dict) else {}
    return {
        "id": item.get("id"),
        "type": fields.get("System.WorkItemType"),
        "title": fields.get("System.Title"),
        "state": fields.get("System.State"),
        "assigned_to": (fields.get("System.AssignedTo") or {}).get("displayName")
        if isinstance(fields.get("System.AssignedTo"), dict)
        else fields.get("System.AssignedTo"),
        "tags": fields.get("System.Tags"),
        "area_path": fields.get("System.AreaPath"),
        "iteration_path": fields.get("System.IterationPath"),
        "url": item.get("url"),
    }


def create_work_item(
    client: AzureDevOpsClient,
    project: str,
    work_item_type: str,
    title: str,
    *,
    description: str | None = None,
    tags: list[str] | None = None,
    area_path: str | None = None,
    iteration_path: str | None = None,
    assigned_to: str | None = None,
    parent: int | None = None,
    fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a work item and return the trimmed result.

    Args:
        project: Team project name or id.
        work_item_type: e.g. ``Bug``, ``Task``, ``User Story``.
        title: Work-item title (``System.Title``).
        description: Optional ``System.Description`` (HTML).
        tags: Optional list of tags.
        area_path / iteration_path: Optional classification nodes.
        assigned_to: Optional identity (email or display name).
        parent: Optional parent work-item id; links the new item under it.
        fields: Optional extra/custom fields as ``{reference_name: value}``,
            e.g. ``{"Custom.RiskLevel": "High"}``. Reference names are process
            or org specific; use the field's reference name, not its display
            label. Applied after the named args above, so a key here overrides
            e.g. ``area_path`` if it targets ``System.AreaPath``.
    """
    ops: list[dict[str, Any]] = [_add("/fields/System.Title", title)]
    if description:
        ops.append(_add("/fields/System.Description", description))
    if tags:
        ops.append(_add("/fields/System.Tags", "; ".join(tags)))
    if area_path:
        ops.append(_add("/fields/System.AreaPath", area_path))
    if iteration_path:
        ops.append(_add("/fields/System.IterationPath", iteration_path))
    if assigned_to:
        ops.append(_add("/fields/System.AssignedTo", assigned_to))
    if parent is not None:
        rel, url, _ = _build_relation(client, "parent", str(parent), None, None)
        ops.append(_add("/relations/-", {"rel": rel, "url": url}))
    for name, value in (fields or {}).items():
        ops.append(_add(f"/fields/{name}", value))

    data = client.request(
        "POST",
        f"{segment(project)}/_apis/wit/workitems/${segment(work_item_type)}",
        json=ops,
        content_type=JSON_PATCH,
    )
    return _trim(data)


def get_work_item(
    client: AzureDevOpsClient,
    work_item_id: int,
    *,
    relations: bool = False,
    full: bool = False,
) -> dict[str, Any]:
    """Fetch a single work item (trimmed).

    Args:
        relations: When true, include the item's relations (parent/child links,
            related work items, hyperlinks, attachments, artifact links) as a
            ``relations`` list of ``{kind, target, ...}`` dicts.
        full: When true, add the item's complete raw ``fields`` mapping (keyed by
            field reference name) plus its ``rev``. The trimmed keys stay put;
            this is the only way to read a description, a scheduling date, or a
            ``Custom.*`` field that :func:`_trim` drops, and ``rev`` is what a
            caller needs for a concurrency-safe follow-up patch.

            The whole response body already carries these — no extra request and
            no REST ``fields=`` selector, which matters because ``fields=`` and
            ``$expand`` are mutually exclusive server-side (undocumented; it
            surfaces only as a runtime 400). Reading the default body instead
            keeps ``full`` and ``relations`` freely composable.
    """
    params = {"$expand": "relations"} if relations else None
    data = client.request("GET", f"_apis/wit/workitems/{work_item_id}", params=params)
    trimmed = _trim(data)
    if relations:
        raw = data.get("relations") or [] if isinstance(data, dict) else []
        trimmed["relations"] = [_trim_relation(rel) for rel in raw]
    if full:
        raw_fields = (data.get("fields") or {}) if isinstance(data, dict) else {}
        trimmed["rev"] = data.get("rev") if isinstance(data, dict) else None
        trimmed["fields"] = raw_fields
    return trimmed


def add_comment(
    client: AzureDevOpsClient, work_item_id: int, text: str
) -> dict[str, Any]:
    """Add a comment to a work item via the ``System.History`` field."""
    ops = [_add("/fields/System.History", text)]
    data = client.request(
        "PATCH",
        f"_apis/wit/workitems/{work_item_id}",
        json=ops,
        content_type=JSON_PATCH,
    )
    return _trim(data)


def set_tags(
    client: AzureDevOpsClient,
    work_item_id: int,
    tags: list[str],
    mode: str = "add",
) -> dict[str, Any]:
    """Set work-item tags.

    Args:
        tags: Tags to apply.
        mode: ``"add"`` merges with existing tags; ``"replace"`` overwrites.

    A merge is applied only if the item is still at the revision the tags were
    read from, so a tag someone else adds in between is never dropped; the
    server rejects the patch instead.
    """
    if mode not in ("add", "replace"):
        raise ValueError(f"mode must be 'add' or 'replace', got {mode!r}")

    final = list(tags)
    ops: list[dict[str, Any]] = []
    if mode == "add":
        current = client.request("GET", f"_apis/wit/workitems/{work_item_id}")
        existing_raw = (current.get("fields", {}) or {}).get("System.Tags", "")
        existing = [t.strip() for t in existing_raw.split(";") if t.strip()]
        seen = {t.lower() for t in existing}
        final = existing + [t for t in tags if t.lower() not in seen]
        if current.get("rev") is not None:
            ops.append({"op": "test", "path": "/rev", "value": current["rev"]})

    ops.append(_add("/fields/System.Tags", "; ".join(final)))
    data = client.request(
        "PATCH",
        f"_apis/wit/workitems/{work_item_id}",
        json=ops,
        content_type=JSON_PATCH,
    )
    return _trim(data)


def update_work_item(
    client: AzureDevOpsClient,
    work_item_id: int,
    *,
    state: str | None = None,
    assigned_to: str | None = None,
    title: str | None = None,
    description: str | None = None,
    area_path: str | None = None,
    iteration_path: str | None = None,
    fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Update mutable fields of an existing work item.

    Args:
        state: New ``System.State`` (process-template-specific, e.g. ``Closed``,
            ``Done``, ``Resolved``).
        assigned_to: New assignee identity (email or display name).
        title: New ``System.Title``.
        description: New ``System.Description`` (HTML).
        area_path: New ``System.AreaPath`` (e.g. ``Project\\Team``), used to
            move the item between Azure Boards areas.
        iteration_path: New ``System.IterationPath`` (e.g.
            ``Project\\Sprint 3``), used to move the item between sprints.
        fields: Optional extra/custom fields as ``{reference_name: value}``,
            e.g. ``{"Custom.RiskLevel": "High"}``. Reference names are process
            or org specific; use the field's reference name, not its display
            label. Applied after the named args above, so a key here overrides
            e.g. ``state`` if it targets ``System.State``.

    Raises:
        ValueError: If no field to update was given.
    """
    ops: list[dict[str, Any]] = []
    if state is not None:
        ops.append(_add("/fields/System.State", state))
    if assigned_to is not None:
        ops.append(_add("/fields/System.AssignedTo", assigned_to))
    if title is not None:
        ops.append(_add("/fields/System.Title", title))
    if description is not None:
        ops.append(_add("/fields/System.Description", description))
    if area_path is not None:
        ops.append(_add("/fields/System.AreaPath", area_path))
    if iteration_path is not None:
        ops.append(_add("/fields/System.IterationPath", iteration_path))
    for name, value in (fields or {}).items():
        ops.append(_add(f"/fields/{name}", value))
    if not ops:
        raise ValueError(
            "nothing to update: give at least one of state/assigned_to/title/"
            "description/area_path/iteration_path/fields"
        )

    data = client.request(
        "PATCH",
        f"_apis/wit/workitems/{work_item_id}",
        json=ops,
        content_type=JSON_PATCH,
    )
    return _trim(data)


def add_link(
    client: AzureDevOpsClient,
    work_item_id: int,
    kind: str,
    value: str,
    *,
    project: str | None = None,
    repo: str | None = None,
    comment: str | None = None,
) -> dict[str, Any]:
    """Add a reference (relation) to a work item.

    Args:
        kind: One of ``commit``, ``pull_request``, ``branch`` (all need
            ``project`` + ``repo``), ``build`` (``value`` = build id),
            ``work_item`` / ``parent`` / ``child`` / ``predecessor`` /
            ``successor`` (``value`` = target work-item id),
            or ``hyperlink`` (``value`` = raw URL).
        value: Commit SHA / PR id / branch name / build id / work-item id / URL
            per ``kind``.
        project: Team project (required for commit/pull_request/branch).
        repo: Repository name or id (required for commit/pull_request/branch).
        comment: Optional note stored on the relation.
    """
    rel, url, name = _build_relation(client, kind, value, project, repo)

    attributes: dict[str, Any] = {}
    if name:
        attributes["name"] = name
    if comment:
        attributes["comment"] = comment

    relation: dict[str, Any] = {"rel": rel, "url": url}
    if attributes:
        relation["attributes"] = attributes

    ops = [_add("/relations/-", relation)]
    data = client.request(
        "PATCH",
        f"_apis/wit/workitems/{work_item_id}",
        json=ops,
        content_type=JSON_PATCH,
    )
    return _trim(data)


def remove_link(
    client: AzureDevOpsClient,
    work_item_id: int,
    kind: str,
    value: str,
    *,
    project: str | None = None,
    repo: str | None = None,
) -> dict[str, Any]:
    """Remove a reference (relation) from a work item.

    Accepts the same ``kind``/``value`` pairs as :func:`add_link`. The relation
    is located by matching its rel type and URL, then removed by index with a
    guarding ``test`` op (the REST API only removes relations by index).

    Raises:
        ValueError: If no matching relation exists on the work item.
    """
    rel, url, _ = _build_relation(client, kind, value, project, repo)

    data = client.request(
        "GET",
        f"_apis/wit/workitems/{work_item_id}",
        params={"$expand": "relations"},
    )
    existing = data.get("relations") or [] if isinstance(data, dict) else []
    index = next(
        (
            i
            for i, r in enumerate(existing)
            if r.get("rel") == rel and (r.get("url") or "").lower() == url.lower()
        ),
        None,
    )
    if index is None:
        present = [_trim_relation(r) for r in existing]
        raise ValueError(
            f"work item {work_item_id} has no {kind!r} relation to {value!r}; "
            f"existing relations: {present}"
        )

    ops = [
        {
            "op": "test",
            "path": f"/relations/{index}/url",
            "value": existing[index]["url"],
        },
        {"op": "remove", "path": f"/relations/{index}"},
    ]
    data = client.request(
        "PATCH",
        f"_apis/wit/workitems/{work_item_id}",
        json=ops,
        content_type=JSON_PATCH,
    )
    return _trim(data)


def add_attachment(
    client: AzureDevOpsClient,
    work_item_id: int,
    file_path: str,
    *,
    comment: str | None = None,
) -> dict[str, Any]:
    """Upload a local file and attach it to a work item (2-step)."""
    with open(file_path, "rb") as fh:
        content = fh.read()
    file_name = os.path.basename(file_path)

    uploaded = client.request(
        "POST",
        "_apis/wit/attachments",
        params={"fileName": file_name},
        content=content,
        content_type="application/octet-stream",
    )
    attachment_url = uploaded.get("url") if isinstance(uploaded, dict) else None
    if not attachment_url:
        raise RuntimeError("Attachment upload did not return a url")

    attributes: dict[str, Any] = {"name": file_name}
    if comment:
        attributes["comment"] = comment
    relation = {"rel": "AttachedFile", "url": attachment_url, "attributes": attributes}

    ops = [_add("/relations/-", relation)]
    data = client.request(
        "PATCH",
        f"_apis/wit/workitems/{work_item_id}",
        json=ops,
        content_type=JSON_PATCH,
    )
    return _trim(data)


def query_wiql(
    client: AzureDevOpsClient, project: str, wiql: str, top: int = 50
) -> list[int]:
    """Run a WIQL query and return the matching work-item ids."""
    if not 1 <= top <= MAX_QUERY_RESULTS:
        raise ValueError(f"top must be between 1 and {MAX_QUERY_RESULTS}, got {top}")
    data = client.request(
        "POST",
        f"{segment(project)}/_apis/wit/wiql",
        params={"$top": top},
        json={"query": wiql},
    )
    rows = data.get("workItems", []) if isinstance(data, dict) else []
    return [row["id"] for row in rows if "id" in row]


def list_work_items(
    client: AzureDevOpsClient,
    project: str,
    *,
    states: list[str] | None = None,
    types: list[str] | None = None,
    assigned_to: str | None = None,
    tags: list[str] | None = None,
    parent: int | None = None,
    area_path: str | None = None,
    iteration_path: str | None = None,
    top: int = 50,
) -> list[dict[str, Any]]:
    """List work items in a project, optionally filtered by state/type/assignee/tags.

    ``assigned_to="@Me"`` uses the WIQL ``@Me`` macro, resolving the identity
    behind the token server-side. Each tag becomes an AND-joined
    ``[System.Tags] CONTAINS`` clause. ``parent`` matches direct children of
    that work item via ``[System.Parent]`` (Azure DevOps Services / Server
    2019.1+). ``area_path``/``iteration_path`` match the given node and
    everything under it (Azure Boards area/iteration tree).
    """
    return _query_work_items(
        client,
        project,
        [],
        states=states,
        types=types,
        assigned_to=assigned_to,
        tags=tags,
        parent=parent,
        area_path=area_path,
        iteration_path=iteration_path,
        top=top,
    )


def search_work_items(
    client: AzureDevOpsClient,
    project: str,
    text: str,
    *,
    states: list[str] | None = None,
    types: list[str] | None = None,
    assigned_to: str | None = None,
    tags: list[str] | None = None,
    parent: int | None = None,
    area_path: str | None = None,
    iteration_path: str | None = None,
    top: int = 50,
) -> list[dict[str, Any]]:
    """Text-search work items by title/description using WIQL ``CONTAINS``.

    Supports the same ``assigned_to`` (incl. ``@Me``), ``tags``, ``parent``,
    ``area_path``, and ``iteration_path`` filters as :func:`list_work_items`.
    """
    term = _esc(text)
    return _query_work_items(
        client,
        project,
        [
            f"([System.Title] CONTAINS '{term}' OR [System.Description] CONTAINS '{term}')"
        ],
        states=states,
        types=types,
        assigned_to=assigned_to,
        tags=tags,
        parent=parent,
        area_path=area_path,
        iteration_path=iteration_path,
        top=top,
    )


def _query_work_items(
    client: AzureDevOpsClient,
    project: str,
    conditions: list[str],
    *,
    top: int,
    **filters: Any,
) -> list[dict[str, Any]]:
    wiql = work_item_wiql(project, conditions, **filters)
    return _get_batch(client, query_wiql(client, project, wiql, top=top))


def work_item_wiql(
    project: str,
    conditions: list[str] | None = None,
    *,
    states: list[str] | None = None,
    types: list[str] | None = None,
    assigned_to: str | None = None,
    tags: list[str] | None = None,
    parent: int | None = None,
    area_path: str | None = None,
    iteration_path: str | None = None,
) -> str:
    """Build the WIQL query shared by listing, searching and digests.

    ``conditions`` are extra WIQL clauses whose values are already escaped.
    """
    clauses = [f"[System.TeamProject] = '{_esc(project)}'", *(conditions or [])]
    if states:
        clauses.append(_in_clause("System.State", states))
    if types:
        clauses.append(_in_clause("System.WorkItemType", types))
    if assigned_to:
        clauses.append(_assigned_clause(assigned_to))
    if parent is not None:
        clauses.append(f"[System.Parent] = {int(parent)}")
    if area_path:
        clauses.append(_under_clause("System.AreaPath", area_path))
    if iteration_path:
        clauses.append(_under_clause("System.IterationPath", iteration_path))
    clauses.extend(_tag_clauses(tags))
    return (
        "SELECT [System.Id] FROM WorkItems WHERE "  # nosec B608 - WIQL, values escaped
        + " AND ".join(clauses)
        + " ORDER BY [System.ChangedDate] DESC"
    )


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _add(path: str, value: Any) -> dict[str, Any]:
    return {"op": "add", "path": path, "value": value}


def _build_relation(
    client: AzureDevOpsClient,
    kind: str,
    value: str,
    project: str | None,
    repo: str | None,
) -> tuple[str, str, str | None]:
    """Resolve a link ``kind``/``value`` pair to ``(rel, url, name)``."""
    if kind not in LINK_KINDS:
        raise ValueError(f"kind must be one of {LINK_KINDS}, got {kind!r}")

    if kind == "build":
        # Build artifact URIs carry only the build id; no project/repo needed.
        return "ArtifactLink", f"vstfs:///Build/Build/{value}", "Build"
    if kind in ("commit", "pull_request", "branch"):
        if not project or not repo:
            raise ValueError(f"kind {kind!r} requires both 'project' and 'repo'")
        ids = resolve_repo(client, project, repo)
        artifact = f"{ids['project_id']}%2F{ids['repo_id']}%2F"
        if kind == "commit":
            return (
                "ArtifactLink",
                f"vstfs:///Git/Commit/{artifact}{value}",
                "Fixed in Commit",
            )
        if kind == "pull_request":
            return (
                "ArtifactLink",
                f"vstfs:///Git/PullRequestId/{artifact}{value}",
                "Pull Request",
            )
        return "ArtifactLink", f"vstfs:///Git/Ref/{artifact}GB{value}", "Branch"
    if kind in WORK_ITEM_RELATIONS:
        rel = WORK_ITEM_RELATIONS[kind]
        return rel, client._url(f"_apis/wit/workItems/{value}"), None
    return "Hyperlink", value, None  # hyperlink


def _trim_relation(relation: dict[str, Any]) -> dict[str, Any]:
    """Shrink a raw relation to ``{kind, target, ...}`` for agents.

    Work-item relations get the target work-item id as an int; everything else
    keeps its URL. Unknown rel types pass through with the raw rel as ``kind``.
    """
    rel = relation.get("rel", "")
    url = relation.get("url", "")
    attributes = relation.get("attributes") or {}

    target: Any = url
    if rel in _RELATION_KINDS:
        kind = _RELATION_KINDS[rel]
        tail = url.rstrip("/").rsplit("/", 1)[-1]
        target = int(tail) if tail.isdigit() else url
    elif rel == "Hyperlink":
        kind = "hyperlink"
    elif rel == "AttachedFile":
        kind = "attachment"
    elif rel == "ArtifactLink":
        kind = next(
            (k for prefix, k in _ARTIFACT_KINDS.items() if url.startswith(prefix)),
            "artifact",
        )
    else:
        kind = rel

    trimmed: dict[str, Any] = {"kind": kind, "target": target}
    if attributes.get("name"):
        trimmed["name"] = attributes["name"]
    if attributes.get("comment"):
        trimmed["comment"] = attributes["comment"]
    return trimmed


def _esc(value: str) -> str:
    """Escape single quotes for embedding in a WIQL string literal."""
    return value.replace("'", "''")


def _assigned_clause(assigned_to: str) -> str:
    """Build the assignee clause, keeping the ``@Me`` macro unquoted.

    WIQL resolves ``@Me`` to the identity behind the token server-side; quoting
    it would turn the macro into a literal string and match nothing.
    """
    if assigned_to.strip().lower() == "@me":
        return "[System.AssignedTo] = @Me"
    return f"[System.AssignedTo] = '{_esc(assigned_to)}'"


def _tag_clauses(tags: list[str] | None) -> list[str]:
    """One AND-joined ``[System.Tags] CONTAINS`` clause per tag."""
    return [f"[System.Tags] CONTAINS '{_esc(tag)}'" for tag in tags or []]


def _in_clause(field: str, values: list[str]) -> str:
    joined = ", ".join(f"'{_esc(v)}'" for v in values)
    return f"[{field}] IN ({joined})"


def _under_clause(field: str, value: str) -> str:
    """Build a hierarchical path clause (matches the node and its children)."""
    return f"[{field}] UNDER '{_esc(value)}'"


def _get_batch(client: AzureDevOpsClient, ids: list[int]) -> list[dict[str, Any]]:
    return [_trim(item) for item in get_raw_work_items(client, ids, SUMMARY_FIELDS)]


def get_raw_work_items(
    client: AzureDevOpsClient, ids: list[int], fields: tuple[str, ...]
) -> list[dict[str, Any]]:
    """Fetch ``fields`` of many work items, in ``ids`` order.

    The API takes at most 200 ids per request. Items deleted since the ids were
    read are left out instead of failing the whole batch.
    """
    chunks = [
        ids[start : start + MAX_IDS_PER_REQUEST]
        for start in range(0, len(ids), MAX_IDS_PER_REQUEST)
    ]

    def read(chunk: list[int]) -> Any:
        return client.request(
            "GET",
            "_apis/wit/workitems",
            params={
                "ids": ",".join(map(str, chunk)),
                "fields": ",".join(fields),
                "errorPolicy": "omit",
            },
        )

    pages = client.gather([partial(read, chunk) for chunk in chunks])
    return [
        item
        for page in pages
        if isinstance(page, dict)
        for item in page.get("value", [])
        if item
    ]
