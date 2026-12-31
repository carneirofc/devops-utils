# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.14.4] - 2026-12-31

### Changed

- The `qt` and `all` extras install `PySide6-Essentials` instead of the full
  `PySide6`, which also brought WebEngine, PDF, 3D and charts that the UI does
  not use. On Linux x86_64 an install with only the `qt` extra takes about
  240 MiB instead of 650 MiB.
- The lock moved to mcp 2.4, httpx 0.29, pydantic 2.14, cryptography 51,
  PySide6 6.12, mypy 2.5, ruff 0.17.8 and current transitive releases, with the
  ruff and mypy pre-commit hooks to match. This changes the development
  environment only, not what the package requires.

## [0.14.3] - 2026-12-31

### Security

- `sanitize` masks every annotation on a Secret, except a short list of known safe
  keys from Kubernetes, Helm, Argo CD and cert-manager. Only the copy kept by
  `kubectl apply` used to be masked, so the copies of other tools, such as
  `kapp.k14s.io/original`, came out in clear text. Harmless annotations, such as a
  description, are now hidden too; their keys stay visible.
- `sanitize` masks the whole `annotations` of a Secret when it is a string or an
  array instead of a mapping.

## [0.14.2] - 2026-12-31

### Security

- `sanitize` masks a Secret at any depth of the document: in the `objects` of a
  `Template`, a top-level array, a watch event, a `ManifestWork` or an array
  inside `items`. Only the top of a document and `items` used to be searched, so
  the others came out unmasked.
- `sanitize` masks the `last-applied-configuration` annotation of any object,
  such as a `List` or a `Template`, when that copy contains a Secret. It used to
  be masked on Secrets only.

### Fixed

- `sanitize` masks the whole `data` or `stringData` of a Secret when it is a
  string or an array instead of a mapping, and accepts a `metadata` or
  `annotations` that is not a mapping. It used to crash on all of them.

## [0.14.1] - 2026-12-31

### Security

- `sanitize` also masks the items of a `kind: SecretList` that omit their own
  `kind`, the shape the raw Kubernetes API returns. They used to come out
  unmasked.

### Fixed

- The overwrite prompt of `sanitize` takes `Y`, `YES` and answers with
  surrounding spaces as yes. It used to accept them and then refuse to
  overwrite.

## [0.14.0] - 2026-12-31

### Security

- **The Azure DevOps client is read-only unless a change was approved.** Any
  request that is not a known read is refused before it is sent, unless it runs
  under an approval for that exact change: which work item, build or pull
  request, and how many creates. `DELETE` and endpoints this package does not
  use are always refused, and the token is only sent to the configured
  organization and its search host.
- Project, repository and type names are quoted as a single URL segment, so a
  crafted name can no longer reach a different endpoint.
- `sanitize` also masks Secrets inside a `kind: List` and the copy in the
  `last-applied-configuration` annotation. Both used to come out unmasked.
- `sanitize` refuses to overwrite its own input, also with `--force`.

### Added

- **Digests.** `azdo digest build|pipelines|item|backlog` and the matching
  `azdo_digest_*` tools answer a whole question in one compact, deterministic
  result: why a build failed, which pipelines are broken and since when, what a
  work item is about, and the state of a backlog.
- MCP tools carry read-only and destructive hints.

- **Arch package.** `packaging/arch/PKGBUILD` builds `devops-utils-git`;
  `scripts/package.sh` builds it from the checkout's committed HEAD (`-si` to
  install). The extras' packages are `optdepends`.
- **Comment check.** `scripts/check_comments.py` fails when a Python file gains
  comments beyond `scripts/comment_baseline.json`; it runs in CI and pre-commit.
  Ruff also bans `click` outside `cli/` and the removed `mcp.server.fastmcp`.
- More badges at the top of the README.
- Screenshots in the README, rendered from real CLI runs on invented data by
  `scripts/screenshots/capture.py`.

