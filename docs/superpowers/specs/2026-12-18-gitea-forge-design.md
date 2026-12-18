# Gitea forge support — design

Date: 2026-12-18. Status: draft, awaiting approval.

## 1. Goal

Let the factory run against a Gitea repository, as it already does for GitHub
and GitLab. Only `factory/bin/forge` learns about Gitea. `job`, the agents and
their permissions keep calling `forge` with the same subcommands and get the
same normalized JSON.

## 2. Approach

Add a `gitea` backend to `forge` that delegates to `gt`, the official Gitea CLI
(`gitea/cli`, v2.2.0 installed here). This mirrors the GitLab precedent
(`docs/superpowers/specs/2026-12-16-gitlab-forge-design.md`).

Rejected: raw REST through `gt api` (more code, no benefit, since `gt` has the
needed commands) and the Gitea MCP server (not scriptable from `job`).

`gt` is closer to `gh` than `glab` is. Most commands return the needed JSON
directly (`--json`), so fewer GitLab-style workarounds are needed.

## 3. Verified on the target server

Tested on 2026-12-18 against `git.media1.intra`, which reports Gitea **1.16.9**
at `/api/v1/version`, despite the `gt` README asking for a newer Gitea. A
throwaway private repository was created, exercised and deleted.

Works as needed:

| Need | Command |
|---|---|
| whoami | `gt api user --jq .login` |
| label create, idempotent | `gt label create NAME --color C --description D --force` (second run succeeds silently) |
| issue create | `gt issue create -t T -F - -l L --json number,url` |
| issue view | `gt issue view N --json number,title,body,author,state,url,labels,comments` |
| comments | `gt issue comment list N --json author,body`, same for `pr comment list`; the `comments` JSON field is only a count |
| issue label | `gt issue edit N --add-label A --remove-label B` |
| issue/pr comment | `gt issue comment N -F -`, `gt pr comment N -F -` (multiline body stays intact) |
| pr create | `gt pr create -H BR -B BASE -t T -F - --json number,url` (does not push) |
| pr view | `gt pr view N\|BRANCH --json …,draft,merged,head_sha` |
| pr list | `gt pr list -H BR -s open\|closed\|merged\|all --json number,url,state,draft,head` |
| merge with SHA pin | `gt pr merge N --squash --match-head-commit SHA --yes`; a wrong SHA gives an error naming both heads |
| issue close | `gt issue close N` |

State values are lowercase (`open`, `closed`, `merged`); `forge` maps them to
`OPEN|CLOSED|MERGED`.

Not working: **drafts on Gitea 1.16.9**. `pr create --draft` only prefixes the
title with `WIP: `. The `draft` field stays `false` and `pr ready` answers
"already ready".

## 4. Drafts

`gt pr ready --help` states that Gitea treats a pull request as a draft while
its title starts with `WIP:` or `[WIP]`. On 1.16.9 the `draft` JSON field stays
`false` for such a title and `gt pr ready` answers "already ready", so neither
can be trusted alone. `forge` therefore decides from the title, never from the
server version (this replaces the version probe first discussed):

- `draft` is true when the `draft` field is true **or** the title starts with
  `WIP:` or `[WIP]` (case-insensitive).
- `mr create --draft` passes `--draft` to `gt`.
- `mr ready` reads the pull request. If the title carries the prefix, it strips
  it with `gt pr edit --title`. Otherwise it calls `gt pr ready`, which is a
  no-op on a pull request that is not a draft and flips a native draft.

No `/api/v1/version` call, no threshold to maintain, same behaviour on old and
new servers.

## 5. Interface mapping

| `forge` | Gitea implementation |
|---|---|
| `whoami` | `gt api user --jq .login` |
| `issue view` | `issue view --json …` plus `issue comment list --json author,body`, merged into `comments[]` |
| `issue list` | `issue list -l -s -L 200 --json number,title,state,labels,…` |
| `issue create` | `issue create … --json number,url` |
| `issue label` | `issue edit --add-label/--remove-label` |
| `mr view` | `pr view REF --json …` plus `pr comment list`; REF is a number or a branch |
| `mr list` | `pr list -H -s --json number,url,…` |
| `mr create` | `pr create … --json number,url` |
| `mr ready` | per section 4: `pr edit --title` or `pr ready` |
| `mr comment` | `pr comment N -F -` |
| `mr merge` | `pr merge N --<method> --match-head-commit SHA --yes`, then re-read; exit 1 unless state is `MERGED` |
| `mr close` | `pr close N` |
| `label create` | `label create --force …` |

Unchanged forge rules: exit codes 0, 1 backend failure, 2 setup or usage;
multiline bodies are one argv element; pagination capped at 200; comments are
plain comments, never reviews that block; `--no-input` on every call so `gt`
never prompts; `mr merge` never uses `--admin` or `--auto`.

## 6. Install and config

- `factory/install` detects `gitea` when the `origin` host contains `gitea`,
  and accepts `--forge github|gitlab|gitea`. A self-hosted Gitea whose hostname
  does not say so (such as `git.media1.intra`) needs `--forge gitea`; the
  existing "not a forge I recognise" warning names that flag.
- Every `gt pr merge *` is denied in the agent permissions, next to the
  existing `gh pr merge *` and `glab mr merge *` rules.
- `FORGES` in `forge` gains `"gitea"`; `factory/config.json` stays unprotected
  at install time like today.
- `factory/labels` needs no change if it only calls `forge label create`.

## 7. Tests

Extend `tests/test_forge.py` with a fake `gt` that logs argv and returns canned
JSON, mirroring the existing `gh`/`glab` fakes. Cases: each subcommand's argv and
normalized output; both draft modes; merge refusal when state is not `MERGED`;
SHA mismatch propagates exit 1; multiline body is one argv element. Add a guard
that no agent prompt names `gt` directly. Gate stays static.

## 8. Open points

1. Auth for CI: `GITEA_TOKEN` plus `GITEA_CLI_HOST`; to be documented, not
   persisted.
2. `git clone` over HTTPS to `git.media1.intra` fails locally ("certificate uses
   insecure algorithm"). This does not affect `gt`, but job worktrees pushing to
   that host need working git transport (SSH or a fixed certificate).
   Out of scope for `forge`, but needed to use the factory there.

## 9. Out of scope

Forgejo (`fj`), the Gitea MCP, Gitea Actions integration for CI checks, and
reviews with inline comments.
