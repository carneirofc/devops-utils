"""Tests for the MCP write confirmation gate (human-in-the-loop).

They go through a real MCP client, once per protocol generation: the way a
server asks the user changed in protocol 2026-07-28, and a stubbed context did
not notice.
"""

import asyncio
import inspect

import pytest

from devops_utils.agent import tools as agent_tools
from devops_utils.mcp import server

pytest.importorskip("mcp")

PROTOCOLS = ("auto", "legacy")


def _run(coro):
    return asyncio.run(coro)


class _User:
    """Answers confirmation prompts and remembers them."""

    def __init__(self, action: str) -> None:
        self.action = action
        self.prompts: list[str] = []

    async def __call__(self, _context, params):
        from mcp.types import ElicitResult

        self.prompts.append(params.message)
        accepted = self.action == "accept"
        return ElicitResult(action=self.action, content={} if accepted else None)


def _call(app, tool, arguments, *, user=None, protocol="auto"):
    from mcp import Client

    async def call():
        async with Client(app, elicitation_callback=user, mode=protocol) as client:
            return await client.call_tool(tool, arguments)

    return _run(call())


def _spy_app():
    """A server whose only tool records its calls."""
    from mcp.server.mcpserver import MCPServer

    calls: list[tuple] = []

    def fake_write(work_item_id: int, text: str = "default") -> dict:
        """Pretend to write."""
        calls.append((work_item_id, text))
        return {"id": work_item_id, "text": text}

    app = MCPServer("spy")
    app.tool()(server._confirm_write(fake_write))
    return app, calls


# --------------------------------------------------------------------------- #
# gate behaviour
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_accept_runs_the_tool_once_with_exact_args(protocol):
    app, calls = _spy_app()
    user = _User("accept")
    result = _call(
        app,
        "fake_write",
        {"work_item_id": 7, "text": "hi"},
        user=user,
        protocol=protocol,
    )
    assert calls == [(7, "hi")]
    assert result.structured_content["result"] == {"id": 7, "text": "hi"}
    assert len(user.prompts) == 1


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_prompt_shows_defaults_the_caller_left_out(protocol):
    app, calls = _spy_app()
    user = _User("accept")
    _call(app, "fake_write", {"work_item_id": 7}, user=user, protocol=protocol)
    assert "text='default'" in user.prompts[0]
    assert calls == [(7, "default")]


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize("action", ["decline", "cancel"])
def test_decline_or_cancel_does_not_run_and_reports_cancelled(action, protocol):
    app, calls = _spy_app()
    result = _call(
        app, "fake_write", {"work_item_id": 7}, user=_User(action), protocol=protocol
    )
    assert calls == []
    assert result.structured_content["result"]["status"] == "cancelled"
    assert result.structured_content["result"]["tool"] == "fake_write"


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_client_that_cannot_ask_runs_only_with_skip_env(monkeypatch, protocol):
    monkeypatch.setenv("DEVOPS_UTILS_SKIP_CONFIRMATION", "1")
    app, calls = _spy_app()
    _call(app, "fake_write", {"work_item_id": 7}, protocol=protocol)
    assert calls == [(7, "default")]


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_client_that_cannot_ask_is_blocked_without_env(monkeypatch, protocol):
    monkeypatch.delenv("DEVOPS_UTILS_SKIP_CONFIRMATION", raising=False)
    app, calls = _spy_app()
    result = _call(app, "fake_write", {"work_item_id": 7}, protocol=protocol)
    assert calls == []
    assert result.structured_content["result"]["status"] == "blocked"
    assert (
        "DEVOPS_UTILS_SKIP_CONFIRMATION"
        in result.structured_content["result"]["message"]
    )


def test_skip_env_does_not_silence_a_client_that_can_ask(monkeypatch):
    monkeypatch.setenv("DEVOPS_UTILS_SKIP_CONFIRMATION", "1")
    app, calls = _spy_app()
    _call(app, "fake_write", {"work_item_id": 7}, user=_User("decline"))
    assert calls == []


# --------------------------------------------------------------------------- #
# signature / schema preservation
# --------------------------------------------------------------------------- #
def test_wrapper_preserves_name_doc_and_the_original_function():
    before = dict(agent_tools.azdo_comment_work_item.__annotations__)
    gated = server._confirm_write(agent_tools.azdo_comment_work_item)
    assert gated.__name__ == "azdo_comment_work_item"
    assert gated.__doc__ == agent_tools.azdo_comment_work_item.__doc__
    assert {"work_item_id", "text"} < set(inspect.signature(gated).parameters)
    assert agent_tools.azdo_comment_work_item.__annotations__ == before


