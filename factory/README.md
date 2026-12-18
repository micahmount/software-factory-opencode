# Static gate

`checks.sh` is the deterministic gate the factory runs before any reviewer and
again before approval. It lives in this repository (the **factory**) and checks a
**project**. It is static only: no network, no deploy, no host access. Anything
requiring runtime verification stays a human step under the project's own rules.

## Run

```bash
bash factory/checks.sh                                    # default project: ../project
FACTORY_PROJECT=/path/to/project bash factory/checks.sh   # explicit project
```

Exit `0` = all checks passed, `1` = at least one check failed. Each check prints
`PASS`, `FAIL`, or `SKIP` with a one-line summary. A missing project is an
immediate failure.

## Dependencies

| Tool | Status | Purpose |
|------|--------|---------|
| `python3` + PyYAML | required | parse YAML/JSON, cross-file assertions |
| `pyyaml==6.0.2` | required | pinned YAML parser dev dependency installed from `requirements-dev.txt` |
| `bash` | required | `bash -n` on shell syntax |
| `shellcheck` | optional | lint on changed shell |

If `shellcheck` is absent the lint check is skipped. Set
`FACTORY_REQUIRE_SHELLCHECK=1` to make its absence a failure (recommended for a
factory host or CI).

## What it checks

| Check | What it catches |
|-------|-----------------|
| Shell syntax | `bash -n` on every `*.sh` in the project, plus shell blocks found in YAML (`*.sh` write files, shell shebangs, string `runcmd` entries) |
| YAML | parse failure in every tracked `*.yaml` / `*.yml` — malformed config that fails silently |
| JSON | parse failure in every tracked `*.json` |
| Lint | `shellcheck` on changed shell only — quoting, unset variables, the usual classes of bugs |

The gate is intentionally project-agnostic. Assertions that depend on one
project's file layout do not belong here; they can be added later as a
per-project config.

## Lint scoping

Projects carry legacy shellcheck warnings. Failing on all of them would keep the
gate red forever, so lint is enforced only on **changed shell**, measured with
`git -C "$FACTORY_PROJECT"` against `FACTORY_BASE` (default `trunk`):

- changed `*.sh` files in the project, and
- embedded shell blocks whose content differs from that base version.

Pre-existing findings print as advisory and do not fail the gate. A config-only
edit to a cloud-init file does not turn that file's legacy shell warnings into
failures.

## Environment

| Variable | Default | Meaning |
|----------|---------|---------|
| `FACTORY_PROJECT` | `../project` beside this repo | project to check |
| `FACTORY_BASE` | `trunk` | branch in the project used for lint scoping |
| `FACTORY_REQUIRE_SHELLCHECK=1` | unset | fail when shellcheck is not installed |

## Proving the gate works

Green against a real project:

```bash
FACTORY_PROJECT=/path/to/project bash factory/checks.sh    # expect exit 0
```

Red on a deliberately broken **copy** of a project (do not damage the working
tree):

```bash
rm -rf /tmp/gate-fixture && cp -a /path/to/project /tmp/gate-fixture
FACTORY_PROJECT=/tmp/gate-fixture bash factory/checks.sh
printf '\nif [[\n' >> /tmp/gate-fixture/path/to/script.sh   # shell syntax: expect FAIL
FACTORY_PROJECT=/tmp/gate-fixture bash factory/checks.sh
```

The broken-file path above is illustrative; pick a real `*.sh` in the project.

## Ported factory spine

| Path | Role |
|------|------|
| `bin/job` | State machine, GitHub side effects, cost accounting, session IDs |
| `bin/gate` | Runs the main checkout's `checks.sh` in the job worktree; checks protected paths |
| `bin/route` | Maps intake's risk/surfaces to reviewers and `anthropic/...` models |
| `config.json` | Concurrency, labels, routing, ports and price reference |
| `dashboard.html` | Reads `jobs/<id>/job.json` |

Costs come from OpenCode's session database (`~/.local/share/opencode/opencode.db`,
overridable with `OPENCODE_DB`). The orchestrator records each subagent's
`sessionID` with `job session <job> <name> <id>`; the job header in the first user
prompt is a fallback for older jobs. No Claude transcript parsing is involved.

There is no builder stop hook: the gate always runs after the build, before any
reviewer, and again before an approved PR merges.

## Approver decision and merge

