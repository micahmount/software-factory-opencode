# GitLab forge support: one `forge` boundary in front of `gh` and `glab`

Status: design, awaiting implementation plan
Date: 2026-12-16
Scope: the factory currently works only against GitHub because every script and
agent prompt speaks `gh`. This spec adds a single internal boundary,
`factory/bin/forge`, so a factory-managed project can live on gitlab.com or on
a self-hosted GitLab instance, one forge per project. GitHub keeps working
exactly as it does today.

## 1. Outcome

A project installed with `factory/install` gets a `factory/config.json` that
records its forge (`github` or `gitlab`). Everything above that line — the
state machine in `factory/bin/job`, the label setup, the agent prompts, the
OpenCode permissions — uses one vocabulary that belongs to neither forge:

```
forge issue view 12          → normalized JSON
forge mr create --draft …    → normalized JSON
forge mr merge 34            → merges immediately or fails with the reason
```

Only `factory/bin/forge` knows whether `gh` or `glab` runs underneath. The
factory must not ship a second abstraction over the same thing, and agents must
never call `gh` or `glab` themselves.

Success criteria:

1. `python3 -m unittest discover -s tests -v` and
   `FACTORY_PROJECT=. FACTORY_BASE=main bash factory/checks.sh` stay green.
2. The existing GitHub workflow (intake → build → drafts PR → review →
   `job merge`) behaves identically for a `forge: github` project.
3. A `forge: gitlab` project can run the same workflow end to end against
   gitlab.com or a self-hosted instance, including comment markers, label
   transitions, draft MRs and immediate merge.
4. No agent prompt, permission rule or script other than `factory/bin/forge`
   mentions `gh` or `glab`.

## 2. Decisions

| # | Decision | Reason |
|---|---|---|
| D1 | Forge selected by an explicit `"forge"` key in `factory/config.json`, auto-detected at install time from the `origin` remote and overridable with `--forge github\|gitlab` | One forge per project, no runtime guessing, no ambiguity when a job is in flight |
| D2 | A new `factory/bin/forge` command with neutral subcommands and a normalized JSON schema; backends are `gh` and `glab` | The provider must be a detail of one file, not of the whole state machine |
| D3 | Authentication stays entirely with `gh auth` / `glab auth login`; the factory config stores no tokens and no host | Avoids a second source of truth that can drift from the git remote |
| D4 | `forge mr merge` never uses auto-merge; it merges immediately, re-reads the state, and fails when the forge refused | A pipeline-gated auto-merge would leave a job "merged" in `job.json` while the MR is still open |
| D5 | `forge` is Python 3, like `factory/bin/job`, `gate` and `labels`; no `jq` | Consistent with the rest of `factory/bin`, no new runtime dependency, JSON handled by the standard library |
| D6 | `job.json` keeps its `pr` key and the `PR` column of `job summary` | Renaming persisted state would force a migration of in-flight jobs for a cosmetic gain |
| D7 | `merge_method` is read by `forge` only | A single reader, so `job` and `forge` cannot disagree |
| D8 | Unrecognised forge values and missing backends are setup errors (exit 2), backend failures are job failures (exit 1) | The two need different reactions: fix the install, or escalate the job |

## 3. Architecture

```
.opencode/commands/factory.md      .opencode/agents/*.md
        │                                  │
        └──────────► factory/bin/job ◄─────┘   (state machine, Python)
                          │
                factory/labels, factory/install
                          │
                  factory/bin/forge        (the only forge-aware code)
                     │            │
                   gh(1)        glab(1)     (plus git, already used by gate/job)
```

`forge` resolves the project from the current working directory, exactly like
`gh` and `glab` do; it never passes an explicit repo unless the caller gives
one (`factory/labels OWNER/REPO`). All callers already run with the project
checkout as cwd, so this changes nothing about how `job` locates the repo.

`factory/checks.sh` and `factory/bin/gate` are untouched: they use `git` and
nothing else.

## 4. Configuration and detection

### 4.1 Config key

```json
{
  "forge": "github",
  ...
}
```