### Changed

- **Breaking for Python callers:** the write functions in
  `devops_utils.agent.tools` and `devops_utils.core.azure_devops` raise
  `WriteNotApprovedError` outside `approved_writes(...)`. The CLI and MCP server
  behave as before.
- Requests reuse one connection pool per process, listings fetch only the fields
  they return, and independent reads run in parallel, four at a time.
- Reads honour `Retry-After` and are retried when throttled. Writes are sent
  once; a write that gets no answer is reported as possibly applied.
- The bulk-plan review shows descriptions, area and iteration paths, comment
  text and link notes. The MCP prompt lists every operation of a plan.
- `azdo` failures print one line instead of a traceback.

### Fixed

- **MCP writes prompt again on current clients.** Protocol 2026-07-28 removed the
  channel `ctx.elicit` used, so every write came back `blocked` without asking
  anyone. The confirmation is now an SDK resolver, which works on old and new
  clients.
- Listing more than 200 work items failed because the API takes 200 ids per
  request; ids are now sent in batches, and items deleted meanwhile are skipped.
- An expired token could look like an empty result, because the sign-in page was
  read as data. It is now an error that names the token.
- Adding tags could drop a tag someone else added at the same moment. The patch
  now applies only to the revision that was read.
- A bulk item that was created but failed in a later step was reported without
  its id, so a re-run created a duplicate. The result now carries the `id` and
  `partially_applied`.
- `type`, `tags` and `parent` on a bulk update were previewed but never applied;
  the review now warns about them.
- Unquoted dates in a YAML plan crashed `azdo apply`.
- **Bulk apply: links/comments-only updates work.** A plan item with `id` and
  only `links` and/or `comments` (no field changes) failed with
  `ValueError: nothing to update` in `devops-utils azdo apply` and the
  `azdo_apply_plan` MCP tool. It now skips the field patch and sends the links
  in one patch and each comment. An update with no fields, links or comments is
  rejected at validation, before the confirmation prompt.
- **MCP write tools return the confirmation gate's status instead of a bare
  tool error.** When elicitation is unavailable or declined, a write tool whose
  result is a list (`azdo_apply_plan`) answered `{"status": "blocked"}` or
  `"cancelled"`, which failed the MCP server's output-schema validation and
  surfaced only as "Error executing tool azdo_apply_plan". Gated tools now declare the
  status mapping in their output type.

## [0.13.0] - 2026-10-09

### Added

- **Env-file credentials.** The CLI and MCP server load the first existing
  env file of `$DEVOPS_UTILS_ENV_FILE`, `./.env.devops-utils`, or
  `~/.devops-utils.env` at start-up — no `setx`/`$env:` juggling on Windows,
  and GUI-launched MCP servers finally see the settings. Real environment
  variables win, files are never merged, only `AZURE_DEVOPS_*` keys are read,
  and an org URL from a file is ignored unless the token comes from the same
  file, so a cloned repo can't redirect your token.
- **Shell-neutral output for `devops-utils azdo`.** `-o id` prints bare ids,
  `--select PATH` (repeatable, `/`-separated, e.g.
  `fields/Microsoft.VSTS.Scheduling.TargetDate`) projects the result, and
  `-o raw` prints selected scalars unquoted — the common `jq` recipes now work
  unchanged in PowerShell and cmd.
- **Multi-file skills.** A bundled skill may be a directory with `SKILL.md`
  plus reference files; `setup skills` and the plugin tree install them all.
- **Windows CI.** The test suite runs on `windows-latest` as well as Ubuntu.
- `setup mcp` warns when `uvx` (or `devops-utils-mcp` with `--no-uvx`) is not
  on `PATH`; `setup env` says where to save the filled-in file.

### Changed

- **Work-items skill split for progressive disclosure.** The 1,000-line
  `azure-devops-work-items` skill is now a ~320-line `SKILL.md` (config,
  Windows notes, write gate, hierarchy rules, return shape) plus five
  `reference/` files loaded on demand; examples come in bash and PowerShell 7
  and no longer need `jq`.
