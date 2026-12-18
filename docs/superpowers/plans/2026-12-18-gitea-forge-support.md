# Gitea Forge Support Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a factory-managed project run on a Gitea instance by adding a `gitea` backend to `factory/bin/forge` that delegates to the official `gt` CLI.

**Architecture:** `forge` already translates neutral subcommands to `gh` or `glab` and normalizes the JSON. Each `cmd_*` and `fetch_*` function gets a third branch for `gitea`, calling `gt` with `--no-input` and `--json`. `job`, `labels`, the agents and their prompts do not change; only the permission denials, the installer's forge detection and the docs do.

**Tech Stack:** Python 3 standard library, `unittest`, the `gt` CLI (`gitea/cli`, 2.2.0).

**Spec:** `docs/superpowers/specs/2026-12-18-gitea-forge-design.md`

## Global Constraints

- `forge` stays Python 3 standard library only.
- `gt` appears only inside `factory/bin/forge`, plus the `gt pr merge *` deny rules. No prompt body names it.
- Every `gt` call ends with `--no-input`, so `gt` never prompts. Never `--yes` except on `pr merge`, never `--admin`, `--auto`, `--editor` or `--web`.
- `forge` flags stay long-only. Backend argv uses long flags (`--title`, `--body`, `--label`, `--state`, `--limit`, `--json`), no short ones.
- Exit codes: `0` success, `1` the backend failed, `2` setup or usage error (including `gt` not installed).
- `forge` value `gitea` is valid; any other unknown value stays exit 2, never a fallback. Error text: `expected github, gitlab or gitea`.
- `mr merge` re-reads the pull request and exits 1 unless the state is `MERGED`; `--sha` is passed as `--match-head-commit`.
- Gitea draft rule: a pull request is a draft when the `draft` field is true or the title starts with `WIP:` or `[WIP]`, case-insensitive. Same rule for every forge.
- `job.json` keeps `"pr"`; nothing user-facing says anything but PR.
- Normalized schema is unchanged. Pagination caps at 200 (`--limit 200`) for lists and 1000 for comment lists.
- The gate stays static: `FACTORY_PROJECT=. FACTORY_BASE=main bash factory/checks.sh` must stay green. Do not edit `factory/checks.sh` or `factory/config.json`.
- Every task ends with `python3 -m unittest discover -s tests -v` green and one commit.

## Review Focus

Inputs the spec implies but no requirement spells out. Each has a test in the task named.

1. A Gitea 1.16 pull request titled `WIP: …` has `draft: false` in `gt`'s JSON; `mr view` must still report `draft: true`, and `mr ready` must strip the prefix rather than trust `gt pr ready`. (Tasks 1, 2)
2. `gt` returns `author` as a plain string, not an object; `normalize_issue` and `normalize_mr` must not crash and must give the login. (Task 1)
3. `gt issue view --json comments` is a count, not a list; asking for it would break `normalize_issue`. Comments come from `issue comment list`, and an empty list gives `[]`. (Task 1)
4. `gt pr merge` exits 0 but the pull request stays open, or `--match-head-commit` rejects a moved head with exit 1; the job must not be recorded as merged. (Task 2)
5. A self-hosted Gitea whose hostname does not say `gitea` (such as `git.media1.intra`) is installed as `github` with a warning; the warning must name `--forge gitea`. (Task 3)
6. `gt` is not installed: exit 2 with a message naming `gt`, not a traceback. (Task 1)

---

### Task 1: Gitea backend, read commands and normalization

**Files:**
- Modify: `factory/bin/forge`
- Test: `tests/test_forge.py`

**Interfaces:**
- Consumes: existing `delegate(*args)`, `fail`, `forge_name`, `normalize_issue`, `normalize_mr`, `author_of`, `parse_pages`.
- Produces in `factory/bin/forge`:
  - `FORGES = ("github", "gitlab", "gitea")`.
  - `gt(*args) -> str`: `delegate("gt", *args, "--no-input")`.
  - Constants `GITEA_ISSUE_FIELDS = "number,title,body,author,state,url,labels,updated_at"` and `GITEA_MR_FIELDS = "number,title,body,author,state,draft,url,labels"`.
  - `is_draft_title(title: str) -> bool`.
  - Gitea branches in `fetch_issue`, `fetch_mr`, `cmd_whoami`, `cmd_issue_list`, `cmd_mr_list`. `cmd_issue_view` and `cmd_mr_view` work through the fetch functions.