Accepted values: `github`, `gitlab`. `CONFIG.get("forge", "github")` keeps
existing installations working with no migration. Any other value is a setup
error, never a silent fallback: `forge` stops with
`forge: unknown forge "gitlab.example" in factory/config.json (expected github or gitlab)`.

### 4.2 Detection at install

`factory/install` reads the target's `origin` URL after copying the factory:

```
git -C <target> remote get-url origin
```

| Remote host | Written `forge` |
|---|---|
| `github.com` | `github` |
| `gitlab.com`, or any host whose name contains `gitlab` | `gitlab` |
| anything else (GitHub Enterprise, self-hosted GitLab under a neutral name) | `github` plus a warning naming the line to edit |

`--forge` always wins over detection, whatever the host looks like; it is the
declared value, detection is only a default.

URL forms to handle: `git@host:group/repo.git`, `ssh://git@host/group/repo`,
`https://host/group/repo.git`, `http://`, `git://`. A target with no `origin`
remote is treated like the unrecognised case.

Two flags:

- `--forge github|gitlab` forces the value (the escape hatch for a self-hosted
  instance with a neutral hostname);
- the warning is explicit and actionable:

  ```
  install: origin host git.example.org is not a forge I recognise;
  install: wrote "forge": "github" in factory/config.json — edit it to "gitlab" for a self-hosted GitLab, or re-run with --forge gitlab
  ```

Detection writes the key into the `factory/config.json` that `install` just
copied; it never edits an existing project config that `install` preserved.
`install --force` still replaces `factory/config.json` wholesale — this is
existing behaviour and it is documented, not changed (see 9.3).

Detection belongs to `install` rather than to `job` for a second reason:
`factory/config.json` is in `protected_paths`, so the gate rejects any job
branch that tries to change the forge. Picking it at install time is the only
place where the choice is legitimately made.

### 4.3 Why no `forge.host`

`glab` already derives the instance from the git remote and keeps credentials
per host via `glab auth login --hostname gitlab.example.com`. A host in the
factory config would be a second truth that can disagree with the remote.

## 5. The `forge` interface

Python 3, stdlib only, reads `factory/config.json` from its own location, one
long flag per concept (`glab` reuses `-b` for `--target-branch`, so `forge`
never exposes short flags). Errors go to stderr prefixed `forge: `.

### 5.1 Subcommands

```
forge whoami                                        → login on stdout
forge issue view <n>                                → issue JSON
forge issue list [--label L] [--state open|closed|all] → array of issue JSON (paginated)
forge issue comment <n> --body TEXT
forge issue create --title T --body B [--label L]... → {"number":…,"url":…}
forge issue label <n> [--add L[,L]] [--remove L[,L]]
forge mr view <n|branch>                            → merge request JSON
forge mr list [--head BRANCH] [--state open|closed|merged|all] → array of {"number","url"}
forge mr create [--draft] --title T --body B [--base B] [--label L]... → {"number":…,"url":…}
forge mr ready <n>
forge mr comment <n> --body TEXT
forge mr merge <n> [--method squash|merge|rebase]
forge mr close <n>
forge label create --name N --color C --description D [--repo R]
```

`--method` defaults to `config.merge_method`; an unknown method is exit 2.
`mr create` uses the current branch and defaults `--base` to
`config.base_branch`; it never pushes (both `job` and `builder` push
themselves). Comma-separated label arguments are split and the flag repeated,
because `job` passes `f"{LABELS['queue']},{waiting}"`.

### 5.2 Normalized schema

One shape for both forges. The factory reads these fields and nothing else, so
`forge` deliberately drops the rest of each API payload instead of relaying it.

```json
{
  "number": 12,
  "title": "Add a subtract function",
  "body": "…",
  "author": "alice",
  "state": "OPEN",
  "url": "https://gitlab.example.com/group/project/-/issues/12",
  "labels": ["factory"],
  "comments": [
    {"author": "bob", "body": "…", "createdAt": "2026-12-16T10:00:00Z"}
  ]
}
```

- `state` is always `OPEN`, `MERGED` or `CLOSED`, mapped from GitHub
  (`OPEN`/`CLOSED`, `MERGED` for pull requests) and GitLab
  (`opened`/`merged`/`closed`).
