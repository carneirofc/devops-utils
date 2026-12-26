"""Turn a confirmed tool call into the narrowest approval that lets it run.

The CLI and the MCP server both show :func:`describe_change` to a human and,
once they agree, run the tool under :func:`approval_for`. A tool missing from
``_SCOPES`` gets an approval that covers nothing, so forgetting to register a
new write tool leaves it blocked rather than open.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from devops_utils.core.azure_devops.policy import WriteApproval


def _plan_items(
    arguments: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[str]]:
    from devops_utils.core.azure_devops.bulk import load_plan, validate_plan

    plan = arguments["plan"]
    return validate_plan(load_plan(plan) if isinstance(plan, str) else plan)


def _create(arguments: Mapping[str, Any]) -> dict[str, Any]:
    return {"creates": 1}


def _work_item(arguments: Mapping[str, Any]) -> dict[str, Any]:
    return {"work_items": frozenset({int(arguments["work_item_id"])})}


def _attachment(arguments: Mapping[str, Any]) -> dict[str, Any]:
    return {**_work_item(arguments), "uploads": 1}


def _build(arguments: Mapping[str, Any]) -> dict[str, Any]:
    return {"builds": frozenset({int(arguments["build_id"])})}


def _pull_request(arguments: Mapping[str, Any]) -> dict[str, Any]:
    return {"pull_requests": frozenset({int(arguments["pull_request_id"])})}


def _plan(arguments: Mapping[str, Any]) -> dict[str, Any]:
    items, _warnings = _plan_items(arguments)
    return {
        "creates": sum(item["action"] == "create" for item in items),
        "work_items": frozenset(
            int(item["id"]) for item in items if item["action"] == "update"
        ),
    }


_SCOPES: dict[str, Callable[[Mapping[str, Any]], dict[str, Any]]] = {
    "azdo_apply_plan": _plan,
    "azdo_create_work_item": _create,
    "azdo_comment_work_item": _work_item,
    "azdo_set_work_item_tags": _work_item,
    "azdo_update_work_item": _work_item,
    "azdo_add_work_item_link": _work_item,
    "azdo_remove_work_item_link": _work_item,
    "azdo_add_work_item_attachment": _attachment,
    "azdo_tag_build": _build,
    "azdo_comment_pull_request": _pull_request,
}


def approval_for(tool: str, arguments: Mapping[str, Any]) -> WriteApproval:
    """Build the approval that covers ``tool(**arguments)`` and nothing else."""
    scope = _SCOPES.get(tool)
    return WriteApproval(change=tool, **(scope(arguments) if scope else {}))


def describe_change(tool: str, arguments: Mapping[str, Any]) -> str:
    """Spell out everything a write will do, for a human to agree to."""
    if tool == "azdo_apply_plan":
        return _describe_plan(arguments)
    given = ", ".join(f"{key}={value!r}" for key, value in arguments.items())
    lines = [f"{tool}({given})"]
    if tool == "azdo_set_work_item_tags" and arguments.get("mode") == "replace":
        lines.append("This removes every tag the item has now.")
    if tool == "azdo_add_work_item_attachment":
        source = Path(arguments["file_path"]).resolve()
        size = source.stat().st_size if source.is_file() else 0
        lines.append(f"This uploads {source} ({size} bytes).")
    return "\n".join(lines)


def _describe_plan(arguments: Mapping[str, Any]) -> str:
    from devops_utils.core.azure_devops.bulk import plan_preview

    items, warnings = _plan_items(arguments)
    return "\n".join(
        [
            f"apply {len(items)} operation(s)",
            *(f"warning: {warning}" for warning in warnings),
            *(
                f"  {position}. {json.dumps(entry, ensure_ascii=False, default=str)}"
                for position, entry in enumerate(plan_preview(items), start=1)
            ),
        ]
    )
