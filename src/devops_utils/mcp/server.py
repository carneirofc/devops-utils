"""MCP server exposing devops-utils core tools.

Requires the ``mcp`` optional dependency: ``pip install devops-utils[mcp]``.
The import of :mod:`mcp` is deferred so that importing the package never pulls
in the MCP SDK when the extra is not installed.
"""

import functools
import inspect
from enum import Enum
from functools import lru_cache
from typing import Annotated, Any, Callable

from devops_utils.agent import tools as agent_tools
from devops_utils.agent.approvals import approval_for, describe_change
from devops_utils.core.azure_devops.policy import approved_writes
from devops_utils.core.confirmation import SKIP_CONFIRMATION_ENV
from devops_utils.core.confirmation import skip_confirmation as _skip_confirmation
from devops_utils.core.encoding import configure_stderr
from devops_utils.core.envfile import load_env_files

READ_TOOLS = (
    agent_tools.azdo_digest_build_failure,
    agent_tools.azdo_digest_pipelines,
    agent_tools.azdo_digest_work_item,
    agent_tools.azdo_digest_backlog,
    agent_tools.azdo_list_repositories,
    agent_tools.azdo_find_repo_files,
    agent_tools.azdo_code_search,
    agent_tools.azdo_list_work_items,
    agent_tools.azdo_search_work_items,
    agent_tools.azdo_get_work_item,
    agent_tools.azdo_list_build_definitions,
    agent_tools.azdo_list_builds,
    agent_tools.azdo_get_build,
    agent_tools.azdo_get_build_timeline,
    agent_tools.azdo_list_build_logs,
    agent_tools.azdo_get_build_log,
)

# All write tools gated behind a human confirmation (elicitation) prompt. Kept
# as an explicit, auditable set separate from the read tools.
WRITE_TOOLS = (
    agent_tools.azdo_apply_plan,
    agent_tools.azdo_create_work_item,
    agent_tools.azdo_comment_work_item,
    agent_tools.azdo_set_work_item_tags,
    agent_tools.azdo_update_work_item,
    agent_tools.azdo_add_work_item_link,
    agent_tools.azdo_remove_work_item_link,
    agent_tools.azdo_add_work_item_attachment,
    agent_tools.azdo_tag_build,
    agent_tools.azdo_comment_pull_request,
)


class Unasked(Enum):
    """What to do with a write when the client has no way to ask its user."""

    ALLOWED = "allowed"
    BLOCKED = "blocked"


@lru_cache(maxsize=1)
def _confirm_schema() -> type:
    """Return the form shown with a confirmation.

    The answer is the elicitation action (accept, decline, cancel); ``note`` lets
    a human record why. Built on first use because pydantic belongs to the
    ``mcp`` extra.
    """
    from pydantic import BaseModel

    class _Confirm(BaseModel):
        note: str | None = None

    return _Confirm


def _can_ask(ctx: Any) -> bool:
    """Whether the client declared that it can show a confirmation form."""
    capabilities = ctx.client_capabilities
    elicitation = capabilities.elicitation if capabilities else None
    return elicitation is not None and (
        elicitation.form is not None or elicitation.url is None
    )