# --------------------------------------------------------------------------- #
# env-var helper
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "value,expected",
    [
        ("1", True),
        ("true", True),
        ("YES", True),
        ("On", True),
        ("0", False),
        ("no", False),
        ("", False),
    ],
)
def test_skip_confirmation_matrix(monkeypatch, value, expected):
    monkeypatch.setenv("DEVOPS_UTILS_SKIP_CONFIRMATION", value)
    assert server._skip_confirmation() is expected


def test_skip_confirmation_unset_is_false(monkeypatch):
    monkeypatch.delenv("DEVOPS_UTILS_SKIP_CONFIRMATION", raising=False)
    assert server._skip_confirmation() is False


# --------------------------------------------------------------------------- #
# registration split
# --------------------------------------------------------------------------- #
def test_gated_set_is_exactly_all_writers():
    assert set(server.WRITE_TOOLS) == {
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
    }


def test_every_write_tool_keeps_its_own_input_schema():
    listed = _run(server._build_server().list_tools())
    by_name = {tool.name: tool for tool in listed}
    for fn in server.WRITE_TOOLS:
        properties = by_name[fn.__name__].input_schema["properties"]
        assert set(properties) == set(inspect.signature(fn).parameters)


# --------------------------------------------------------------------------- #
# end-to-end through MCPServer (no session → elicitation unavailable)
# --------------------------------------------------------------------------- #
_LINKS_ONLY_PLAN = (
    "project: EngenhariaSoftware\n"
    "items:\n"
    "  - id: 660700\n"
    "    links: [{kind: work_item, value: '660380'}]\n"
)


def _mock_azdo_client(monkeypatch, store: list) -> None:
    import httpx

    from devops_utils.core.azure_devops import AzureDevOpsClient

    def handler(request: httpx.Request) -> httpx.Response:
        store.append(request)
        return httpx.Response(200, json={"id": 660700, "fields": {}, "url": "u/1"})

    monkeypatch.setattr(
        agent_tools,
        "_azdo_client",
        lambda: AzureDevOpsClient(
            org_url="https://x/c", token="t", transport=httpx.MockTransport(handler)
        ),
    )


def test_apply_plan_blocked_status_survives_list_output_schema(monkeypatch):
    # A list-returning write tool must still be able to return the gate's
    # status mapping instead of failing the server's output validation.
    monkeypatch.delenv("DEVOPS_UTILS_SKIP_CONFIRMATION", raising=False)
    reqs: list = []
    _mock_azdo_client(monkeypatch, reqs)
    result = _call(
        server._build_server(), "azdo_apply_plan", {"plan": _LINKS_ONLY_PLAN}
    )
    assert not result.is_error
    assert result.structured_content["result"]["status"] == "blocked"
    assert reqs == []


def test_apply_plan_links_only_update_through_mcp(monkeypatch):
    monkeypatch.setenv("DEVOPS_UTILS_SKIP_CONFIRMATION", "1")
    reqs: list = []
    _mock_azdo_client(monkeypatch, reqs)
    result = _call(
        server._build_server(), "azdo_apply_plan", {"plan": _LINKS_ONLY_PLAN}
    )
    assert not result.is_error
    assert [r["status"] for r in result.structured_content["result"]] == ["updated"]
    assert len(reqs) == 1
    assert reqs[0].method == "PATCH"


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize(("action", "sent"), [("accept", ["PATCH"]), ("decline", [])])
def test_answer_decides_whether_azure_devops_is_changed(
    monkeypatch, action, sent, protocol
):
    monkeypatch.delenv("DEVOPS_UTILS_SKIP_CONFIRMATION", raising=False)
    reqs: list = []
    _mock_azdo_client(monkeypatch, reqs)
    user = _User(action)
    result = _call(
        server._build_server(),
        "azdo_update_work_item",
        {"work_item_id": 660700, "state": "Active"},
        user=user,
        protocol=protocol,
    )
    assert not result.is_error
    assert [request.method for request in reqs] == sent
    assert len(user.prompts) == 1
    assert "state='Active'" in user.prompts[0]


def test_prompt_lists_every_operation_of_a_plan(monkeypatch):
    reqs: list = []
    _mock_azdo_client(monkeypatch, reqs)
    user = _User("decline")
    _call(
        server._build_server(), "azdo_apply_plan", {"plan": _LINKS_ONLY_PLAN}, user=user
    )
    assert "work_item:660380" in user.prompts[0]
    assert reqs == []


def test_invalid_plan_is_rejected_without_asking(monkeypatch):
    reqs: list = []
    _mock_azdo_client(monkeypatch, reqs)
    user = _User("accept")
    result = _call(
        server._build_server(), "azdo_apply_plan", {"plan": "items: []"}, user=user
    )
    assert result.is_error
    assert user.prompts == []
    assert reqs == []


def test_tools_tell_clients_which_ones_write():
    tools = _run(server._build_server().list_tools())
    writers = {tool.name for tool in tools if not tool.annotations.read_only_hint}
    assert writers == {fn.__name__ for fn in server.WRITE_TOOLS}