- `author` is a plain login string, not a nested object.
- A merge request additionally carries `"draft": true|false`.
- `labels` is a list of names, whatever the backend returns (GitLab may return
  strings or objects with `name`; the normalizer accepts both).
- `mr list` returns only `{"number", "url"}` entries, which is all `job` uses.
- `issue create` and `mr create` return `{"number", "url"}`.

### 5.3 Exit codes and errors

| Code | Meaning | Message |
|---|---|---|
| 0 | success | requested output only |
| 1 | the backend failed | `forge: <backend stderr>`, one line first |
| 2 | setup or usage error | unknown `forge` value, missing `gh`/`glab` on `PATH`, unknown flag, unknown `merge_method` |

`job.run(check=True)` turns any non-zero exit into `Refused`, so a missing
`glab` surfaces as an escalated job whose reason names the missing binary —
acceptable, because the alternative (swallowing it) is worse.

`FACTORY_DEBUG=1` makes `forge` echo the delegated command to stderr
(`forge: glab mr merge 34 --squash --auto-merge=false --yes`). Without it,
stderr stays clean, so job logs stay readable.

## 6. Backends

Two translation tables plus two normalizers in one file.

| `forge` | GitHub (`gh`) | GitLab (`glab`) |
|---|---|---|
| `whoami` | `api user --jq .login` | `api user --jq .username` |
| `issue view` | `issue view N --json number,title,body,author,state,url,labels,comments` | `issue view N --output json` + notes from `api projects/:fullpath/issues/N/notes --paginate` |
| `issue list` | `issue list --label L --state open --limit 200 --json number,title,state,url,labels` | `issue list --label L --per-page 100 --page N --output json` (open is the default) |
| `issue comment` | `issue comment N --body TEXT` | `issue note N --message TEXT` |
| `issue create` | `issue create --title T --body B --label L` | `api projects/:fullpath/issues -X POST -f title= -f description= -f labels=` then read `web_url` |
| `issue label` | `issue edit N --add-label L --remove-label L` | `issue update N --label L --unlabel L` |
| `mr view` | `pr view N --json number,title,body,author,state,isDraft,url,labels` | `mr view N --output json` |
| `mr list` | `pr list --head B --state open --json number,url` | `mr list --source-branch B --output json` |
| `mr create` | `pr create --draft --title T --body B --base B --label L` | `mr create --draft --title T --description B --target-branch B --label L --yes --push=false` |
| `mr ready` | `pr ready N` | `mr update N --ready --yes` |
| `mr comment` | `pr comment N --body TEXT` | `mr note create N --message TEXT --resolvable=false` |
| `mr merge` | `pr merge N --squash\|--merge\|--rebase` | `mr merge N --squash\|--rebase --auto-merge=false --yes` (merge commit: no flag) |
| `mr close` | `pr close N` | `mr close N` |
| `label create` | `label create N --force --color C --description D` | `label list --output json -P 100` then `label create --name N --color C --description D` if absent |

State filters are the one place where the two CLIs disagree on shape, so they
are mapped explicitly: `--state open` is the default on both sides (GitHub
`--state open`, GitLab no flag); `--state closed` is `--state closed` against
GitHub and `--closed` against GitLab; `--state all` is `--state all` and
`--all`. `job` only ever asks for open.

### 6.1 GitLab pitfalls handled here, not in callers

1. **Immediate merge.** `--auto-merge=false` always, then re-read the MR. If
   the state is not `merged`, `forge` exits 1 with the MR's merge status in the
   message and `job merge` escalates through its existing `fail()` path.
2. **Draft.** GitLab exposes `draft` (and a `Draft:` title prefix), GitHub
   exposes `isDraft`; the normalizer emits `draft`, and `job` tests only that.
3. **Comments that block merges.** `glab mr note create` defaults to
   `--resolvable=true`. On a project requiring all threads resolved, a factory
   status comment would block its own merge, so `--resolvable=false` is always
   passed. The subcommand is marked experimental upstream; the exposure is
   confined to one backend function and one test.
