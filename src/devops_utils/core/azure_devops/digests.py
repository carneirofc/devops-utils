"""Read-only workflows that answer one question in one compact result.

Each digest replaces a chain of raw calls an agent would otherwise make and
read through: it fetches what it needs in as few round trips as possible, picks
out the relevant part with fixed rules, and says what it left out. The same
upstream state always gives the same digest.
"""

from __future__ import annotations

import copy
from collections import Counter
from datetime import datetime
from functools import partial
from html.parser import HTMLParser
from itertools import takewhile
from statistics import median
from typing import Any

from devops_utils.core.azure_devops.builds import (
    get_build,
    get_build_log,
    get_build_timeline,
    list_build_logs,
    list_builds,
)
from devops_utils.core.azure_devops.client import AzureDevOpsClient
from devops_utils.core.azure_devops.workitems import (
    SUMMARY_FIELDS,
    _trim,
    get_raw_work_items,
    get_work_item,
    query_wiql,
    work_item_wiql,
)
from devops_utils.core.logscan import clean_line, excerpt, unique_messages

MAX_FAILURES = 5
MAX_MESSAGES = 5
MAX_ANCESTORS = 5
MAX_TEXT_CHARS = 4000
LOG_TAIL_LINES = 2000

_TEXT_FIELDS = {
    "description": "System.Description",
    "acceptance_criteria": "Microsoft.VSTS.Common.AcceptanceCriteria",
    "repro_steps": "Microsoft.VSTS.TCM.ReproSteps",
}
_WORK_ITEM_LINKS = ("parent", "child", "predecessor", "successor", "work_item")
_BACKLOG_COLUMNS = ("id", "type", "state", "assigned_to", "title")


def digest_build_failure(
    client: AzureDevOpsClient,
    project: str,
    build_id: int | None = None,
    *,
    definition: int | None = None,
    branch: str | None = None,
) -> dict[str, Any]:
    """Explain why a build failed: the failed steps, their errors, and log excerpts.

    Without ``build_id`` the newest failed build is used, optionally narrowed to
    a pipeline ``definition`` id and a ``branch``.

    A finished build is remembered in memory, so asking again costs one small
    request that checks it was not re-run since.
    """
    if build_id is None:
        newest = list_builds(
            client,
            project,
            definitions=[definition] if definition is not None else None,
            branch=branch,
            results=["failed"],
            top=1,
        )
        if not newest:
            return {"build": None, "verdict": "no failed build found", "failures": []}
        build_id = int(newest[0]["id"])

    key = ("build-failure", project, build_id)
    known: tuple[dict[str, Any], dict[str, Any]] | None = client.session.recall(key)
    if known:
        build = get_build(client, project, build_id)
        if build == known[0]:
            return copy.deepcopy(known[1])

    build, records, logs = client.gather(
        [
            partial(get_build, client, project, build_id),
            partial(get_build_timeline, client, project, build_id),
            partial(list_build_logs, client, project, build_id),
        ]
    )
    digest = _explain_failure(client, project, build, records, logs)
    if build["status"] == "completed":
        client.session.remember(key, (build, digest))
    return copy.deepcopy(digest)


def _explain_failure(
    client: AzureDevOpsClient,
    project: str,
    build: dict[str, Any],
    records: list[dict[str, Any]],
    logs: list[dict[str, Any]],
) -> dict[str, Any]:
    failed = _failed_steps(records)
    shown = failed[:MAX_FAILURES]
    line_counts = {log["id"]: log["line_count"] or 0 for log in logs}
    failures = client.gather(
        [
            partial(
                _explain_step, client, project, build["id"], step, path, line_counts
            )
            for step, path in shown
        ]
    )
    result = build["result"] or build["status"]
    digest = {
        "build": _present(build),
        "verdict": f"{result} at {failures[0]['step']}" if failures else str(result),
        "failures": failures,
    }
    if len(failed) > len(shown):
        digest["omitted_failures"] = [path for _, path in failed[MAX_FAILURES:]]
    return digest


def _failed_steps(
    records: list[dict[str, Any]],
) -> list[tuple[dict[str, Any], str]]:
    """Find the deepest failed records, in pipeline order, with their full path.

    A failed stage or job is only reported when no step inside it failed, which
    is how a lost agent or a timeout shows up.
    """
    by_id = {record["id"]: record for record in records}
    position = {record["id"]: index for index, record in enumerate(records)}

    def lineage(record: dict[str, Any]) -> list[dict[str, Any]]:
        chain = [record]
        while (parent := by_id.get(chain[-1]["parent_id"])) and parent not in chain:
            chain.append(parent)
        return chain[::-1]

    failed = [record for record in records if record["result"] == "failed"]
    lineages = {record["id"]: lineage(record) for record in failed}
    containers = {
        ancestor["id"] for chain in lineages.values() for ancestor in chain[:-1]
    }
    steps = [record for record in failed if record["id"] not in containers]
    steps.sort(key=lambda step: [position[r["id"]] for r in lineages[step["id"]]])
    return [(step, _step_path(lineages[step["id"]])) for step in steps]