- **Skill descriptions** now state what each skill does and when to use it,
  so they trigger more reliably.
- **Subagents** all declare a model (`azdo-build-analyst`: sonnet,
  `azdo-repo-analyst`: haiku), stop with a setup hint when the MCP tools or
  credentials are missing, and give a fixed reply shape.

## [0.12.0] - 2026-10-04

### Added

- **`devops-utils-tui` and `devops-utils-qt` console scripts.** The terminal
  and Qt front ends now install as their own entry points.
- **User guide.** Five task-oriented pages under `docs/guide/` — install and
  credential setup, an Azure DevOps CLI cookbook (finding work, changing work,
  diagnosing failed pipelines, repo search, `jq` recipes), bulk plan files with
  worked examples, manifest sanitizing with before/after output, and wiring the
  tools into an AI agent (setup, MCP, skills, subagents, plugin, tracker
  config). The site's landing page now points at them.
- **GitHub Pages docs pipeline.** `.github/workflows/pages.yml` builds the
  Sphinx site on every push to `master` that touches `docs/`, `src/`, or
  `pyproject.toml` and deploys it to
  <https://carneirofc.github.io/devops-utils/> via `upload-pages-artifact` /
  `deploy-pages`. The build runs with `-W`, so a broken cross-reference or an
  unparseable docstring fails CI instead of shipping.
- **Generated API reference.** `sphinx.ext.apidoc` renders the `devops_utils`
  package tree into `docs/api/` at build time (git-ignored), and the agent
  guides under `docs/agents/` are now part of the site via `myst-parser`.

### Changed

- **Features and User Stories framed as user value everywhere.** The
  work-items skill adds a value check (who benefits, the *so that*,
  user-observable acceptance criteria) before any Feature/Story is proposed
  and treats Epics as outcomes; read-side skills and the work-item analyst
  summarise by user value and flag stories without a benefit or acceptance
  criteria; the tracker template routes user-facing issues to User Stories;
  `setup-issue-tracker` no longer suggests a "<repo> backlog" Epic; and the
  bulk-plan examples and tool docstrings model value-first titles.
- **Dependencies upgraded; MCP SDK v2.** All locked dependencies were
  upgraded. The `mcp` extra now requires `mcp>=2`, and the server uses
  `MCPServer`/`Context` from `mcp.server.mcpserver` instead of the removed
  `mcp.server.fastmcp`. Dev tool floors were raised (ruff 0.16, mypy 2.3,
  pytest 9, bandit 1.9, pre-commit 4.6), and the pre-commit hooks and GitHub
  Actions were bumped (`checkout@v7`, `setup-uv@v10.2.0`,
  `upload-pages-artifact@v5` with `include-hidden-files`, `deploy-pages@v5`).
  A follow-up refresh moved the lock to mcp 2.3, mypy 2.4, ruff 0.16.10 and
  current transitive releases, with the ruff and mypy pre-commit hooks to
  match.
- **CI runs `pytest`.** The lint workflow now runs the test suite.
- **README slimmed to a front door.** Install, a short tour of representative
  commands, and a table linking each published guide; the long-form Azure
  DevOps, plan-file, setup and plugin sections now live in the docs site
  instead of being duplicated here.

### Fixed

- **`devops-utils-mcp` works with `mcp` 2.x.** Before this, a fresh install
  resolved `mcp` 2.x and the server exited at startup, claiming the `mcp`
  extra was missing.
- **pre-commit mypy hook passes.** It now installs `click`, so the
  `click.confirm` return type is no longer `Any`.
- **Sphinx build no longer errors out.** `intersphinx_mapping` used the
  pre-Sphinx-1.7 keyless form, which modern Sphinx rejects outright; `language
  = None`, `html_theme_path`, and the missing `_static/` directory were also
  cleaned up. Google-style docstrings now render correctly via
  `sphinx.ext.napoleon`.