4. **System notes.** The GitLab notes endpoint returns system notes (label
   changes, assignment, closes). `forge` drops every note with `system: true`,
   otherwise `issue.md` fills with noise and `replied_since_question` counts an
   operator's label change as an answer.
5. **Pagination.** `glab issue list` defaults to 30 per page; `forge` walks
   pages until a short page arrives and caps the walk at the same 200 issues
   `job` asks GitHub for.
6. **No `--force` on labels.** `glab label create` fails on an existing label.
   Instead of parsing an undocumented message, `forge` lists labels first and
   creates only what is missing, keeping `factory/labels` re-runnable.
7. **Output flag spelling.** Several `glab` commands expose both `-F/--output`
   and `-O/--output-format`; `forge` always uses the long `--output json` and
   never a short letter.
8. **`issue create` has no documented JSON output.** `forge` calls the REST
   endpoint and returns `web_url` as `url`.
9. **Label shapes.** GitLab may return label names or label objects; the
   normalizer accepts both, with a test for each.
10. **Issue closing on merge.** Neither forge closes an issue without a
    `Closes #N` reference, and both accept that syntax. `builder.md` keeps
    writing `Closes #<issue>` in the MR body, so `forge` needs no special
    handling.

### 6.2 Verified sources

Flag-level claims above were checked against the generated upstream pages of
`gitlab-org/cli` (`docs/source/**`, the source of
`https://docs.gitlab.com/cli/commands/`) on 2026-12-16: `issue/view`,
`issue/list`, `issue/create`, `issue/update`, `issue/note`, `mr/view`,
`mr/list`, `mr/create`, `mr/update`, `mr/merge`, `mr/close`, `mr/note/create`,
`label/create`, `label/list`, `auth/status`, `api`.

Not verified, and therefore treated as assumptions to confirm during
implementation:

- the minimum `glab` version that ships `mr note create` (the gitlab.com docs
  are for `main`); the spec accepts a clear `forge` failure on older versions
  rather than a version gate;
- that `--auto-merge=false` parses as expected (Go boolean flag with `=`);
- the exact OpenCode permission glob semantics for a command written
  `factory/bin/forge` versus `./factory/bin/forge` (see 7.4);
- the GitLab JSON field names for notes (`system`, `body`, `created_at`,
  `author.username`) and for MRs (`draft`, `work_in_progress`,
  `detailed_merge_status`); tests fixture both spellings where it is cheap.

## 7. Integration

### 7.1 `factory/bin/job`

Two wrappers replace `gh`/`gh_json`; nothing else about the file's structure
changes:

```python
def forge(*args):
    return run([str(BIN / "forge"), *args]).stdout

def forge_json(*args):
    return json.loads(forge(*args))
```

| Line (today) | Today | After |
|---|---|---|
| 97 | `gh("api", "user", "--jq", ".login")` | `forge("whoami").strip()` |
| 192-193 | `gh_json("issue", "view", …, --json …)` | `forge_json("issue", "view", str(n))` |
| 198, 231 | `issue["author"]["login"]`, `c["author"]["login"]` | `issue["author"]`, `c["author"]` |
| 237 | `gh(kind, "comment", …, "--body", …)` | `forge(_forge_kind(kind), "comment", …, "--body", …)` with `{"issue": "issue", "pr": "mr"}` |
| 241-246 | `gh(kind, "edit", …, "--add-label")` | `forge("issue", "label", …, "--add", …)` (only `issue` is ever passed) |
| 379 | `gh_json("pr", "view", …, --json state)` | `forge_json("mr", "view", str(job["pr"]))["state"]` |
| 462 | `gh_json("pr", "list", "--head", …, "--state", "open")` | `forge_json("mr", "list", "--head", job["branch"])` |
| 523, 654 | `…["isDraft"]` | `…["draft"]` |
| 586-587 | `gh_json("issue", "list", …, "--state", "open", "--limit", "200")` | `forge_json("issue", "list", "--label", …, "--state", "open")` |
| 656 | `gh("pr", "merge", …, f"--{CONFIG['merge_method']}")` | `forge("mr", "merge", str(job["pr"]))` |

Unchanged on purpose: `job.json["pr"]`, the stage names, the `PR` column,
`git push origin --delete` after merge (l.660), and every message that names a
PR. The neutral vocabulary starts at the `forge` boundary.