def _step_path(lineage: list[dict[str, Any]]) -> str:
    names = [str(record["name"]) for record in lineage if record["type"] != "Phase"]
    return " > ".join(names)


def _explain_step(
    client: AzureDevOpsClient,
    project: str,
    build_id: int,
    step: dict[str, Any],
    path: str,
    line_counts: dict[int, int],
) -> dict[str, Any]:
    errors = unique_messages(
        clean_line(issue["message"] or "")
        for issue in step["issues"]
        if issue["type"] == "error"
    )
    failure: dict[str, Any] = {"step": path, "errors": errors[:MAX_MESSAGES]}
    log_id = step["log_id"]
    if log_id is None:
        return failure

    first_line = max(1, line_counts.get(log_id, 0) - LOG_TAIL_LINES + 1)
    log = get_build_log(
        client,
        project,
        build_id,
        log_id,
        start_line=first_line if first_line > 1 else None,
    )
    found = excerpt(log, first_line=first_line)
    failure["log_id"] = log_id
    failure["log"] = found.lines
    if found.omitted_matches:
        failure["omitted_log_matches"] = found.omitted_matches
    if first_line > 1:
        failure["log_scanned_from_line"] = first_line
    return failure


def digest_pipelines(
    client: AzureDevOpsClient,
    project: str,
    *,
    definitions: list[int] | None = None,
    branch: str | None = None,
    top: int = 200,
) -> dict[str, Any]:
    """Summarize recent runs per pipeline and branch, broken ones first.

    ``failing_since`` is the first failure after the last success among the
    runs looked at, which is where to start looking for the cause.
    """
    builds = list_builds(
        client, project, definitions=definitions, branch=branch, top=top
    )
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for build in builds:
        key = (str(build["definition"]), _branch_name(build["branch"]))
        groups.setdefault(key, []).append(build)
    pipelines = [
        _summarize_runs(name, branch_name, runs)
        for (name, branch_name), runs in groups.items()
    ]
    pipelines.sort(key=lambda p: ("failing_since" not in p, p["pipeline"], p["branch"]))
    return {
        "runs_examined": len(builds),
        "older_runs_not_examined": len(builds) >= top,
        "failing": sum("failing_since" in p for p in pipelines),
        "pipelines": pipelines,
    }


def _branch_name(ref: str | None) -> str:
    if ref and ref.startswith("refs/pull/"):
        return "(pull requests)"
    return (ref or "(none)").removeprefix("refs/heads/")


def _summarize_runs(
    pipeline: str, branch: str, runs: list[dict[str, Any]]
) -> dict[str, Any]:
    runs = sorted(runs, key=lambda run: run["id"], reverse=True)
    finished = [run for run in runs if run["result"]]
    results = Counter(run["result"] for run in finished)
    minutes = [m for run in finished if (m := _minutes(run)) is not None]
    latest = runs[0]
    summary: dict[str, Any] = {
        "pipeline": pipeline,
        "branch": branch,
        "runs": len(runs),
        "results": dict(sorted(results.items())),
        "latest": _present(
            {
                "id": latest["id"],
                "result": latest["result"] or latest["status"],
                "finish_time": latest["finish_time"],
                "web_url": latest["web_url"],
            }
        ),
    }
    if minutes:
        summary["median_minutes"] = round(median(minutes), 1)
    decisive = [run for run in finished if run["result"] != "canceled"]
    streak = list(takewhile(lambda run: run["result"] == "failed", decisive))
    if streak:
        summary["failing_since"] = {
            "id": streak[-1]["id"],
            "finish_time": streak[-1]["finish_time"],
            "failures_in_a_row": len(streak),
        }
    return summary


def _minutes(run: dict[str, Any]) -> float | None:
    if not run["queue_time"] or not run["finish_time"]:
        return None
    start, end = (
        datetime.fromisoformat(run[key]) for key in ("queue_time", "finish_time")
    )
    return (end - start).total_seconds() / 60