## [0.11.0] - 2026-08-04

### Added

- **`parent` filter on work-item list/search.** `azdo list` / `azdo search`
  (CLI `--parent ID`, tools/MCP `parent: int | None`) filter to the direct
  children of a work item via WIQL `[System.Parent]` (Services / Server
  2019.1+), so an Epic's or Feature's backlog is one query away.
- **`setup tracker` records repo defaults.** New `--org-url`, `--parent-epic`,
  `--area-path`, and repeatable `--default-tag` options render a
  "Defaults for this repo" table into `docs/agents/issue-tracker.md`, plus
  ready-to-paste create/query flag fragments, so agents create new items under
  the right Epic/area with the default tags and scope their searches the same
  way. Unset values render readable fallbacks.
- **`setup-issue-tracker` skill.** A prompt-based, guided setup flow: asks the
  user for org URL, project, parent Epic, Area Path, default tags, and done
  state — validating each against the live Azure DevOps organization
  (listing real Epics, area paths, and tags to choose from) — then writes the
  tracker config via `devops-utils setup tracker` and verifies it with the
  documented pending-issues query.
- **`azure-devops-find-workitems` skill.** Query recipes for locating work
  items by type, tags, parent, and area path — pending-issues queries scoped
  by the repo's tracker defaults, Epic backlog walks via `--parent`, triage
  queues by tag, and empty-result troubleshooting.

### Changed

- **`azure-devops-work-items` skill** documents the new `parent` filter on
  list/search.

## [0.10.0] - 2026-08-03

### Added

- **`setup` asks before overwriting, one item at a time.** Any target that
  already exists — skill, subagent, env scaffold, tracker doc, plugin manifest,
  or the `mcpServers.devops-utils` entry — now prompts on stderr with
  `[y]es / [n]o / [a]ll / [q]uit / [d]iff`, where `d` prints a unified diff of
  the bundled version against yours before you decide. A file identical to the
  bundled copy is reported as `same` and never prompts. `a`/`q` carry across the
  rest of the run, including the steps `setup all` chains together.
- **`--yes`/`-y` on every `setup` sub-command**, an alias for `--force`: answer
  yes to all overwrite prompts.

### Changed

- **Unattended `setup` runs keep existing files instead of erroring.** With no
  terminal (CI, a pipe) or with `DEVOPS_UTILS_SKIP_CONFIRMATION` set, setup
  reports why it stopped asking, keeps every existing file, and exits 0 — the
  same outcome as before this release. Pass `--force`/`--yes` to refresh them.

## [0.9.0] - 2026-07-31

### Changed

- **`setup mcp` writes the `uvx` launcher by default.** The registered
  `mcpServers` entry is now `uvx --from "devops-utils[mcp]" devops-utils-mcp`
  (zero-install; only `uv` must be present) instead of the bare
  `devops-utils-mcp` console script. `--no-uvx` restores the on-`PATH` entry
  for installed-package setups.
- **`setup all` no longer registers the MCP server by default.** The skills
  drive everything through `uvx`, so most setups need no server entry;
  registration is opt-in via `setup all --with-mcp` (or `setup mcp`). A skip
  line in the output points at the flag.

### Added