The approver reads the spec, evidence, gate and reviews, then writes `APPROVE` or
`ESCALATE` to `decision.md`. `APPROVE` means the factory merges the PR with no
human looking: `job merge` syncs with the base branch, re-runs the gate, pushes,
readies a draft PR, calls `factory/bin/forge mr merge` with `config.json`'s
`merge_method`, deletes the merged branch and moves the job to `merged`. A
conflict, failed gate or failed merge moves the job to `needs-human` with the
reason.

`ESCALATE` is for failed acceptance criteria and the approver's explicit
high-risk list — money/access/identity, deploy/CI/hosting, schema or production
data changes, dependencies, and product or business decisions. The orchestrator
readies the PR, posts the decision and labels the issue `factory:needs-human`.
A person can then give feedback with `job feedback` or merge the PR by hand.

## Forge

`factory/config.json` records the project's forge as `"forge": "github"`,
`"forge": "gitlab"` or `"forge": "gitea"`; the default is `github`. One project
has exactly one forge, and every script and agent reaches it through
`factory/bin/forge` — nothing in the factory calls `gh`, `glab` or `gt` directly.

`factory/install` detects the forge from the `origin` remote: a host containing
`gitlab` selects gitlab, one containing `gitea` selects gitea, one containing
`github` selects github, and anything else falls back to github with a warning.
For a self-hosted forge whose hostname does not say so (such as
`git.example.intra`), re-run the installer with `--forge gitlab` or
`--forge gitea`.
Authentication stays with the CLI: `gh auth login` for GitHub, `glab auth login`
for GitLab (`glab auth login --hostname gitlab.example.com` for a self-hosted
instance) and `gt auth login --host https://gitea.example.com` for Gitea. In
CI, `gt` reads `GITEA_TOKEN` plus `GITEA_CLI_HOST` and persists nothing.

Two GitLab quirks are handled inside `factory/bin/forge`:

- `glab mr note create` defaults to resolvable comments, which would block the
  merge on projects requiring threads resolved, so `forge` always passes
  `--resolvable=false`. The subcommand is marked experimental upstream.
- `glab mr merge` is always called with `--auto-merge=false` so nothing queues,
  and `forge` re-reads the MR afterwards, failing unless its state is already
  `merged`.

Gitea quirks handled inside `factory/bin/forge` (it calls `gt`, the official
Gitea CLI, with `--no-input` so nothing prompts):

- A draft is a `WIP:` or `[WIP]` title prefix: Gitea 1.16 leaves `gt`'s `draft`
  field false and `gt pr ready` reports "already ready". `forge` therefore reads
  the title, and `mr ready` strips the prefix with `gt pr edit --title`.
- `gt issue view --json comments` is only a count, so the comment text comes
  from a second call, `gt issue comment list`.
- `gt pr merge` is called with `--match-head-commit`, never `--admin` or
  `--auto`, and `forge` re-reads the pull request, failing unless it is merged.
- `factory/labels` needs no change: it goes through `forge label create`, which
  is idempotent (`gt label create --force`).
- Worktrees push over git, so the host must be reachable by SSH or have a
  certificate git accepts; `gt` itself does not need this.

Labels live on the forge, so re-run `factory/labels` after changing it.
Existing installations without the `forge` key keep working as GitHub. To move
a project to GitLab, set `"forge": "gitlab"` in `factory/config.json`, run
`glab auth login` and re-run `factory/labels`; for Gitea, set `"forge": "gitea"`
and run `gt auth login` first. Warning: `factory/install --force`
replaces `factory/config.json`, so customised `merge_method`, `labels` or
`concurrency` edits are lost, and a plain re-install is refused while the
factory is already installed; reserve `--force` for refreshing harness files.

## Install and labels

`factory/install <project>` drops the port into another git checkout. It will
not overwrite an existing installation without `--force`, and it writes
`.opencode/opencode.json` when the project already has a root `opencode.json`.
`factory/labels` creates/updates the three labels named in `config.json`.

### Verify an installation

Run these from the target project, with a server rooted there:

```bash
opencode debug agents
opencode api get /api/command --param 'location[directory]=/absolute/path/to/project'
FACTORY_PROJECT=. FACTORY_BASE=main bash factory/checks.sh
```

Expect eight factory subagents (`intake`, `spec-writer`, `builder`, the four
reviewers and `approver`) and a `factory` entry in the command list. Set
`base_branch` in `factory/config.json` to the project's real base branch, and
pass the same value as `FACTORY_BASE`, before the first run.

Slash commands expand in the TUI. `opencode run '/factory status'` sends the
literal text, so the agent has to discover the prompt file itself; start
`opencode` in the project and use `/factory run` there.
