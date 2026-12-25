# AGENTS.md

- No code comments. Use names, structure and known patterns; the comment check enforces it.
- MCP: every write tool goes through the `_confirm_write` elicitation gate in `src/devops_utils/mcp/server.py`. SDK v2 validates elicitation schemas strictly, so `_confirm_schema` may only use primitive fields.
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