def digest_work_item(client: AzureDevOpsClient, work_item_id: int) -> dict[str, Any]:
    """Gather what is needed to work on an item: text, hierarchy, and links.

    Rich-text fields come back as plain text. ``ancestors`` runs from the direct
    parent upwards; linked commits, pull requests and builds are listed by id.
    """
    item = get_work_item(client, work_item_id, relations=True, full=True)
    fields = item["fields"]
    related: dict[str, list[int]] = {}
    references: list[dict[str, Any]] = []
    for relation in item["relations"]:
        kind, target = relation["kind"], relation["target"]
        if kind in _WORK_ITEM_LINKS and isinstance(target, int):
            related.setdefault(kind, []).append(target)
        else:
            references.append(_reference(relation))

    ids = sorted({target for targets in related.values() for target in targets})
    raw = get_raw_work_items(client, ids, (*SUMMARY_FIELDS, "System.Parent"))
    summaries = {entry["id"]: _brief(entry) for entry in raw}
    parents = {
        entry["id"]: entry.get("fields", {}).get("System.Parent") for entry in raw
    }

    digest: dict[str, Any] = _present(
        {
            **{key: item[key] for key in _trim({}) if key != "url"},
            "created": fields.get("System.CreatedDate"),
            "changed": fields.get("System.ChangedDate"),
            "comment_count": fields.get("System.CommentCount"),
        }
    )
    for name, reference in _TEXT_FIELDS.items():
        if text := plain_text(fields.get(reference) or ""):
            digest[name] = _cap(text)

    for parent in related.pop("parent", []):
        ancestors = [summaries.get(parent, {"id": parent})]
        digest["ancestors"] = ancestors + _climb(client, parents.get(parent))
    for kind, targets in sorted(related.items()):
        name = {"child": "children", "work_item": "related"}.get(kind, f"{kind}s")
        digest[name] = [summaries.get(t, {"id": t}) for t in sorted(targets)]
    if references:
        digest["references"] = references
    return digest


def _climb(client: AzureDevOpsClient, parent: int | None) -> list[dict[str, Any]]:
    ancestors: list[dict[str, Any]] = []
    while parent and len(ancestors) < MAX_ANCESTORS - 1:
        found = get_raw_work_items(client, [parent], (*SUMMARY_FIELDS, "System.Parent"))
        if not found:
            break
        ancestors.append(_brief(found[0]))
        parent = found[0].get("fields", {}).get("System.Parent")
    return ancestors


def _brief(raw: dict[str, Any]) -> dict[str, Any]:
    trimmed = _trim(raw)
    return _present({key: trimmed[key] for key in _BACKLOG_COLUMNS})


def _reference(relation: dict[str, Any]) -> dict[str, Any]:
    target = str(relation["target"])
    if target.startswith("vstfs:///"):
        target = target.rsplit("/", 1)[-1].replace("%2f", "%2F").rsplit("%2F", 1)[-1]
    return {**relation, "target": target}


def digest_backlog(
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
    top: int = 500,
    show: int = 50,
) -> dict[str, Any]:
    """Count work items by state, type and assignee, and list the newest changes.

    Up to ``top`` matching items are counted; the ``show`` most recently changed
    ones are listed as rows under ``columns``.
    """
    wiql = work_item_wiql(
        project,
        states=states,
        types=types,
        assigned_to=assigned_to,
        tags=tags,
        parent=parent,
        area_path=area_path,
        iteration_path=iteration_path,
    )
    ids = query_wiql(client, project, wiql, top=top)
    items = [_trim(raw) for raw in get_raw_work_items(client, ids, SUMMARY_FIELDS)]
    return {
        "counted": len(items),
        "more_items_not_counted": len(ids) >= top,
        "by_state": _tally(items, "state"),
        "by_type": _tally(items, "type"),
        "by_assignee": _tally(items, "assigned_to"),
        "columns": list(_BACKLOG_COLUMNS),
        "rows": [
            [item[column] for column in _BACKLOG_COLUMNS] for item in items[:show]
        ],
    }


def _tally(items: list[dict[str, Any]], key: str) -> dict[str, int]:
    counts = Counter(str(item[key] or "(none)") for item in items)
    return dict(sorted(counts.items(), key=lambda entry: (-entry[1], entry[0])))


def _present(values: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


def _cap(text: str) -> str:
    if len(text) <= MAX_TEXT_CHARS:
        return text
    return f"{text[:MAX_TEXT_CHARS]}… ({len(text) - MAX_TEXT_CHARS} more characters)"


class _TextExtractor(HTMLParser):
    _BLOCKS = frozenset(
        {"p", "div", "br", "li", "tr", "ul", "ol", "table", "pre"}
        | {f"h{level}" for level in range(1, 7)}
    )
    _SKIPPED = frozenset({"script", "style"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIPPED:
            self._skipping += 1
        if tag in self._BLOCKS:
            self.parts.append("\n- " if tag == "li" else "\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIPPED:
            self._skipping = max(0, self._skipping - 1)
        if tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self.parts.append(data)


def plain_text(html: str) -> str:
    """Convert a rich-text field to plain text, one block per line."""
    extractor = _TextExtractor()
    extractor.feed(html)
    extractor.close()
    lines = (" ".join(line.split()) for line in "".join(extractor.parts).splitlines())
    return "\n".join(line for line in lines if line and line != "-")