### 7.2 `factory/labels`

Same loop and same optional `OWNER/REPO` argument; the call becomes
`forge("label", "create", "--name", …, "--color", …, "--description", …, *repo)`
with `owner/repo` translated to `--repo` (gh) or `-R` (glab) inside `forge`.
Existence checks live in `forge`, so the script stays re-runnable.

### 7.3 Agents and the orchestrator command

- `builder.md` l.113-114 → `factory/bin/forge mr view <branch>` and
  `factory/bin/forge mr create --draft --title "<spec title>" --body "Closes #<issue>"`.
  `--head`/`--base`/`--push` disappear: `forge` uses the current branch, the
  configured base, and never pushes.
- `factory.md` l.245, 251 → `factory/bin/forge issue comment <n> --body "…"`
  and `factory/bin/forge issue create --label factory --title … --body …`.
- Explanatory text at `factory.md` l.34, 161, 262 moves from `gh pr merge` to
  `factory/bin/forge mr merge`, with the meaning unchanged: `job merge` still
  makes the call.
- `README.md` l.39, 44 and `DESIGN.md` l.47, 226 get the same substitution in
  their descriptions of the live flow. Historical narratives that record past
  runs (`DESIGN.md`, `README.md` evidence sections) keep `gh pr merge` as a
  record of what actually happened.

### 7.4 Permissions

The three agent rules on `gh pr merge *` (`builder.md`, `approver.md`,
`spec-writer.md`) deny `factory/bin/forge mr merge *`, and
`opencode.json` l.9 asks on the same pattern:

```json
{ "action": "shell", "resource": "factory/bin/forge mr merge *", "effect": "ask" }
```

The literal pattern only covers one spelling of the command. To avoid a
silently unguarded `./factory/bin/forge mr merge`, the spec requires both
spellings as separate rules **and** a line in the prompts telling agents to
write the path without a `./` prefix. If the implementation shows the glob is
sufficient (or that only one spelling is ever used), the redundant rule is
dropped and the test records the reason.

## 8. Tests

Written before the code, red then green.

### 8.1 New `tests/test_forge.py`

No real forge: two fake `gh` and `glab` binaries in a temporary directory
prepended to `PATH`, each logging its argv and returning canned responses —
the pattern of `LabelTests` in `tests/test_install.py` l.128-134.

| Test | Locks down |
|---|---|
| translation table, per backend | exact delegated argv for every subcommand |
| config without `forge` | falls back to `github` |
| unknown `forge` value / backend binary missing | exit 2, message names the config line or the package |
| backend non-zero exit | exit 1, backend stderr propagated and prefixed |
| GitLab states | `opened`→`OPEN`, `merged`→`MERGED`, `closed`→`CLOSED` |
| draft | `work_in_progress: true` → `draft: true`; `Draft: …` title → `draft: true` |
| system notes | a note with `system: true` never reaches `comments` |
| pagination | two full pages then a short one → all three issues, not just the first page |
| `label create` idempotence | present in `label list` → no create; absent → create |
| `mr merge` not merged | state re-read is `opened` → exit 1, message carries the merge status |
| resolvable notes | `--resolvable=false` is always present |
| label shapes | `["a"]` and `[{"name": "a"}]` normalize identically |
| `FACTORY_DEBUG` | delegated command on stderr with the variable, clean stderr without |

### 8.2 Updates to existing tests

- `tests/support.py`: `EXPECTED_CONFIG` gains `"forge": "github"`.
- `tests/test_state_spine.py` l.141, 156, 167-168, 178, 199, 212: doubles move
  from `gh`/`gh_json` to `forge`/`forge_json`; the merge assertions become
  `("forge", ("mr", "merge", "34"))` with no `--squash` (it moved into
  `forge`), plus one new test that a `Refused` raised by `forge` escalates the
  job.
