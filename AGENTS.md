# AGENTS.md

- No code comments. Use names, structure and known patterns; the comment check enforces it.
- Azure DevOps writes: the client refuses them unless they run under `approved_writes`. A new write needs an entry in `core/azure_devops/policy.py`, a scope in `agent/approvals.py`, and a case in `tests/test_write_policy.py`. Never retry a write.
- MCP: every write tool goes through the `_confirm_write` elicitation gate in `src/devops_utils/mcp/server.py`. It asks through a `Resolve(...)` resolver; `ctx.elicit` does not work on protocol 2026-07-28. SDK v2 validates elicitation schemas strictly, so `_confirm_schema` may only use primitive fields.
- Skill and subagent sources are in `src/devops_utils/agent/`; `plugins/devops-utils/` is generated. After changing a source (ruff also reformats Python blocks in `.md` files), run `uv run devops-utils setup plugin --force`.
- `check()` in `packaging/arch/PKGBUILD` lists only test files that need no optional extra: drop a file from it when it starts importing one.
- Issues live in GitHub Issues, not Azure DevOps: `docs/agents/issue-tracker.md`, labels in `docs/agents/triage-labels.md`.

## Before you finish

```bash
uv sync --all-extras --dev
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run bandit -r src
uv run python scripts/check_comments.py
uv run pre-commit run --all-files
```