- [ ] **Step 1: Extend the test harness.** In `tests/test_forge.py`, add `"gt"` to the tuple of fake binaries in `setUp`, and update the `FAKE` docstring to say gh/glab/gt/git. Add helpers next to `gitlab_issue` and `gitlab_mr`:
  - `gitea_issue(**overrides)` returning `{"number": 12, "title": "T", "body": "B", "author": "alice", "state": "open", "url": "https://gitea.example.com/g/p/issues/12", "labels": [], "updated_at": "2026-12-18T09:00:00Z"}` updated with the overrides.
  - `gitea_mr(**overrides)` returning `{"number": 34, "title": "T", "body": "B", "author": "alice", "state": "open", "draft": False, "url": "https://gitea.example.com/g/p/pulls/34", "labels": []}` updated with the overrides.
  - Constants `GITEA_ISSUE_FIELDS` and `GITEA_MR_FIELDS` equal to the strings above.

- [ ] **Step 2: Write the failing tests** in a new `# ---- Gitea translation table` section of `tests/test_forge.py`, each starting with `self.config(forge="gitea")`:
  - `test_gitea_issue_view_reads_comments_with_a_second_call` — responses: `gitea_issue(title="Add a subtract function", labels=[{"name": "factory", "color": "00ff00"}])`, then `[{"author": "bob", "body": "hi", "created_at": "2026-12-18T10:00:00Z"}]`. Calls are exactly `["gt","issue","view","12","--json",GITEA_ISSUE_FIELDS,"--no-input"]` then `["gt","issue","comment","list","12","--json","author,body,created_at","--limit","1000","--no-input"]`. Stdout equals the normalized dict: `author: "alice"`, `state: "OPEN"`, `labels: ["factory"]`, `updatedAt: "2026-12-18T09:00:00Z"`, `comments: [{"author": "bob", "body": "hi", "createdAt": "2026-12-18T10:00:00Z"}]`.
  - `test_gitea_issue_view_tolerates_no_comments` — second response `[]`; `comments == []`.
  - `test_gitea_issue_list_asks_for_the_normalized_fields` — `issue list --label factory --state open`; call is `["gt","issue","list","--label","factory","--state","open","--limit","200","--json",GITEA_ISSUE_FIELDS,"--no-input"]`; without `--label` the two label arguments are absent.
  - `test_gitea_mr_view_maps_state_and_accepts_a_branch` — `mr view factory/001-test` returns `gitea_mr(state="merged")`; call is `["gt","pr","view","factory/001-test","--json",GITEA_MR_FIELDS,"--no-input"]`; `state == "MERGED"`, `draft is False`, `author == "alice"`.
  - `test_gitea_mr_view_derives_draft_from_the_title` — three responses: title `"WIP: T"`, `"[wip] T"` and `"Wipe the cache"`, all with `draft: False`; drafts are `True`, `True`, `False`.
  - `test_gitea_mr_list_filters_by_head_and_state` — `mr list --head factory/001-test --state merged`; call is `["gt","pr","list","--head","factory/001-test","--state","merged","--json","number,url","--no-input"]`; stdout is the response rows.
  - `test_gitea_whoami_parses_the_api_user_json` — response `{"login": "alice"}`; call is `["gt","api","user","--no-input"]`; stdout `alice\n`.
  - `test_missing_gt_is_a_setup_error` — `config(forge="gitea")`, unlink the fake `gt`, run `whoami` with the same restricted `PATH` as `test_missing_backend_is_a_setup_error`; exit 2, stderr names `gt`.
  - Update `test_unknown_forge_value_is_a_setup_error` to assert `"github, gitlab or gitea"` in stderr, and `test_invalid_merge_method_is_a_setup_error_on_both_forges` to loop over `("github", "gitlab", "gitea")`.

- [ ] **Step 3: Run the tests to verify they fail**

Run: `python3 -m unittest tests.test_forge -v 2>&1 | tail -30`
Expected: the new Gitea tests and the two updated ones FAIL (`unknown forge "gitea"`).

