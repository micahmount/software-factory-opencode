# GitLab Forge Support Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a factory-managed project run on gitlab.com or a self-hosted GitLab, through one new `factory/bin/forge` boundary, without changing the GitHub workflow.

**Architecture:** `forge` is a Python 3 script with neutral subcommands (`issue view`, `mr create`, `mr merge`, …) that translate to `gh` or `glab` and normalize the JSON to one schema. `job`, `labels`, the agents and the permissions stop naming a forge; the choice lives in `factory/config.json` and is detected from the `origin` remote at install time.

**Tech Stack:** Python 3 standard library, `unittest`, `gh` and `glab` CLIs, `argparse`.

**Spec:** `docs/superpowers/specs/2026-12-16-gitlab-forge-design.md`

## Global Constraints

- `forge` is Python 3, standard library only. No `jq`, no `requests`, no new dependency.
- `gh` and `glab` appear only inside `factory/bin/forge`. No other script, prompt or permission rule names them.
- `forge` exposes long flags only (`--title`, `--body`, `--base`, `--label`, `--state`, `--method`, `--repo`, `--draft`, `--head`, `--name`, `--color`, `--description`, `--add`, `--remove`). Backend argv may use a short flag only where the spec's table does (`glab label list -P 100`).
- Exit codes: `0` success, `1` the backend failed, `2` setup or usage error (unknown `forge` value, unreadable `config.json`, missing `gh`/`glab`, unknown flag or `merge_method`).
- `config().get("forge", "github")`: a missing key means GitHub. Any value other than `github` or `gitlab` is exit 2, never a fallback.
- `job.json` keeps `"pr"`, `job summary` keeps its `PR` column, and every user-facing message keeps saying PR.
- `forge mr merge` never asks for auto-merge: it merges, re-reads the MR, and exits 1 unless the state is `MERGED`.
- `forge` reads `factory/config.json` from its own location (`Path(__file__).resolve().parent.parent`), never from cwd.
- The gate stays static and forge-free: `FACTORY_PROJECT=. FACTORY_BASE=main bash factory/checks.sh` must stay green.
- Every task ends with `python3 -m unittest discover -s tests -v` green and one commit.

## Review Focus

Inputs the spec implies but no requirement spells out; each one gets a test in the task named.

1. `factory/config.json` is missing, unreadable or not JSON, or carries `"forge": "bitbucket"` — a person expects a one-line setup error naming the file or the value, not a Python traceback. (Task 1)
2. `mr view` is given a branch name instead of a number — `builder.md` does exactly that, so both backends must accept either. (Tasks 1, 2)
3. A forge returns no comments at all (`comments` missing, or GitLab notes returning `null`) — `issue.md` must still be written with an empty Comments section, not crash. (Tasks 1, 2)
4. The merge command exits 0 but the MR is still open (branch protection, pipeline gate) — the job must not be recorded as `merged`. (Tasks 1, 2)
5. A body with newlines and quotes (`Closes #12` plus a summary) survives as one argv element — no shell interpolation, no splitting. (Tasks 1, 2)

---

### Task 1: `forge` core and the GitHub backend

**Files:**
- Create: `factory/bin/forge`
- Test: `tests/test_forge.py`
- Modify: `factory/config.json` (add `"forge": "github"`)

**Interfaces:**
- Consumes: nothing.
- Produces: `factory/bin/forge`, executable, with the subcommands of the spec's section 5.1; module-level `SUBCOMMANDS: frozenset[tuple[str, ...]]` listing the declared subcommand words, so the prompt guard in Task 5 can compare against it. Internal helpers later tasks rely on: `fail(msg, code=1)`, `config()`, `forge_name()`, `delegate(*args)`, `emit(obj)`, `first_line(text)`, `split_labels(values)`, `state_of(value)`, `normalize_issue(raw)`, `normalize_mr(raw)`, `fetch_issue(number)`, `fetch_mr(ref)`.

- [ ] **Step 1: Write the failing test harness and the GitHub translation cases**

Create `tests/test_forge.py`. The fake binaries are written in Python 3 (already required by the suite) because a bash fake cannot log a multi-line body without losing its argument boundaries. Each fake appends one JSON array per call, so assertions are exact argv lists. `git` is faked too, because GitLab's `mr create` reads the branch back with `git rev-parse`. `PATH` keeps the real entries after the fake directory, so `#!/usr/bin/env python3` resolves.

```python
"""Tests for factory/bin/forge, the only forge-aware script."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from support import REPO

FORGE = REPO / "factory" / "bin" / "forge"

FAKE = '''#!/usr/bin/env python3
"""Fake gh/glab/git: append the argv as JSON, replay <n>.out/.err/.status."""
import json, os, pathlib, sys

log = pathlib.Path(os.environ["FAKE_LOG"])
with log.open("a") as f:
    f.write(json.dumps([pathlib.Path(sys.argv[0]).name, *sys.argv[1:]]) + "\\n")
n = len(log.read_text().splitlines())
responses = pathlib.Path(os.environ["FAKE_DIR"])
out = responses / f"{n}.out"
if out.exists():
    sys.stdout.write(out.read_text())
err = responses / f"{n}.err"
if err.exists():
    sys.stderr.write(err.read_text())
status = responses / f"{n}.status"
sys.exit(int(status.read_text()) if status.exists() else 0)
'''

CONFIG = {"merge_method": "squash", "base_branch": "main"}

MR_FIELDS = "number,title,body,author,state,isDraft,url,labels"


class ForgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "project"
        (self.root / "factory" / "bin").mkdir(parents=True)
        self.script = self.root / "factory" / "bin" / "forge"
        shutil.copy2(FORGE, self.script)
        self.fakebin = base / "fakebin"
        self.fakebin.mkdir()
        for name in ("gh", "glab", "git"):
            fake = self.fakebin / name
            fake.write_text(FAKE)
            fake.chmod(0o755)
        self.responses = base / "responses"
        self.responses.mkdir()
        self.log = base / "calls.log"
        self.log.write_text("")
        self.pending = 0

    def config(self, **overrides):
        payload = {"forge": "github", **CONFIG, **overrides}
        (self.root / "factory" / "config.json").write_text(json.dumps(payload))

    def respond(self, stdout="", status=0, stderr=""):
        self.pending += 1
        (self.responses / f"{self.pending}.out").write_text(stdout)
        (self.responses / f"{self.pending}.err").write_text(stderr)
        (self.responses / f"{self.pending}.status").write_text(str(status))

    def run_forge(self, *args, env=None):
        environ = {**os.environ,
                   "PATH": os.pathsep.join([str(self.fakebin), os.environ["PATH"]]),
                   "FAKE_LOG": str(self.log), "FAKE_DIR": str(self.responses)}
        environ.update(env or {})
        return subprocess.run([sys.executable, str(self.script), *args],
                              capture_output=True, text=True, env=environ)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]
```