def _confirm_write(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a write callable so a human approves it before it runs.

    The confirmation is an SDK resolver, not a ``ctx.elicit`` call: protocol
    2026-07-28 has no channel for a server to call the client in the middle of a
    tool, and resolvers work on both sides of that change. The SDK ties an answer
    to the exact question, and the question spells out the whole change, so an
    answer cannot be reused for different arguments.

    - ``accept`` runs ``fn`` under an approval for that change only.
    - ``decline`` / ``cancel`` returns a ``cancelled`` status.
    - A client that cannot ask gets a ``blocked`` status, unless
      ``DEVOPS_UTILS_SKIP_CONFIRMATION`` is truthy.

    The tool keeps ``fn``'s name, docstring and input schema.
    """
    from mcp.server.mcpserver import (
        AcceptedElicitation,
        Context,
        Elicit,
        ElicitationResult,
        Resolve,
    )

    name = fn.__name__
    signature = inspect.signature(fn)
    schema = _confirm_schema()

    def ask(ctx: Any, **arguments: Any) -> Any:
        question = (
            f"About to write to Azure DevOps: {describe_change(name, arguments)}\n"
            "Apply this change?"
        )
        if _can_ask(ctx):
            return Elicit(question, schema)
        return Unasked.ALLOWED if _skip_confirmation() else Unasked.BLOCKED

    _declare(ask, signature, ctx=Context)

    @functools.wraps(fn)
    def confirmed(decision: Any, **arguments: Any) -> Any:
        if not isinstance(decision, AcceptedElicitation):
            return {
                "status": "cancelled",
                "tool": name,
                "message": "Change not applied — declined by human.",
            }
        if decision.data is Unasked.BLOCKED:
            return {
                "status": "blocked",
                "tool": name,
                "message": (
                    "Human confirmation required but unavailable; set "
                    f"{SKIP_CONFIRMATION_ENV}=1 to allow unattended writes."
                ),
            }
        with approved_writes(approval_for(name, arguments)):
            return fn(**arguments)

    _declare(
        confirmed,
        signature.replace(
            return_annotation=_gate_return_type(signature.return_annotation)
        ),
        decision=Annotated[ElicitationResult[schema], Resolve(ask)],  # type: ignore[valid-type]  # schema is built at run time
    )
    return confirmed


def _declare(
    fn: Callable[..., Any], signature: inspect.Signature, **injected: Any
) -> None:
    """Give ``fn`` the parameters of ``signature`` plus SDK-injected ones."""
    parameters = [
        *signature.parameters.values(),
        *(
            inspect.Parameter(
                name, inspect.Parameter.KEYWORD_ONLY, annotation=annotation
            )
            for name, annotation in injected.items()
        ),
    ]
    annotations = {parameter.name: parameter.annotation for parameter in parameters}
    if signature.return_annotation is not inspect.Signature.empty:
        annotations["return"] = signature.return_annotation
    fn.__signature__ = signature.replace(parameters=parameters)  # type: ignore[attr-defined]  # read by inspect
    fn.__annotations__ = annotations


def _gate_return_type(declared: Any) -> Any:
    """Return ``declared`` widened so a gate status mapping also validates."""
    if declared is inspect.Signature.empty:
        return declared
    if isinstance(declared, str):  # postponed annotation we can't widen safely
        return inspect.Signature.empty
    return declared | dict[str, Any]


def _build_server():
    try:
        from mcp.server.mcpserver import MCPServer
        from mcp.types import ToolAnnotations
    except ModuleNotFoundError as exc:  # pragma: no cover - trivial guard
        raise SystemExit(
            "The MCP server requires the 'mcp' extra. "
            "Install it with: pip install devops-utils[mcp]"
        ) from exc

    server = MCPServer("devops-utils")

    @server.tool(annotations=ToolAnnotations(read_only_hint=True))
    def sanitize_manifest(manifest: str) -> str:
        """Mask Secret values in a Kubernetes YAML manifest.

        Args:
            manifest: One or more Kubernetes YAML documents as a string.

        Returns:
            The manifest with every Secret's ``data``/``stringData`` values masked, and
            its annotations too, except a short list of known safe ones.
        """
        return agent_tools.sanitize_manifest(manifest)

    # Azure DevOps tools. Registered from the framework-agnostic agent wrappers so
    # the logic (and docstrings the LLM reads) live in one place. Config comes
    # from AZURE_DEVOPS_ORG_URL / AZURE_DEVOPS_TOKEN env vars.
    #
    # Read tools register directly. Every write tool (work items, build tags,
    # PR comments) is wrapped with an elicitation gate so a human confirms each
    # mutation before it reaches Azure DevOps.
    for fn in READ_TOOLS:
        server.tool(annotations=ToolAnnotations(read_only_hint=True))(fn)

    for fn in WRITE_TOOLS:
        server.tool(
            annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True)
        )(_confirm_write(fn))

    return server


def main() -> None:
    """Entry point for the ``devops-utils-mcp`` console script (stdio transport).

    Only stderr — the server's log channel — is hardened. stdout and stdin
    carry framed JSON-RPC that the MCP SDK owns and already writes as UTF-8
    bytes; reconfiguring them here would layer a second wrapper over the same
    handles and, worse, let ``backslashreplace`` corrupt a frame instead of
    letting the serializer escape it.

    The env file is loaded here because GUI launchers (Claude Desktop, Claude
    Code on Windows) start the server without the user's shell session vars.
    """
    configure_stderr()
    load_env_files()
    _build_server().run()


if __name__ == "__main__":
    main()