- `tests/test_install.py`:
  - `test_install_copies…` expects `factory/bin/forge`;
  - `LabelTests` asserts `label list --output json` then `label create …`, and
    a second case proves an already-present label is not recreated;
  - `test_install_merges_existing_opencode_settings` l.97 expects the new
    permission resource;
  - five detection cases: `git@github.com:…`, `git@gitlab.example.com:…`,
    `https://gitlab.com/…`, unknown host without `--forge` (github + warning on
    stderr), unknown host with `--forge gitlab`;
  - one non-regression case: a target that already has
    `factory/config.json` is refused without `--force`, so detection never
    silently rewrites a live config.
- `tests/test_opencode_definitions.py`:
  - l.104 `assertIn("gh pr merge", command)` becomes the `forge mr merge` form;
  - l.136-138 asserts the new `job` line;
  - two new guards: no `.opencode/agents/*.md` or `.opencode/commands/*.md`
    contains `gh ` or `glab `, and every `factory/bin/forge <subcommand>`
    quoted in a prompt is a subcommand `forge` actually declares (parsed from
    its own `USAGE`, so a rename cannot leave a prompt pointing at nothing).
- `tests/test_evidence_docs.py` keeps asserting `gh pr merge` in `DESIGN.md`,
  which the historical sections still contain; no change needed there.

## 9. Documentation

### 9.1 `README.md`

- Flow diagram l.39 and paragraph l.44 use `factory/bin/forge mr merge`.
- New section "GitHub or GitLab": the `forge` key, auto-detection at install,
  `gh auth login` for GitHub, `glab auth login` (and
  `glab auth login --hostname gitlab.example.com`) for GitLab, `--forge` for a
  self-hosted instance with a neutral hostname, and the note that one project
  has exactly one forge.

### 9.2 `DESIGN.md` and `factory/README.md`

- `DESIGN.md` l.47 and l.226 use `forge`; one short paragraph states the
  boundary: only `factory/bin/forge` knows the provider.
- `factory/README.md` l.109 plus a "Forge" subsection: default value,
  detection, re-running `factory/labels` after switching forge, the
  `--auto-merge=false` merge semantics, and that `glab mr note create` is
  experimental upstream.

### 9.3 Migration in `factory/README.md`

- Existing installs without `forge` keep working as GitHub.
- To move an existing project to GitLab: add `"forge": "gitlab"` to
  `factory/config.json`, run `glab auth login`, re-run `factory/labels`
  (labels do not exist on the new forge).
- Warning: `factory/install --force` replaces `factory/config.json`, so a
  project that customised `merge_method`, `labels` or `concurrency` loses those
  edits. Change the forge by editing the config, and reserve `--force` for
  refreshing harness files. This is existing behaviour; the spec documents it
  instead of changing it.

### 9.4 `AGENTS.md`

One line under "Rules for agents": agents talk to the forge through
`factory/bin/forge`, never through `gh` or `glab` directly.

## 10. Out of scope

- Gitea/Forgejo backends. The interface makes them possible; this change does
  not ship them.
- Configuring GitLab projects (protected branches, approval rules, CI). The
  factory creates its labels; it does not configure the forge.
- Runtime forge detection in `job`. The value comes from `config.json` only, so
  a job cannot change forge mid-flight.
- Renaming `pr` in persisted state, or `PR` in user-facing output.
- Migrating GitHub issues to GitLab.

## 11. Definition of done

1. `factory/bin/forge` exists, is executable, and is copied by
   `factory/install`.
2. `factory/config.json` carries `"forge": "github"`, and `factory/install`
   writes the detected value plus the `--forge` override and the warning.
3. `job`, `labels`, the eight factory agents and `factory.md` contain no direct
   `gh` or `glab` call; the two anti-drift tests enforce it.
4. `tests/test_forge.py` covers every row of the translation table and every
   GitLab pitfall in 6.1.
5. `python3 -m unittest discover -s tests -v` is green, and
   `FACTORY_PROJECT=. FACTORY_BASE=main bash factory/checks.sh` is green
   (no shell files change, so shellcheck stays quiet).
6. `README.md`, `DESIGN.md`, `factory/README.md` and `AGENTS.md` describe the
   two forges, the detection and the migration, and no longer imply that GitHub
   is the only option.
7. The GitHub path is unchanged: a `forge: github` project behaves exactly as
   before, which the updated spine tests demonstrate.