- [ ] **Step 4: Implement the backend in `factory/bin/forge`.**
  - Add `"gitea"` to `FORGES`, change the `forge_name` error to `(expected github, gitlab or gitea)`, and update the module docstring (`"forge": "github", "gitlab" or "gitea"`).
  - `gt(*args)` as in Interfaces. `is_draft_title(title)`: true when `title.lower()` starts with `wip:` or `[wip]`.
  - `author_of(raw)`: when `raw["author"]` is a string, return it; otherwise keep the current object handling.
  - `normalize_mr`: `draft` is true when the existing conditions hold or `raw.get("draft")` is true or `is_draft_title(title)`. This replaces the `title.startswith("WIP:")` clause and keeps `Draft:`.
  - `fetch_issue` (Gitea): `json.loads(gt("issue","view",str(number),"--json",GITEA_ISSUE_FIELDS))`, then `raw["comments"] = json.loads(gt("issue","comment","list",str(number),"--json","author,body,created_at","--limit","1000"))`. Never request `comments` in the first call (it is a count).
  - `fetch_mr` (Gitea): `json.loads(gt("pr","view",str(ref),"--json",GITEA_MR_FIELDS))`.
  - `cmd_whoami` (Gitea): `key, out = "login", gt("api", "user")`.
  - `cmd_issue_list` (Gitea): `gt("issue","list", *(["--label",label] if label else []), "--state", state, "--limit","200","--json",GITEA_ISSUE_FIELDS)`, normalized per row.
  - `cmd_mr_list` (Gitea): `gt("pr","list", *(["--head",head] if head else []), "--state", state, "--json","number,url")`, emitted as is.
  - The write commands are not touched yet; any of them on `gitea` currently falls into the GitHub branch. Step 3 of Task 2 removes that hazard, so keep Tasks 1 and 2 in the same branch.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `python3 -m unittest tests.test_forge -v 2>&1 | tail -15`
Expected: all `test_forge` tests PASS, including the existing GitHub and GitLab ones.

- [ ] **Step 6: Run the whole suite, then commit**

Run: `python3 -m unittest discover -s tests -v 2>&1 | tail -5` — Expected: `OK`.

```bash
git add factory/bin/forge tests/test_forge.py
git commit -m "feat: add the gitea backend's read commands to forge"
```

---

### Task 2: Gitea backend, write commands

**Files:**
- Modify: `factory/bin/forge`
- Test: `tests/test_forge.py`

**Interfaces:**
- Consumes: `gt(*args)`, `GITEA_MR_FIELDS`, `is_draft_title`, `fetch_mr`, `normalize_mr`, `split_labels` from Task 1 and the existing code.
- Produces: Gitea branches in `cmd_issue_comment`, `cmd_issue_create`, `cmd_issue_label`, `cmd_mr_create`, `cmd_mr_ready`, `cmd_mr_comment`, `merge`, `cmd_mr_close`, `cmd_label_create`; `strip_draft_prefix(title: str) -> str`.