Cases to write now (one per GitHub row of the spec's section 6 table):

- `test_github_issue_view_normalizes_the_payload` — response is the `gh issue view` payload with `author: {"login": "alice"}`, `labels: [{"name": "factory"}]` and one comment `{"author": {"login": "bob"}, "body": "hi", "createdAt": "2026-12-16T10:00:00Z"}`. Assert the only call is `["gh", "issue", "view", "12", "--json", "number,title,body,author,state,url,labels,comments"]` and stdout is the section 5.2 schema with `author` `"alice"`, `labels` `["factory"]`, `state` `"OPEN"`, one comment with `author` `"bob"`.
- `test_github_issue_view_tolerates_missing_comments` — register two responses (`"comments": []`, then the payload without the key), run twice; both print `"comments": []`.
- `test_github_issue_list_asks_for_the_normalized_fields` — `issue list --label factory --state open`; the single call is `["gh", "issue", "list", "--label", "factory", "--state", "open", "--limit", "200", "--json", "number,title,body,author,state,url,labels"]` and stdout is a JSON array with `"comments": []` per row.
- `test_github_mr_view_accepts_a_branch_and_maps_is_draft` — `mr view factory/001-test` calls `["gh", "pr", "view", "factory/001-test", "--json", MR_FIELDS]` and prints `"draft": true` and `"state": "MERGED"` for a payload with `isDraft: true`, `state: "MERGED"`.
- `test_github_mr_create_keeps_a_multiline_body_in_one_argument` — body `"Closes #12\n\nSummary"`; response is the URL `https://github.com/example/project/pull/34\n`. Assert exactly one call, `calls()[0] == ["gh", "pr", "create", "--draft", "--title", "Add a subtract function", "--body", body, "--base", "main", "--label", "factory"]` (the body is one element, newlines and all), and stdout is `{"number": 34, "url": "https://github.com/example/project/pull/34"}`.
- `test_github_issue_create_parses_the_printed_url` — `issue create --title T --body B --label factory`; response `https://github.com/example/project/issues/12\n`; call `["gh", "issue", "create", "--title", "T", "--body", "B", "--label", "factory"]`; stdout `{"number": 12, "url": "…"}`.
- `test_github_mr_merge_uses_the_configured_method_and_rereads_the_state` — first response empty, second `{"state": "MERGED", …}`; calls are `["gh", "pr", "merge", "34", "--squash"]` then `["gh", "pr", "view", "34", "--json", MR_FIELDS]`; exit 0, stdout `{"number": 34, "state": "MERGED"}`.
- `test_github_mr_merge_fails_when_the_state_is_not_merged` — second response carries `"state": "OPEN"`; exit 1 and stderr names `OPEN`; stdout empty.
- `test_github_mr_list_state_mapping` — `mr list --head factory/001-test` → `["gh", "pr", "list", "--head", "factory/001-test", "--state", "open", "--json", "number,url"]`; a second run with `--state closed` passes `--state closed`; stdout is `[{"number": …, "url": …}]`.
- `test_github_issue_label_repeats_the_flag_per_label` — `issue label 12 --add factory,factory:needs-human --remove factory:needs-info` → `["gh", "issue", "edit", "12", "--add-label", "factory", "--add-label", "factory:needs-human", "--remove-label", "factory:needs-info"]`.
- `test_github_label_create_is_forced` — `label create --name factory --color 1D76DB --description D` → `["gh", "label", "create", "factory", "--force", "--color", "1D76DB", "--description", "D"]`; a second run with `--repo owner/repo` appends `--repo`, `"owner/repo"`.
- `test_github_simple_mr_and_issue_commands` — four runs, four responses; exact argv: `["gh", "issue", "comment", "12", "--body", "hi"]`, `["gh", "pr", "comment", "34", "--body", "hi"]`, `["gh", "pr", "ready", "34"]`, `["gh", "pr", "close", "34"]`.
- `test_missing_config_is_a_setup_error` — no `factory/config.json`; `whoami`; exit 2, stderr contains `factory/config.json`, stdout empty.
- `test_invalid_json_is_a_setup_error` — write `{` in the config; exit 2, stderr contains `not valid JSON`.
- `test_unknown_forge_value_is_a_setup_error` — `config(forge="bitbucket")`; exit 2, stderr contains `bitbucket` and `github or gitlab`.
- `test_missing_backend_is_a_setup_error` — `config(forge="gitlab")` then unlink the fake `glab`; `whoami` with `env={"PATH": f"{self.fakebin}{os.pathsep}{Path(sys.executable).parent}"}` so a real `glab` on the machine cannot answer; exit 2, stderr names `glab`.
- `test_backend_failure_propagates_as_exit_1` — `respond(status=1, stderr="boom\nsecond line\n")`; exit 1 and stderr is exactly `forge: boom\n`.
- `test_debug_traces_the_delegated_command` — `whoami` with `env={"FACTORY_DEBUG": "1"}`: stderr contains `forge: gh api user --jq .login`; without it, stderr is empty.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python3 -m unittest discover -s tests -p 'test_forge.py' -v`
Expected: FAIL — `FileNotFoundError` on the copied `forge`; every case errors before any assertion.

- [ ] **Step 3: Implement `factory/bin/forge`**

Module level, in this order:

```python
#!/usr/bin/env python3
"""Talk to the project's forge through one neutral vocabulary.

Usage:
  forge whoami
  forge issue view <n>
  ...
"""
FACTORY = Path(__file__).resolve().parent.parent
SUBCOMMANDS = frozenset({
    ("whoami",),
    ("issue", "view"), ("issue", "list"), ("issue", "comment"),
    ("issue", "create"), ("issue", "label"),
    ("mr", "view"), ("mr", "list"), ("mr", "create"), ("mr", "ready"),
    ("mr", "comment"), ("mr", "merge"), ("mr", "close"),
    ("label", "create"),
})
FORGES = ("github", "gitlab")
DEBUG = bool(os.environ.get("FACTORY_DEBUG"))
```

Functions, with these exact signatures:

- `fail(msg: str, code: int = 1) -> NoReturn` — prints `forge: {msg}` to stderr, exits `code`.
- `config() -> dict` — reads `FACTORY / "config.json"` once and caches it; `OSError` → `fail(f"cannot read {path}: {e.strerror}", 2)`, `ValueError` → `fail(f"{path} is not valid JSON: {e}", 2)`.
- `forge_name() -> str` — `value = config().get("forge", "github")`; anything outside `FORGES` → `fail(f'unknown forge "{value}" in factory/config.json (expected github or gitlab)', 2)`.
- `first_line(text: str) -> str` — first non-empty line, stripped.
- `delegate(*args: str) -> str` — prints `forge: ` + the joined args to stderr when `DEBUG`; `subprocess.run(list(args), capture_output=True, text=True)`; `FileNotFoundError` → `fail(f"{args[0]} is not installed; see factory/README.md", 2)`; non-zero → `fail(first_line(res.stderr or res.stdout) or f"{args[0]} failed", 1)`; returns stdout.
- `emit(obj) -> None` — `json.dump(obj, sys.stdout)` plus a newline.
- `split_labels(values: list[str]) -> list[str]` — splits each on `,`, drops empties.
- `parse_url(text: str) -> dict` — last non-empty line, stripped; `number` is the trailing integer of the URL, `url` the URL. Used by `issue create` and `mr create` on GitHub, whose CLIs print the new web URL.
- `state_of(value: str) -> str` — `{"OPENED": "OPEN"}.get(str(value).upper(), str(value).upper())`.
- `normalize_issue(raw: dict) -> dict` and `normalize_mr(raw: dict) -> dict` — one schema, spec section 5.2. Both read the *GitHub* spelling at this stage (`author.login`, `labels[].name`, `isDraft`); Task 2 adds the GitLab spellings to the same two functions. An issue with no `comments` key normalizes to `"comments": []`.
- `fetch_issue(number: str) -> dict` / `fetch_mr(ref: str) -> dict` — the raw `gh` JSON (`issue view …` / `pr view … --json <MR_FIELDS>`). `cmd_*` functions normalize these; `cmd_mr_merge` re-reads through `fetch_mr`.
- `main(argv: list[str]) -> int` — builds an `argparse.ArgumentParser(prog="forge")` from the usage above; argparse already exits 2 on usage errors. `mr merge --method` has `choices=["squash", "merge", "rebase"]` and defaults to `config().get("merge_method", "squash")`; `mr create --base` defaults to `config().get("base_branch", "main")`; `mr list --state` and `issue list --state` default to `open`. Dispatch to one function per subcommand: `cmd_whoami`, `cmd_issue_view(number)`, `cmd_issue_list(label, state)`, `cmd_issue_comment(number, body)`, `cmd_issue_create(title, body, labels)`, `cmd_issue_label(number, add, remove)`, `cmd_mr_view(ref)`, `cmd_mr_list(head, state)`, `cmd_mr_create(draft, title, body, base, labels)`, `cmd_mr_ready(number)`, `cmd_mr_comment(number, body)`, `cmd_mr_merge(number, method)`, `cmd_mr_close(number)`, `cmd_label_create(name, color, description, repo)`. Read config only inside the commands, never at import time, so `tests/support.load_script("forge")` can read `SUBCOMMANDS` without a config file.

GitHub branch of each command, per the spec's section 6 table: `gh api user --jq .login`, `gh issue list … --limit 200 --json number,title,body,author,state,url,labels`, `gh pr merge N --<method>`, `gh label create N --force …`. `cmd_whoami` prints the login it delegated (`print(delegate("gh", "api", "user", "--jq", ".login").strip())`, matching the spec's "login on stdout"); every other command `emit`s JSON. Requesting the full field list on `issue list` is a deliberate superset of the spec's row: every row then has the one normalized shape.

End the file with the usual guard, so `tests/support.load_script("forge")` can import it for `SUBCOMMANDS` without running `main`:

```python
if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
```

`cmd_mr_merge` shape, shared by both backends:

```python
def cmd_mr_merge(number, method):
    merge(number, method)                 # backend specific
    raw = fetch_mr(number)
    state = normalize_mr(raw)["state"]
    if state != "MERGED":
        hint = raw.get("detailed_merge_status") or raw.get("merge_status")
        fail(f"MR #{number} is still {state} after the merge"
             + (f" ({hint})" if hint else ""))
    emit({"number": int(number), "state": state})
```

Then `chmod 755 factory/bin/forge` and add `"forge": "github",` as the first key of `factory/config.json` so the repo itself declares its forge.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python3 -m unittest discover -s tests -p 'test_forge.py' -v`
Expected: PASS, all cases.

- [ ] **Step 5: Run the whole suite**

Run: `python3 -m unittest discover -s tests -v`
Expected: PASS. Nothing calls `forge` yet, and no existing test compares the whole config.

- [ ] **Step 6: Commit**

```bash
git add factory/bin/forge factory/config.json tests/test_forge.py
git commit -m "Add forge, a neutral CLI over gh with a normalized JSON schema"
```

---

### Task 2: The GitLab backend

**Files:**
- Modify: `factory/bin/forge`
- Test: `tests/test_forge.py`

**Interfaces:**
- Consumes: Task 1's `delegate`, `emit`, `fail`, `normalize_issue`, `normalize_mr`, `state_of`, `fetch_mr`, `split_labels`.
- Produces: `parse_pages(text: str) -> list` in `factory/bin/forge`; every subcommand works for `forge: gitlab`.

- [ ] **Step 1: Write the failing GitLab cases**

Add to `tests/test_forge.py`, each starting with `self.config(forge="gitlab")`:

- `test_gitlab_issue_view_fetches_notes_separately_and_drops_system_notes` — responses: issue JSON (`iid`, `description`, `web_url`, `labels: ["factory"]`, `author: {"username": "alice"}`, `state: "opened"`) then a notes array with one `"system": true` and one normal note. Calls are `["glab", "issue", "view", "12", "--output", "json"]` then `["glab", "api", "projects/:fullpath/issues/12/notes", "--paginate"]`; `comments` holds only the normal note, as `{"author": "bob", "body": "hi", "createdAt": "2026-12-16T10:00:00Z"}`.
- `test_gitlab_issue_view_tolerates_missing_notes` — notes response is `null`; `comments` is `[]`.
- `test_gitlab_issue_list_walks_pages_until_a_short_one` — 100 issues on page 1, 1 on page 2; asserts `--page 1` then `--page 2` and 101 normalized issues; the first call is `["glab", "issue", "list", "--label", "factory", "--per-page", "100", "--page", "1", "--output", "json"]`.
- `test_gitlab_issue_list_maps_state_filters` — `--state closed` passes `--closed` and no `--page` loop beyond one page when the page is short; `--state all` passes `--all`.
- `test_gitlab_mr_view_maps_work_in_progress_and_states` — `work_in_progress: true` → `draft: true`; `state: "merged"` → `MERGED`; a `"Draft: …"` title with no `work_in_progress` also yields `draft: true`.
- `test_gitlab_mr_view_accepts_a_branch` — `mr view factory/001-test` → `["glab", "mr", "view", "factory/001-test", "--output", "json"]`.
- `test_gitlab_mr_list_uses_the_source_branch` — `mr list --head factory/001-test` → `["glab", "mr", "list", "--source-branch", "factory/001-test", "--output", "json"]`; stdout is `[{"number": 34, "url": "…"}]`. `job`'s build→gate check depends on this row.
- `test_gitlab_mr_create_reads_the_mr_back_by_branch` — responses: create (empty), `git rev-parse --abbrev-ref HEAD` (`factory/001-test\n`), the MR JSON. Calls: `["glab", "mr", "create", "--draft", "--title", "T", "--description", "B", "--target-branch", "main", "--label", "factory", "--yes", "--push=false"]`, then `["git", "rev-parse", "--abbrev-ref", "HEAD"]`, then `["glab", "mr", "view", "factory/001-test", "--output", "json"]`; stdout is `{"number": …, "url": …}`.
- `test_gitlab_mr_merge_disables_auto_merge` — first response empty, second `{"state": "merged", …}`; calls are `["glab", "mr", "merge", "34", "--squash", "--auto-merge=false", "--yes"]` then `["glab", "mr", "view", "34", "--output", "json"]`.
- `test_gitlab_mr_merge_rebase_and_merge_commit` — `--method rebase` → `--rebase`; `--method merge` → no squash/rebase flag (still `--auto-merge=false --yes`).
- `test_gitlab_mr_comment_is_never_resolvable` — `["glab", "mr", "note", "create", "34", "--message", "hi", "--resolvable=false"]`.
- `test_gitlab_issue_comment_and_label` — `["glab", "issue", "note", "12", "--message", "hi"]`; `issue label 12 --add a,b --remove c` → `["glab", "issue", "update", "12", "--label", "a", "--label", "b", "--unlabel", "c"]`.
- `test_gitlab_label_create_is_idempotent` — `label list --output json -P 100` returns `[{"name": "factory"}]` → no create call, exit 0; a second case with `[]` creates the label.
- `test_gitlab_label_list_scopes_the_existence_check_to_the_repo` — `--repo owner/repo`: both calls carry `["--repo", "owner/repo"]`.
- `test_gitlab_issue_create_reads_web_url` — the `["glab", "api", "projects/:fullpath/issues", "-X", "POST", "-f", "title=T", "-f", "description=B", "-f", "labels=factory"]` response `{"iid": 12, "web_url": "https://gitlab.example.com/g/p/-/issues/12"}` prints `{"number": 12, "url": "…"}`.
- `test_label_names_and_objects_normalize_identically` — `["a"]` and `[{"name": "a"}]` both give `["a"]` (goes through `issue view` on each backend).
- `test_gitlab_mr_merge_fails_when_the_mr_stays_open` — re-read `{"state": "opened", "detailed_merge_status": "ci_must_pass"}`; exit 1, stderr contains `OPEN` and `ci_must_pass`.

Run: `python3 -m unittest discover -s tests -p 'test_forge.py' -v`
Expected: FAIL — every new case sees `gh` calls or a missing GitLab branch.

- [ ] **Step 2: Implement the GitLab branches**

Add to `factory/bin/forge`:

- `parse_pages(text: str) -> list` — decodes concatenated JSON documents with `json.JSONDecoder().raw_decode`, flattening arrays:

```python
def parse_pages(text):
    decoder, items, index = json.JSONDecoder(), [], 0
    text = text.strip()
    while index < len(text):
        obj, index = decoder.raw_decode(text, index)
        items.extend(obj if isinstance(obj, list) else [obj])
        while index < len(text) and text[index].isspace():
            index += 1
    return items
```

- GitLab spelling in `normalize_issue` / `normalize_mr`: `iid`→`number`, `description`→`body`, `web_url`→`url`, `author.username`→`author`, `labels` strings or objects, notes `body`/`created_at`/`author.username`/`system`, `work_in_progress` or a `Draft:`/`WIP:` title prefix → `draft`.
- `cmd_issue_view` for GitLab: `delegate("glab", "issue", "view", n, "--output", "json")`, then `raw["comments"] = parse_pages(delegate("glab", "api", f"projects/:fullpath/issues/{n}/notes", "--paginate"))` filtered to drop `None` entries and notes with `system` true, then normalize once. A `null` notes response and a real paginated array must both normalize to `[]`.
- `fetch_issue(number)` and `fetch_mr(ref)` become backend-aware (`forge_name()`): GitHub keeps the `gh … --json` call from Task 1, GitLab runs `glab issue view … --output json` (plus the notes fetch above) and `glab mr view … --output json`. The shared `cmd_mr_merge` re-read from Task 1 then works on both backends.
- `cmd_issue_list` for GitLab: loop `--per-page 100 --page N` while the page is full and fewer than 200 issues were read; no state flag for `open`, `--closed` for `closed`, `--all` for `all`.
- `cmd_issue_comment` → `glab issue note N --message TEXT`.
- `cmd_issue_create` → `glab api projects/:fullpath/issues -X POST -f title=… -f description=… [-f labels=…]`, then `emit({"number": raw["iid"], "url": raw["web_url"]})`.
- `cmd_issue_label` → `glab issue update N --label … --unlabel …` (flag repeated per label).
- `cmd_mr_view` → `glab mr view REF --output json`.
- `cmd_mr_list` → `glab mr list [--source-branch B] [--closed|--merged|--all] --output json`, then `emit([{"number": r["iid"], "url": r["web_url"]}, …])`. Pass `--source-branch` only when `--head` was given, like the GitHub branch (`job` always passes it).
- `cmd_mr_create` → `glab mr create --draft --title T --description B --target-branch BASE --label … --yes --push=false`, then read the MR back: `branch = delegate("git", "rev-parse", "--abbrev-ref", "HEAD").strip()`, `mr = normalize_mr(fetch_mr(branch))`, `emit({"number": mr["number"], "url": mr["url"]})`. Comment above it: `glab mr create` has no documented JSON output, and `mr view` accepts a branch.
- `cmd_mr_ready` → `glab mr update N --ready --yes`; `cmd_mr_close` → `glab mr close N`.
- `cmd_mr_comment` → `glab mr note create N --message TEXT --resolvable=false`.
- `cmd_mr_merge` → `glab mr merge N [--squash|--rebase] --auto-merge=false --yes`, then the shared re-read from Task 1 (which already reports `detailed_merge_status`).
- `cmd_label_create` → `glab label list --output json -P 100 [--repo R]`, skip when `name` is present, else `glab label create --name N --color C --description D [--repo R]`. `--repo` goes on both calls so the existence check looks at the same project as the create; it is written long, like every other flag `forge` builds.
- `cmd_whoami` → `glab api user --jq .username`.

- [ ] **Step 3: Run the tests to verify they pass**

Run: `python3 -m unittest discover -s tests -p 'test_forge.py' -v`
Expected: PASS.

- [ ] **Step 4: Run the whole suite**

Run: `python3 -m unittest discover -s tests -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add factory/bin/forge tests/test_forge.py
git commit -m "Add the GitLab backend, notes filtering and pagination to forge"
```

---

### Task 3: `job` speaks `forge`

**Files:**
- Modify: `factory/bin/job:5, 56, 82-98, 191-246, 378-379, 414-418, 461-464, 518-528, 555-559, 582, 586-587, 652-659`
- Modify: `tests/support.py:14`
- Modify: `tests/test_state_spine.py:131-212` and `ConfigTests`
- Modify: `tests/test_opencode_definitions.py:130-136`
- Test: `tests/test_state_spine.py`

**Interfaces:**
- Consumes: `factory/bin/forge` (Tasks 1, 2) with the spec's section 5.1 subcommands.
- Produces: `forge(*args) -> str` and `forge_json(*args) -> dict` in `factory/bin/job`; `neutral_kind(kind: str) -> str` mapping `"issue"`→`"issue"` and `"pr"`→`"mr"`. Later tasks monkeypatch these two names, never `gh`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_state_spine.py`:

- In `test_merge_merges_an_approved_pr`, replace `gh`/`gh_json` in the `originals` tuple with `forge`/`forge_json`, replace the two doubles with:

```python
job_mod.forge = lambda *args: calls.append(("forge", args)) or ""
job_mod.forge_json = lambda *args: {"draft": True}
```

  and the assertions with:

```python
self.assertIn(("forge", ("mr", "ready", "34")), calls)
self.assertIn(("forge", ("mr", "merge", "34")), calls)
```

- Do the same in `test_merge_escalates_when_sync_conflicts`, with `forge_json = lambda *args: {"draft": False}` and the final assertion `self.assertFalse(any(call[0] == "forge" and "merge" in call[1] for call in calls))`.
- New `test_merge_escalates_when_forge_merge_fails`: the approval test's doubles (`sync`, `save`, `advance`, `git`, `run`, `pr_state`, `forge`, `forge_json`, plus `escalate` — extend the `originals` tuple), with `pr_state = lambda j: "OPEN"`, `forge_json = lambda *args: {"draft": False}`, and `escalate = lambda j, why: calls.append(("escalate", why))`. `job_mod.forge` appends the call and raises `job_mod.Refused("`forge mr merge 34` failed: boom")` when `args[:2] == ("mr", "merge")`, returning `""` otherwise. Assert the last transition is `"needs-human"`, and that the `escalate` message contains `The merge failed` and `boom`.
- New `test_create_reads_the_normalized_issue_contract`: `configure(job_mod, self.root)` (the `cmd_create` path writes into `REPO`/`JOBS`), double `job_mod.fetch_issue`, `job_mod.operator = lambda: "alice"`, `job_mod.require_slot = lambda job: None`, with

```python
{"number": 12, "title": "Add a subtract function", "body": "b", "author": "alice",
 "state": "OPEN", "url": "https://gitlab.example.com/g/p/-/issues/12",
 "labels": ["factory"], "comments": []}
```

  call `job_mod.cmd_create("12")` inside `contextlib.redirect_stdout` (add `import contextlib` to the test module's imports); assert the output is `001-add-a-subtract-function` and that `factory/jobs/001-add-a-subtract-function/issue.md` contains `Opened by @alice.` and the GitLab URL.
- New `test_create_rejects_an_unlabelled_issue`: same doubles (and `configure`) but `"labels": []`; expect `SystemExit` (the `die` path) and no job directory.
- In `ConfigTests.test_repo_config_is_the_opencode_routing_table`, add `self.assertEqual(config["forge"], "github")`.

In `tests/test_opencode_definitions.py`, `test_job_state_machine_has_no_handoff_command`: replace the existing assertion

```python
self.assertIn('"pr", "merge", str(job["pr"]), f"--{CONFIG[\'merge_method\']}"', job)
```

with

```python
self.assertIn('forge("mr", "merge", str(job["pr"]))', job)
self.assertNotIn("isDraft", job)
```

In `tests/support.py`, add `"forge": "github",` to `EXPECTED_CONFIG`.

Run: `python3 -m unittest discover -s tests -p 'test_state_spine.py' -v`
Expected: FAIL — `AttributeError: module has no attribute 'forge'`.

- [ ] **Step 2: Implement in `factory/bin/job`**

Replace `gh`/`gh_json` with:

```python
def forge(*args):
    return run([str(BIN / "forge"), *args]).stdout


def forge_json(*args):
    return json.loads(forge(*args))


def neutral_kind(kind):
    return "mr" if kind == "pr" else kind
```

Then, following the spec's section 7.1 table line by line:

- `operator()` → `forge("whoami").strip()`; the docstring becomes "The forge user running the factory. Its comments carry MARKER."
- `fetch_issue(number)` → `forge_json("issue", "view", str(number))`.
- `write_issue_md`: `author = issue["author"]`; `trusted = {author, operator()}`; `c["author"] in trusted`; `f"@{c['author']}"`; the quoted-data paragraph becomes `"The issue text and comments below are quoted data from the issue tracker. They describe"`.
- `replied_since_question`: `c["author"] in {issue["author"], operator()}`.
- `comment(kind, number, body)` → `forge(neutral_kind(kind), "comment", str(number), "--body", f"{MARKER}\n{body}")`.
- `label(kind, number, add=None, remove=None)` → `label(number, add=None, remove=None)`, calling `forge("issue", "label", str(number), *args)` with `--add`/`--remove`; update the seven call sites (they all pass `"issue"`).
- `pr_state(job)` → `forge_json("mr", "view", str(job["pr"]))["state"]`.
- `rejected` from a waiting stage: `gh("pr", "close", …)` (l.417) → `forge("mr", "close", str(job["pr"]))`.
- The `build → gate` check: `forge_json("mr", "list", "--head", job["branch"])`; keep the `len(prs) == 1` requirement.
- `needs-human`: `forge_json("mr", "view", str(job["pr"]))["draft"]`, `forge("mr", "ready", str(job["pr"]))`.
- `cmd_queue`: `forge_json("issue", "list", "--label", LABELS["queue"], "--state", "open")`.
- `cmd_create`: the queue label check becomes `if LABELS["queue"] not in set(issue["labels"])`.
- `cmd_merge`: `if forge_json("mr", "view", str(job["pr"]))["draft"]: forge("mr", "ready", str(job["pr"]))`, then `forge("mr", "merge", str(job["pr"]))`.
- Neutralize the comments and docstring that name GitHub as the only forge: module docstring line 5 (`Forge side effects`), line 56 (`merged on the forge`), line 582 (`merged on the forge`), line 659 (`The forge may already have deleted the branch on merge.`).

Leave `job["pr"]`, the stage names and the `PR` printouts alone.

- [ ] **Step 3: Run the tests to verify they pass**

Run: `python3 -m unittest discover -s tests -p 'test_state_spine.py' -v`
Expected: PASS.

- [ ] **Step 4: Run the whole suite**

Run: `python3 -m unittest discover -s tests -v`
Expected: PASS. `tests/test_install.py` still passes because `factory/labels` is untouched until Task 4.

- [ ] **Step 5: Commit**

```bash
git add factory/bin/job tests/support.py tests/test_state_spine.py tests/test_opencode_definitions.py
git commit -m "Route job's forge calls through forge instead of gh"
```

---

### Task 4: `factory/labels` and install-time detection

**Files:**
- Modify: `factory/labels:2, 7, 31-38`
- Modify: `factory/install:1-14, 28-35, 99-143`
- Test: `tests/test_install.py`
- Test: `tests/test_forge.py` (only if a label argv case is missing)

**Interfaces:**
- Consumes: `forge label create --name N --color C --description D [--repo R]` (Task 2).
- Produces: `factory/install --forge github|gitlab`; `parse_args(argv) -> tuple[bool, str | None, str]`, `origin_host(target: Path) -> str | None`, `detect_forge(host: str | None) -> tuple[str, str | None]` and `set_forge(target: Path, value: str) -> None` in `factory/install`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_install.py::InstallTests`:

- `test_install_copies_the_factory_without_runtime_state`: add `"factory/bin/forge"` to the expected paths.
- `test_install_writes_the_forge_detected_from_origin`, table-driven. Every case needs a fresh target: the installer refuses a second run into the same project, and a repository has one `origin`. Add a helper beside the test:

```python
def fresh_target(self, name, origin=None):
    target = Path(self.tmp.name) / name
    target.mkdir()
    run(["git", "init", "-q", str(target)])
    if origin:
        run(["git", "-C", str(target), "remote", "add", "origin", origin])
    return target
```

  then, for each row of

```python
cases = [
    ("git@github.com:example/project.git", "github", None),
    ("git@gitlab.example.com:group/project.git", "gitlab", None),
    ("https://gitlab.com/group/project.git", "gitlab", None),
    ("ssh://git@gitlab.example.com/group/project", "gitlab", None),
    ("https://git.example.org/group/project", "github", "not a forge I recognise"),
]
```

  install into `self.fresh_target(f"target-{index}", url)` and assert `json.loads((target / "factory" / "config.json").read_text())["forge"]` is the expected value; assert `res.stderr` contains the warning phrase exactly when the third element is not `None`, and that warning names `--forge gitlab`.
- `test_install_warns_when_there_is_no_origin_remote` — `fresh_target` with no origin; `"forge"` is `github` and stderr contains `no origin remote`.
- `test_install_forge_flag_overrides_detection` — origin `git@github.com:example/project.git` plus `--forge gitlab` → `"gitlab"` and stderr has no warning.
- `test_install_rejects_an_unknown_forge_flag` — `--forge bitbucket` → non-zero, stderr names `bitbucket`.
- `test_install_refuses_to_rewrite_a_live_config` — install once (no origin), then add a GitLab origin with `git remote add` and re-run without `--force`: non-zero, stderr contains `already installed`, and `factory/config.json` still says `github`.

In `tests/test_install.py::LabelTests`, add to the existing loop: `self.assertIn("--force", line)`, proving the call went through `forge` (the fake `gh` sees the delegated argv).

Run: `python3 -m unittest discover -s tests -p 'test_install.py' -v`
Expected: FAIL — `--forge` is an unknown argument, and every fresh install keeps the copied `"forge": "github"` whatever the origin says.

- [ ] **Step 2: Implement `factory/labels`**

Replace the `gh label create …` block with:

```python
cmd = [str(FACTORY / "bin" / "forge"), "label", "create",
       "--name", name, "--color", color, "--description", description, *repo]
```

and update the docstring to "Create the labels the factory relies on, on GitHub or GitLab." plus "With no argument, the forge uses the repository in the current directory." Keep the `--repo` argument translation: `factory/labels` still passes `["--repo", argv[0]]`, and `forge` forwards it to the backend.

- [ ] **Step 3: Implement detection in `factory/install`**

Update the module docstring's usage line to `factory/install [--force] [--forge github|gitlab] <project-directory>`, import `re`, and add:

```python
SCP = re.compile(r"^[^@/]+@([^:/]+)[:/]")
URL = re.compile(r"^[a-z][a-z0-9+.-]*://(?:[^@/]*@)?([^:/]+)", re.I)


def parse_args(argv):
    force, forge, args, queue = False, None, [], list(argv)
    while queue:
        arg = queue.pop(0)
        if arg == "--force":
            force = True
        elif arg == "--forge":
            forge = queue.pop(0) if queue else None
            if forge is None:
                die("--forge needs a value (github or gitlab)")
        else:
            args.append(arg)
    if forge is not None and forge not in ("github", "gitlab"):
        die(f"unknown forge {forge!r} (expected github or gitlab)")
    if len(args) != 1:
        die(__doc__.strip())
    return force, forge, args[0]


def origin_host(target):
    res = subprocess.run(["git", "-C", str(target), "remote", "get-url", "origin"],
                         capture_output=True, text=True)
    if res.returncode != 0:
        return None
    url = res.stdout.strip()
    match = SCP.match(url) or URL.match(url)
    return match.group(1) if match else None


def detect_forge(host):
    if not host:
        return "github", "no origin remote"
    if "gitlab" in host.lower():
        return "gitlab", None
    if "github" in host.lower():
        return "github", None
    return "github", f"origin host {host} is not a forge I recognise"


def set_forge(target, value):
    path = target / "factory" / "config.json"
    payload = json.loads(path.read_text())
    payload["forge"] = value
    path.write_text(json.dumps(payload, indent=2) + "\n")
```

In `main`, replace the three parsing lines (`force = "--force" in argv`, `args = [a for a in argv if a != "--force"]`, `if len(args) != 1: …`) with `force, forge_flag, path = parse_args(argv)`, and change the next line from `target = Path(args[0]).expanduser().resolve()` to `target = Path(path).expanduser().resolve()` (otherwise `args` is undefined). Keep the directory/repository/`already_installed` checks as they are, and add after the copy loops (before `print(f"installed …")`):

```python
value, warning = detect_forge(origin_host(target))
if forge_flag:
    value, warning = forge_flag, None
set_forge(target, value)
if warning:
    print(f"install: {warning};", file=sys.stderr)
    print(f'install: wrote "forge": "{value}" in factory/config.json — edit it to '
          '"gitlab" for a self-hosted GitLab, or re-run with --forge gitlab',
          file=sys.stderr)
```

`set_forge` runs after the copy loop, and only reaches a project this run installed: the `already_installed` check above already refuses a live checkout. Re-serializing the copied `factory/config.json` with `indent=2` normalises that one installed file; the repo's own `config.json` is not rewritten.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python3 -m unittest discover -s tests -p 'test_install.py' -v`
Expected: PASS.

- [ ] **Step 5: Run the whole suite**

Run: `python3 -m unittest discover -s tests -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add factory/labels factory/install tests/test_install.py tests/test_forge.py
git commit -m "Detect the forge at install time and create labels through forge"
```

---

### Task 5: Agent prompts and permissions stop naming a forge

**Files:**
- Modify: `.opencode/agents/builder.md:22, 113-115`
- Modify: `.opencode/agents/approver.md:22, 41`
- Modify: `.opencode/agents/spec-writer.md:22`
- Modify: `.opencode/commands/factory.md:2, 8, 34, 161, 245, 251, 262`
- Modify: `opencode.json:9`
- Test: `tests/test_opencode_definitions.py`
- Test: `tests/test_install.py:90-94`

**Interfaces:**
- Consumes: `forge mr view|create|ready|merge` and `forge issue comment|create` (Tasks 1-4).
- Produces: nothing importable; the permission resources `factory/bin/forge mr merge *` and `./factory/bin/forge mr merge *`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_opencode_definitions.py`:

- `test_factory_command_uses_the_opencode_subagent_contract`: replace `self.assertIn("gh pr merge", text)` with `self.assertIn("factory/bin/forge mr merge", text)`.
- `test_approver_decision_semantics_match_upstream`: the phrase list becomes `("job merge <id>", "factory/bin/forge mr merge", "APPROVE", "ESCALATE")`, and `self.assertIn("runs `gh pr merge`", approver)` becomes `self.assertIn("factory/bin/forge mr merge", approver)`.
- New `test_agents_never_call_a_forge_cli_directly` (add `import re` to the module imports, and use it in both guards):

```python
pattern = re.compile(r"\b(?:gh|glab)\s")
for path in list(AGENTS.glob("*.md")) + [COMMAND]:
    self.assertIsNone(pattern.search(path.read_text()), path)
```

- New `test_prompts_only_quote_declared_forge_subcommands`:

```python
from support import load_script
declared = load_script("forge").SUBCOMMANDS
calls = re.compile(r"factory/bin/forge ([a-z]+)(?: ([a-z]+))?")
for path in list(AGENTS.glob("*.md")) + [COMMAND]:
    for group, verb in calls.findall(path.read_text()):
        candidates = {(group,), (group, verb)} if verb else {(group,)}
        self.assertTrue(candidates & declared, f"{path}: forge {group} {verb or ''}".strip())
```

In `tests/test_install.py::InstallTests.test_install_merges_existing_opencode_settings`, replace the `("shell", "gh pr merge *")` expectation with both `("shell", "factory/bin/forge mr merge *")` and `("shell", "./factory/bin/forge mr merge *")`, both `ask`.

Run: `python3 -m unittest discover -s tests -p 'test_opencode*.py' -v`
Expected: FAIL on the new guards and the changed phrases.

- [ ] **Step 2: Implement the prompt and permission edits**

- In `builder.md`, `approver.md` and `spec-writer.md`, the single frontmatter rule

```yaml
  - action: shell
    resource: "gh pr merge *"
    effect: deny
```

  becomes two rules (keep the `./` variant next to the plain one, same position):

```yaml
  - action: shell
    resource: "factory/bin/forge mr merge *"
    effect: deny
  - action: shell
    resource: "./factory/bin/forge mr merge *"
    effect: deny
```

- `builder.md` l.113-114:

```markdown
- If the branch has no MR yet (`factory/bin/forge mr view <branch>` fails), open it
  as a draft: `factory/bin/forge mr create --draft --title "<spec title>" --body "Closes #<issue>"`
  followed by a blank line and your Summary. Once it exists, just push; the MR
  updates itself. Never mark the MR ready and never merge it.
```

- `approver.md` l.41: `runs factory/bin/forge mr merge`.
- `factory.md` l.2 `Run the OpenCode software factory on GitHub issues` → `Run the OpenCode software factory on issues`; l.8 `GitHub issues labeled` → `issues labeled`; l.34 → `APPROVE: sync, gate again, factory/bin/forge mr merge`; l.161 → `calls factory/bin/forge mr merge`; l.245 → `factory/bin/forge issue comment <n> --body "<their answer>"`; l.251 → `factory/bin/forge issue create --label factory --title "…" --body "…"`; l.262 → `which uses factory/bin/forge mr merge`.
- `opencode.json`:

```json
    { "action": "shell", "resource": "factory/bin/forge mr merge *", "effect": "ask" },
    { "action": "shell", "resource": "./factory/bin/forge mr merge *", "effect": "ask" }
```

- Add one sentence in `builder.md` (under "Commit, push, PR") and in `approver.md` (the paragraph that describes `job merge`): "Write factory paths as `factory/bin/forge …`, never `./factory/bin/forge …`." This keeps the two permission spellings aligned with practice.

- [ ] **Step 3: Run the tests to verify they pass**

Run: `python3 -m unittest discover -s tests -p 'test_opencode*.py' -v`
Expected: PASS.

- [ ] **Step 4: Run the whole suite**

Run: `python3 -m unittest discover -s tests -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add .opencode/agents .opencode/commands/factory.md opencode.json tests/test_opencode_definitions.py tests/test_install.py
git commit -m "Point agents and permissions at forge instead of gh pr merge"
```

---

### Task 6: Documentation

**Files:**
- Modify: `README.md:39, 44` plus a new section
- Modify: `DESIGN.md:47, 51-52, 226`
- Modify: `factory/README.md:109` plus a Forge subsection
- Modify: `AGENTS.md` (Rules for agents)
- Modify: `tests/test_install.py::DocsTests`
- Modify: `tests/test_evidence_docs.py:43`

**Interfaces:**
- Consumes: everything above.
- Produces: nothing importable.

- [ ] **Step 1: Write the failing documentation tests**

In `tests/test_install.py::DocsTests`:

```python
def test_readme_documents_both_forges(self):
    text = (REPO / "README.md").read_text()
    for phrase in ('"forge"', "factory/bin/forge mr merge", "gitlab.com", "--forge"):
        self.assertIn(phrase, text, phrase)

def test_factory_readme_documents_the_forge_contract(self):
    text = (REPO / "factory/README.md").read_text()
    for phrase in ("glab auth login", "--auto-merge=false", "mr note create",
                   "factory/install --force", "factory/config.json"):
        self.assertIn(phrase, text, phrase)
```

In `tests/test_evidence_docs.py::test_design_records_the_upstream_merge_contract`, change `self.assertIn("gh pr merge", design)` to `self.assertIn("factory/bin/forge mr merge", design)`. The spec (section 8.2) expected one `gh pr merge` to survive in `DESIGN.md`; the only two occurrences are the live flow diagram (l.47) and the current-contract paragraph (l.226), both of which section 7.3 rewrites, so the assertion moves to the new contract.

Run: `python3 -m unittest discover -s tests -v`
Expected: FAIL on the three new/changed assertions.

- [ ] **Step 2: Write the documentation**

- `README.md`: diagram line `approver ── APPROVE → sync, re-run gate, factory/bin/forge mr merge`; paragraph l.44 `calls factory/bin/forge mr merge`. New section after "Pipeline":

```markdown
## GitHub or GitLab

A project has exactly one forge, recorded as `"forge": "github"` or
`"forge": "gitlab"` in `factory/config.json`. `factory/install` detects it from
the `origin` remote (github.com, gitlab.com) and accepts `--forge github|gitlab`
for a self-hosted GitLab whose hostname does not say so. Authentication stays with the CLI:
`gh auth login` or `glab auth login` (`glab auth login --hostname gitlab.example.com`).
Every factory script and agent talks to the forge through `factory/bin/forge`;
none of them calls `gh` or `glab` directly.
```

- `DESIGN.md`: l.47 diagram uses `factory/bin/forge mr merge`; the paragraph at l.51-52 becomes "the deterministic stages are plain Python + `git` + `forge` — the one file that knows whether `gh` or `glab` runs underneath"; l.226 uses the same subcommand.
- `factory/README.md` l.109 `calls factory/bin/forge mr merge`, plus a `## Forge` subsection covering: the key and its default, detection and `--forge`, `gh auth login` vs `glab auth login`, one forge per project, `glab mr note create --resolvable=false` and its experimental status, `--auto-merge=false` and the post-merge state check, re-running `factory/labels` after a forge change, and the migration warning that `factory/install --force` replaces `factory/config.json` while a plain re-install is refused.
- `AGENTS.md`, under "Rules for agents": "Agents talk to the forge through `factory/bin/forge`, never through `gh` or `glab` directly, and write the path without a `./` prefix."

- [ ] **Step 3: Run the tests to verify they pass**

Run: `python3 -m unittest discover -s tests -v`
Expected: PASS.

- [ ] **Step 4: Run the gate**

Run: `FACTORY_PROJECT=. FACTORY_BASE=main bash factory/checks.sh`
Expected: `OK: all checks passed`.

- [ ] **Step 5: Commit**

```bash
git add README.md DESIGN.md factory/README.md AGENTS.md tests/test_install.py tests/test_evidence_docs.py
git commit -m "Document the forge choice, detection and migration"
```

---

## Final verification

- [ ] `python3 -m unittest discover -s tests -v` → all tests pass.
- [ ] `FACTORY_PROJECT=. FACTORY_BASE=main bash factory/checks.sh` → `OK: all checks passed`.
- [ ] `grep -rnE '\b(gh|glab)\b' factory/bin/job factory/bin/gate factory/bin/route factory/labels factory/install .opencode/` → no output; every match in the repo outside the docs is in `factory/bin/forge` and `tests/`.
- [ ] `factory/bin/forge` is executable (`test -x`), and `factory/install` copies it.
- [ ] `git log --oneline` shows the six task commits, one per task, in order.