- **Bulk work-item operations: `azdo apply` / `azdo_apply_plan`.** A
  declarative YAML/JSON *plan* — plan-level `project`, a `defaults` block, and
  an ordered `items` list — applies a whole batch of creates, updates, links,
  and comments in one go. Items without `id` are created (a requested `state`
  lands via a follow-up patch, so historical items can arrive `Closed`),
  items with `id` are updated, and `parent`/work-item link values accept
  `ref:<name>` pointing at an item created earlier in the same run, so a full
  Feature → User Story tree fits in one plan. The schema is deliberately
  loose: the free-form per-item `fields` map passes any field reference name
  through (`Custom.*` included) and unknown keys warn instead of fail. Clear
  human-in-the-loop window: the CLI prints every warning plus the full
  expanded operation list, then asks a single confirmation for the batch
  (`--dry-run` reviews only, `--yes`/`DEVOPS_UTILS_SKIP_CONFIRMATION` skip);
  on MCP the new `azdo_apply_plan` write tool is elicitation-gated like the
  rest. All of an item's links go out in a single JSON-patch request.
  Per-item results (`created`/`updated`/`failed`+error/`skipped`) stream to
  stdout (`--out` saves them); failures don't stop the batch unless
  `--stop-on-error`, dependents of a failed `ref` fail cleanly, and the exit
  code is non-zero if anything failed. Core in
  `core/azure_devops/bulk.py`; the `azure-devops-work-items` and
  `git-history-workitems` skills now document the plan flow.
- **New bundled skill: `git-history-workitems`.** Mines the repository's git
  history — commit messages, diffs, authors, tags — into per-year markdown
  Feature / User Story files under `docs/workitems/history/<year>/`. Commits
  are grouped into Features semantically (subsystem + goal, not temporal
  proximity). The skill asks the user which language to write the content in
  before reading any history, and each story records its **exhaustive** commit
  list (hash + verbatim subject) so every commit can be linked to its work
  item. Each item carries derived tags, `first_commit`/`last_commit`,
  implementation status, the author roster, an `assigned_to` pick, and an
  empty `azure_devops_id` slot so a later push via the
  `azure-devops-work-items` skill can create Features, parent their User
  Stories, link commits, and update instead of duplicating on re-runs. Ships
  in `setup skills` and in the Claude Code plugin
  (`devops-utils:git-history-workitems`); committed plugin tree regenerated.

## [0.8.1] - 2026-07-30

### Changed

- **Skill docs cover every settable work-item field.** The bundled
  `azure-devops-work-items` skill (and the `docs/agents/azure-devops.md`
  reference) gained a *Scheduling* section documenting the fields no named
  parameter reaches — `Microsoft.VSTS.Scheduling.StartDate`/`.TargetDate`
  (the Delivery Plans pair), `.DueDate`, `.FinishDate`, `.Effort`,
  `.StoryPoints`, `.OriginalEstimate`/`.RemainingWork`/`.CompletedWork`, plus
  `Microsoft.VSTS.Common.Priority`/`.Severity`/`.BusinessValue` — with their
  types, the ISO-8601 value format, and CLI + Python examples. Also: a
  per-kind example for every `link` kind (including the re-parent
  unlink/link pair), create-time area/iteration examples, a full
  "scheduled Epic → Feature → Story" walkthrough, and an explicit note that
  `--field NAME=VALUE` sends strings while the `fields` dict preserves JSON
  types. Committed plugin tree regenerated to match.
- **`uvx` is the documented default way to run the tools.** README leads with
  `uvx --from "devops-utils[azure]" devops-utils azdo …` (and
  `uvx --from "devops-utils[mcp]" devops-utils-mcp`) before `pip install`,
  covers `uv tool install` and the `uvx`-based `mcpServers` entry to use
  instead of the `devops-utils-mcp`-on-`PATH` one that `setup mcp` writes. The
  bundled skills (`azure-devops-work-items`, `azure-devops-research`) and the
  Azure DevOps tracker template say the same, so an agent whose `PATH` has no
  `devops-utils` knows to prefix its commands rather than give up. The extra is
  called out as mandatory in each spot.

## [0.8.0] - 2026-07-29

### Added