- [ ] **Step 1: Write the failing tests**, each starting with `self.config(forge="gitea")`:
  - `test_gitea_issue_create_reads_the_json` — response `{"number": 12, "url": "https://gitea.example.com/g/p/issues/12"}`; call is `["gt","issue","create","--title","T","--body","B","--label","factory","--json","number,url","--no-input"]`; stdout equals the response.
  - `test_gitea_issue_comment_and_label` — `issue comment 12 --body hi` → `["gt","issue","comment","12","--body","hi","--no-input"]`; `issue label 12 --add a,b --remove c` → `["gt","issue","edit","12","--add-label","a","--add-label","b","--remove-label","c","--no-input"]`.
  - `test_gitea_mr_create_keeps_a_multiline_body_in_one_argument` — body `"Closes #12\n\nSummary"`, `--draft`, `--label factory`; call is `["gt","pr","create","--draft","--title","T","--body",body,"--base","main","--label","factory","--json","number,url","--no-input"]`; stdout is the response `{"number": 34, "url": "https://gitea.example.com/g/p/pulls/34"}`. It must not push or read a branch back (no `git` call).
  - `test_gitea_mr_ready_strips_the_wip_prefix` — view response `gitea_mr(title="WIP: T")`, then empty; calls are `["gt","pr","view","34","--json",GITEA_MR_FIELDS,"--no-input"]` then `["gt","pr","edit","34","--title","T","--no-input"]`. Also a `[WIP] T` title gives `--title T`.
  - `test_gitea_mr_ready_calls_pr_ready_when_the_title_is_clean` — view response `gitea_mr(title="T")`; second call `["gt","pr","ready","34","--no-input"]`.
  - `test_gitea_mr_comment_and_close` — `["gt","pr","comment","34","--body","hi","--no-input"]` and `["gt","pr","close","34","--no-input"]`.
  - `test_gitea_mr_merge_pins_the_head_commit_and_rereads_the_state` — responses empty then `gitea_mr(state="merged")`; with `--sha abc1234def` calls are `["gt","pr","merge","34","--squash","--match-head-commit","abc1234def","--yes","--no-input"]` then the pr view call; stdout `{"number": 34, "state": "MERGED"}`.
  - `test_gitea_mr_merge_methods` — `--method merge` → `--merge`, `--method rebase` → `--rebase`, default → `--squash`; no `--sha` means no `--match-head-commit`.
  - `test_gitea_mr_merge_fails_when_the_state_is_not_merged` — re-read returns `gitea_mr(state="open")`; exit 1, stderr contains `OPEN`, stdout empty.
  - `test_gitea_mr_merge_propagates_a_moved_head` — first response status 1 with stderr `the head of pull request x#34 (T) is d1164ed, not deadbee\n`; exit 1, stderr is `forge: the head of pull request x#34 (T) is d1164ed, not deadbee\n`, and only one call was made (no re-read).
  - `test_gitea_label_create_is_forced_and_drops_the_hash` — `--color "#1D76DB"` and `--repo owner/repo`; second run without `--repo`; calls are `["gt","label","create","factory","--force","--color","1D76DB","--description","D","--repo","owner/repo","--no-input"]` and the same without the `--repo` pair. Running twice must exit 0 both times.
  - Extend `test_mr_merge_refuses_a_sha_that_is_not_a_commit_id` to loop over the three forges.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python3 -m unittest tests.test_forge -v 2>&1 | grep -E "FAIL|ERROR" | head -20`
Expected: the new write tests FAIL (the GitHub branch calls `gh`, which is not on the fake path for Gitea expectations).

- [ ] **Step 3: Implement the Gitea branches** in `factory/bin/forge`, following the argv in the tests exactly:
  - `strip_draft_prefix(title)`: `re.sub(r"^(?:\[wip\]|wip:)\s*", "", title, flags=re.I)`.
  - `cmd_mr_ready` (Gitea): `mr = normalize_mr(fetch_mr(number))`; if `is_draft_title(mr["title"])` run `gt pr edit N --title <stripped>`, else `gt pr ready N`. The GitHub and GitLab branches stay as they are.
  - `merge` (Gitea): `gt pr merge N --<method> [--match-head-commit SHA] --yes`. `--yes` is allowed here only because the merge was already gated; document that in one comment.
  - `cmd_mr_create` (Gitea): `emit(json.loads(gt("pr","create", *(["--draft"] if draft else []), "--title", title, "--body", body, "--base", base, *label_args, "--json", "number,url")))`.
  - `cmd_issue_create` (Gitea): same shape with `--json number,url`.
  - `cmd_label_create` (Gitea): `--color color.lstrip("#")`, `--force`, optional `--repo`.
  - Because Tasks 1 and 2 leave no command falling through to the GitHub branch for `gitea`, restructure the dispatch in each touched function as `if name == "gitlab": … elif name == "gitea": … else: <github>`, so a future forge value cannot silently reach `gh`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python3 -m unittest tests.test_forge -v 2>&1 | tail -8`
Expected: all PASS.

- [ ] **Step 5: Run the whole suite, then commit**

Run: `python3 -m unittest discover -s tests -v 2>&1 | tail -5` — Expected: `OK`.

```bash
git add factory/bin/forge tests/test_forge.py
git commit -m "feat: add the gitea backend's write commands to forge"
```

---

### Task 3: Installer detection and `--forge gitea`

**Files:**
- Modify: `factory/install`
- Test: `tests/test_install.py`

**Interfaces:**
- Consumes: `detect_forge(host)`, `parse_args(argv)` and the warning block in `main`.
- Produces: `detect_forge` returns `("gitea", None)` for a host containing `gitea`; `--forge` accepts `github`, `gitlab`, `gitea`.

- [ ] **Step 1: Write the failing tests** in `tests/test_install.py`:
  - Add `("git@gitea.example.com:group/project.git", "gitea", None)` and `("https://gitea.com/group/project", "gitea", None)` to the cases of `test_install_writes_the_forge_detected_from_origin`. Keep the unrecognised-host case and also assert its warning contains `--forge gitea` and `--forge gitlab`.
  - `test_install_accepts_forge_gitea` — origin `https://git.media1.intra/acostanza/project.git` with `--forge gitea` writes `"gitea"` and prints no warning.
  - The existing unknown-forge test (`bitbucket`) keeps passing; its stderr must now mention `github, gitlab or gitea`.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python3 -m unittest tests.test_install -v 2>&1 | grep -E "FAIL|ERROR"`
Expected: the new cases FAIL.

- [ ] **Step 3: Implement in `factory/install`.** Add `"gitea"` to the `parse_args` validation, its two messages (`github, gitlab or gitea`) and the module docstring usage line. In `detect_forge`, check `gitea` between `gitlab` and `github`. Change the second warning line to name both: `edit it to "gitlab" or "gitea" for a self-hosted forge, or re-run with --forge gitlab or --forge gitea`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python3 -m unittest tests.test_install -v 2>&1 | tail -5`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add factory/install tests/test_install.py
git commit -m "feat: detect gitea and accept --forge gitea in the installer"
```

---

### Task 4: Permissions, prompt guard and docs

**Files:**
- Modify: `opencode.json`, the seven shell agents in `.opencode/agents/` (`spec-writer`, `builder`, `reviewer-code`, `reviewer-security`, `reviewer-ux`, `reviewer-ui`, `approver`), `README.md`, `factory/README.md`, `DESIGN.md`, `AGENTS.md`, `factory/bin/forge` docstring
- Test: `tests/test_opencode_definitions.py`, `tests/test_install.py`

**Interfaces:**
- Consumes: the `gh pr merge *` and `glab mr merge *` deny rules.
- Produces: a `gt pr merge *` deny rule everywhere those two exist; a prompt guard that also rejects `gt`.

- [ ] **Step 1: Write the failing tests.**
  - In `tests/test_opencode_definitions.py`: wherever `("shell", "glab mr merge *")` is asserted (the agent loop and `test_opencode_config_denies_direct_merge_and_base_push`), assert `("shell", "gt pr merge *")` is `"deny"` too. Change the prompt-guard regex in `test_agents_never_call_a_forge_cli_directly` to `r"\b(?:gh|glab|gt)\s"`.
  - In `tests/test_install.py`: `test_readme_documents_both_forges` also requires `gitea` and `gt auth login`; `test_factory_readme_documents_the_forge_contract` also requires `gt auth login` and `--forge gitea`.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python3 -m unittest tests.test_opencode_definitions tests.test_install -v 2>&1 | grep -E "FAIL|ERROR"`
Expected: the new assertions FAIL.

- [ ] **Step 3: Implement.**
  - `opencode.json` and each of the seven agent frontmatters: add `{ action: shell, resource: "gt pr merge *", effect: deny }` right after the `glab mr merge *` rule, in that file's own syntax.
  - `README.md` section "GitHub or GitLab" becomes "GitHub, GitLab or Gitea": the three `forge` values, detection by hostname (`gitea`), `--forge github|gitlab|gitea`, `gt auth login` (self-hosted: `gt auth login --host https://git.example.com`), the `--match-head-commit` mention next to `gh`/`glab`.
  - `factory/README.md` Forge section: add `"gitea"`, `gt` to the "nothing calls directly" list, and a "Gitea quirks" list: drafts are a `WIP:` / `[WIP]` title prefix on Gitea 1.16 (so `forge` reads the title and `mr ready` strips it); `gt` needs `--no-input`; `gt` comment lists are separate from the issue JSON (`comments` there is a count); `factory/labels` works through `forge label create` unchanged; CI auth with `GITEA_TOKEN` plus `GITEA_CLI_HOST`; git transport to the host must work for worktrees to push (SSH or a valid certificate).
  - `DESIGN.md` line about `forge`: `gh`, `glab` or `gt`. `AGENTS.md`: the rule names `gt` next to `gh`/`glab`. `forge` docstring: three forges.

- [ ] **Step 4: Run the whole suite and the gate**

Run: `python3 -m unittest discover -s tests -v 2>&1 | tail -5` — Expected: `OK`.
Run: `FACTORY_PROJECT=. FACTORY_BASE=main bash factory/checks.sh` — Expected: exit 0.

- [ ] **Step 5: Smoke test by hand against the real server** (not automated, read-only commands only; the writes were verified during design). With a scratch project whose `factory/config.json` has `"forge": "gitea"` and `gt` authenticated:

```bash
factory/bin/forge whoami
factory/bin/forge issue list --state all
factory/bin/forge mr list --state all
```
Expected: the login `acostanza`, then JSON arrays (possibly empty), exit 0.

- [ ] **Step 6: Commit**

```bash
git add -A
git commit -m "feat: deny gt merges, extend the prompt guard and document gitea"
```

---

## Self-Review

- **Spec coverage:** section 3 table → Tasks 1 and 2 (each row has a test); section 4 drafts → Review Focus 1, Tasks 1 and 2; section 5 mapping → Tasks 1 and 2; section 6 install and permissions → Tasks 3 and 4; section 7 tests → inside each task; section 8 open points → documented in Task 4 docs; out of scope unchanged.
- **Type consistency:** `gt`, `GITEA_ISSUE_FIELDS`, `GITEA_MR_FIELDS`, `is_draft_title`, `strip_draft_prefix` are defined in Tasks 1 and 2 and used under the same names.
- **Deviation from the spec:** the spec's version probe was dropped in favour of a title-based rule (spec section 4 already says so).