- **`azdo get --full`.** Adds `rev` and a `fields` map of every raw field, keyed
  by reference name, on top of the trimmed shape — the way to read
  `System.Description`, `Microsoft.VSTS.Scheduling.*` dates, or a `Custom.*`
  value without hand-rolling a REST call. Custom fields have been *writable*
  since 0.7.0 (`--field NAME=VALUE`) but not readable; that asymmetry is gone.
  Composes with `--relations`; both come out of the response body already
  fetched, so there is no extra request and no REST `fields=` selector (which
  the server rejects alongside `$expand`). `list`/`search` stay trimmed by
  design. Also `azdo_get_work_item(..., full=True)` on the MCP/agent tools.

### Fixed

- **`UnicodeEncodeError` on Windows when CLI output is redirected.** A piped or
  redirected stdout defaults to the ANSI code page (`cp1252`), so echoing a
  work-item title containing `←`/`→` — or the CLI's own `(dry run — not
  applied)` — crashed the command mid-write. stdout/stderr are now reconfigured
  to UTF-8 with `errors="backslashreplace"` (`devops_utils.core.encoding`), so
  unencodable characters degrade to an escape sequence instead of raising.
- **No shell preamble is needed for accented text.** The hardening now runs from
  the `devops-utils` console script *before* Click parses `argv`, so eager
  options (`--help`, `--version`) that print during parsing are covered too, and
  `devops-utils-mcp` hardens its stderr log channel (its stdout/stdin carry
  framed JSON-RPC that the MCP SDK owns and must stay byte-exact, so those are
  deliberately left alone). `sanitize` also pins `encoding="utf-8"` on its
  manifest read and write instead of inheriting the platform default — reading a
  UTF-8 manifest as `cp1252` silently mojibaked non-secret values and wrote the
  corruption back out. Together these replace the
  `PYTHONUTF8=1` / `PYTHONIOENCODING=utf-8` exports callers were using. (`chcp
  65001` was never part of the fix: a real Windows console writes through
  `WriteConsoleW` regardless of code page — only *redirected* streams ever
  crashed.)

  A `devops-utils` shim installed before this release has the old entry point
  baked in; re-run `uv tool upgrade devops-utils` (or `pip install -e .`) to
  pick up the pre-parse hardening.

### Changed

- **Write previews moved to stderr.** `azdo` write commands printed
  `About to write: {...}`, the `(dry run — not applied)` marker, and the
  `Apply this change?` prompt on stdout, ahead of the JSON result — so
  `azdo create … | jq` failed with `Invalid numeric literal` *after the write
  had already happened*, which invited double-creates on retry. stdout is now
  the JSON result and nothing else; `--dry-run` and a declined prompt leave it
  empty.

- **Skills and subagents now prescribe the `Epic → Feature → User Story`
  backlog pattern.** `azure-devops-work-items` gains a hierarchy section
  (create top-down with `parent`, never orphan a Feature/Story, per-process
  type mapping for Scrum/CMMI/Basic); `azure-devops-research` and
  `azdo-workitem-analyst` gain the read-side counterpart (walk `parent`/`child`
  relations, roll status up, flag hierarchy breaks). Plugin tree regenerated.

## [0.7.0] - 2026-07-28

### Added

- **Area path / iteration path support.** `azdo create`/`update` set
  `System.AreaPath`/`System.IterationPath` via `--area-path`/`--iteration-path`;
  `azdo list`/`search` filter by them (WIQL `UNDER`, matching the node and
  everything nested under it). Same params on the `azdo_*` MCP/agent tools.
- **Custom field support.** `azdo create`/`update` accept arbitrary
  process-/org-specific fields via repeatable `--field NAME=VALUE` (CLI) or a
  `fields` dict (`azdo_create_work_item`/`azdo_update_work_item`), keyed by
  field reference name.

### Changed

- **Work items now return `area_path` and `iteration_path`.** The trimmed
  work-item shape gains both fields, so callers can read an item's area/sprint
  instead of only filtering by them.
- Skills, subagent instructions, and docs updated for the new parameters; the
  `azure-devops-work-items` skill's human-in-the-loop section was also
  corrected — it still described seven gated MCP tools and an ungated CLI,
  both superseded in 0.6.0.

## [0.6.0] - 2026-07-28

### Added

- **CLI write confirmation.** `devops-utils azdo` write commands (`create`,
  `comment`, `tag`, `update`, `link`, `unlink`, `build-tag`, `pr-comment`,
  `attach`) now preview the pending change and prompt for confirmation before
  calling Azure DevOps. Use `--yes`/`-y` to skip the prompt or `--dry-run` to
  preview without applying; `DEVOPS_UTILS_SKIP_CONFIRMATION` also skips it.

### Changed

- **MCP write gate now covers all nine write tools.** `azdo_tag_build` and
  `azdo_comment_pull_request` previously bypassed the MCP human-confirmation
  gate; they're now wrapped the same as the other seven work-item writes.
  The shared `DEVOPS_UTILS_SKIP_CONFIRMATION` check moved to
  `devops_utils.core.confirmation` so the CLI and MCP server use one
  implementation.

## [0.5.0] - 2026-07-24

### Added

- **Claude Code plugin packaging.** The bundled skills and subagents now also
  ship as a plugin named `devops-utils`, so Claude Code lists them namespaced
  (`devops-utils:azure-devops-research`, `devops-utils:azdo-workitem-analyst`, …)
  instead of under bare names. A new `devops-utils setup plugin` command
  generates the committed plugin tree (`plugins/devops-utils/`) and a bundled
  marketplace (`.claude-plugin/marketplace.json`); install with
  `/plugin marketplace add carneirofc/devops-utils` then
  `/plugin install devops-utils@carneirofc`. The MCP server is deliberately not
  bundled (a plugin-scoped server would rename the `mcp__devops-utils__azdo_*`
  tools the agents call) — MCP stays wired via `setup mcp`.

### Changed

- `azdo-workitem-analyst` agent pinned to `model: sonnet` for predictable
  work-item research behavior regardless of the main conversation's model.
- Expanded the `azure-devops-research` and `sanitize-manifest` skills with
  concrete worked examples (CLI + Python calls with realistic inputs/outputs)
  to match the completeness of the `azure-devops-work-items` skill.

## [0.4.0] - 2026-07-22

### Added

- Bundled **Claude Code subagents** for read-only Azure DevOps research,
  installed by the new `devops-utils setup agents` subcommand (also part of
  `setup all`): `azdo-workitem-analyst` (work-item status, pending items,
  assigned-to-me, type/tag filters), `azdo-build-analyst` (pipeline
  definitions, run status, failure diagnosis), and `azdo-repo-analyst`
  (repo/file/code search). Sources: `src/devops_utils/agent/agents/*.md`.
- Build introspection tools across CLI/MCP/agent surfaces:
  `azdo_list_build_definitions` (`azdo definitions`), `azdo_get_build_timeline`
  (`azdo timeline` — stages/jobs/tasks with results, error/warning issues, and
  log ids), `azdo_list_build_logs` (`azdo logs` — log ids + line counts), and
  `azdo_get_build_log` (`azdo log` — plain-text content with optional
  `start_line`/`end_line` for tailing large logs).
- Work-item research filters: `tags` on list and search (AND semantics,
  repeatable `--tag`), `assigned_to` on search, and the WIQL `@Me` macro —
  `assigned_to="@Me"` / `--mine` — resolving "assigned to me" server-side
  without a configured email.
- Repository search tiers: `name_filter` on `azdo_list_repositories`
  (`azdo repos --name`), `azdo_find_repo_files` (`azdo files` — path-glob
  search via the Git Items API, no extension needed), and `azdo_code_search`
  (`azdo code-search` — content search via the Search extension; the cloud
  `almsearch` host is derived automatically and servers without the extension
  get a clear error pointing at the fallback).
- New skill `azure-devops-research` with read-only research playbooks (my
  pending items, build failure diagnosis, repo/file/code search) installed by
  `setup skills`.

## [0.3.0] - 2026-07-21

### Added

- Human-in-the-loop confirmation for work-item **write** tools on the MCP
  server: `azdo_create_work_item`, `azdo_comment_work_item`,
  `azdo_set_work_item_tags`, `azdo_update_work_item`, `azdo_add_work_item_link`,
  `azdo_remove_work_item_link`, and `azdo_add_work_item_attachment` now prompt
  the client for approval via MCP elicitation before mutating Azure DevOps.
  Declining returns a `cancelled` status without writing. When the client cannot
  prompt (elicitation unsupported / non-interactive), the write is **blocked**
  unless `DEVOPS_UTILS_SKIP_CONFIRMATION` is set to a truthy value
  (`1`/`true`/`yes`/`on`) to allow unattended automation. Read tools and the
  non-work-item writes (`azdo_tag_build`, `azdo_comment_pull_request`) are
  unaffected, as are the CLI and agent callables (already human/caller driven).

## [0.2.0] - 2026-07-20

### Added

- New `azdo link` kind `build`: reference a build (pipeline run) from a work
  item via `vstfs:///Build/Build/{id}` — needs only the build id, no
  project/repo. Read back by `azdo get --relations` and removable with
  `azdo unlink`.
- `azdo builds` / `azdo build` (CLI) and `azdo_list_builds` / `azdo_get_build`
  (MCP + agent callables): list and inspect builds (id, number, definition,
  status, result, branch) with definition/branch/status/result filters.
- `azdo build-tag` / `azdo_tag_build`: add tags to a build (builds have no
  comments; tags are the annotation mechanism).
- `azdo pr-comment` / `azdo_comment_pull_request`: post a comment thread on a
  pull request, or reply to an existing thread via `--thread`. Commit comments
  are documented as unsupported (Azure DevOps exposes no REST endpoint for
  them).

- `azdo create --parent <id>` / `azdo_create_work_item(parent=...)`: create a
  work item directly under a parent (e.g. a Task under a User Story) in one
  call.
- `azdo get --relations` / `azdo_get_work_item(relations=True)`: return the
  item's relations (parent/child, related, dependency, hyperlink, attachment
  and commit/PR/branch links) as trimmed `{kind, target, ...}` dicts.
- `azdo unlink` (CLI) / `azdo_remove_work_item_link` (MCP + agent callable):
  remove a reference using the same kind/value pairs as `link`, enabling
  re-parenting and link cleanup.

- `azdo update` (CLI) / `azdo_update_work_item` (MCP + agent callable): change
  an existing work item's state (close/resolve), assignee, title, or
  description.
- New `azdo link` kinds for hierarchy and dependencies: `parent`, `child`,
  `predecessor`, `successor` (native Azure DevOps relations, enabling
  wayfinder-style dependency maps).
- `devops-utils setup tracker`: writes an Azure DevOps
  `docs/agents/issue-tracker.md` + `triage-labels.md` into a target repo so
  mattpocock-style skills use Azure DevOps work items via `devops-utils azdo`
  instead of the default GitHub `gh` CLI. Bundled templates live in
  `src/devops_utils/agent/trackers/`.

### Changed

- CI: bump `actions/checkout@v4` → `@v5` and `astral-sh/setup-uv@v3` → `@v7`
  across the lint, security and deploy workflows, moving them onto Node 24 and
  clearing the Node 20 deprecation warnings.
- Pre-commit: bump hooks to match the project toolchain — `pre-commit-hooks`
  `v4.6.0` → `v6.0.0`, `ruff-pre-commit` `v0.6.9` → `v0.15.22`, `mirrors-mypy`
  `v1.11.2` → `v2.3.0`, and rename the deprecated `ruff` hook id to
  `ruff-check`. Aligns local formatting/linting with CI and fixes the version
  drift that let pre-commit-formatted code fail the CI `ruff format --check`.
