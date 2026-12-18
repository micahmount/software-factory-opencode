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
"""Fake gh/glab/gt/git: append the argv as JSON, replay <n>.out/.err/.status."""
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
GITEA_ISSUE_FIELDS = "number,title,body,author,state,url,labels,updated_at"
GITEA_MR_FIELDS = "number,title,body,author,state,draft,url,labels"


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
        for name in ("gh", "glab", "gt", "git"):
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

    # ---- GitHub translation table (spec section 6) -------------------------

    def test_github_issue_view_normalizes_the_payload(self):
        self.config()
        self.respond(stdout=json.dumps({
            "number": 12,
            "title": "Add a subtract function",
            "body": "Please add it.",
            "author": {"login": "alice"},
            "state": "OPEN",
            "url": "https://github.com/example/project/issues/12",
            "labels": [{"name": "factory"}],
            "updatedAt": "2026-12-16T09:00:00Z",
            "comments": [{"author": {"login": "bob"}, "body": "hi",
                          "createdAt": "2026-12-16T10:00:00Z"}],
        }))
        res = self.run_forge("issue", "view", "12")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(),
                         [["gh", "issue", "view", "12", "--json",
                           "number,title,body,author,state,url,labels,comments,updatedAt"]])
        self.assertEqual(json.loads(res.stdout), {
            "number": 12,
            "title": "Add a subtract function",
            "body": "Please add it.",
            "author": "alice",
            "state": "OPEN",
            "url": "https://github.com/example/project/issues/12",
            "labels": ["factory"],
            "updatedAt": "2026-12-16T09:00:00Z",
            "comments": [{"author": "bob", "body": "hi",
                          "createdAt": "2026-12-16T10:00:00Z"}],
        })

    def test_github_issue_view_tolerates_missing_comments(self):
        self.config()
        base = {"number": 12, "title": "T", "body": "B",
                "author": {"login": "alice"}, "state": "OPEN",
                "url": "https://github.com/example/project/issues/12",
                "labels": []}
        self.respond(stdout=json.dumps({**base, "comments": []}))
        self.respond(stdout=json.dumps(base))
        first = self.run_forge("issue", "view", "12")
        second = self.run_forge("issue", "view", "12")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(json.loads(first.stdout)["comments"], [])
        self.assertEqual(json.loads(second.stdout)["comments"], [])

    def test_github_issue_list_asks_for_the_normalized_fields(self):
        self.config()
        self.respond(stdout=json.dumps([{
            "number": 12, "title": "T", "body": "B",
            "author": {"login": "alice"}, "state": "OPEN",
            "url": "https://github.com/example/project/issues/12",
            "labels": [{"name": "factory"}],
            "updatedAt": "2026-12-16T09:00:00Z",
        }]))
        res = self.run_forge("issue", "list", "--label", "factory", "--state", "open")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(),
                         [["gh", "issue", "list", "--label", "factory", "--state", "open",
                           "--limit", "200", "--json",
                           "number,title,body,author,state,url,labels,updatedAt"]])
        self.assertEqual(json.loads(res.stdout), [{
            "number": 12, "title": "T", "body": "B", "author": "alice",
            "state": "OPEN", "url": "https://github.com/example/project/issues/12",
            "labels": ["factory"], "updatedAt": "2026-12-16T09:00:00Z",
            "comments": [],
        }])

    def test_github_mr_view_accepts_a_branch_and_maps_is_draft(self):
        self.config()
        self.respond(stdout=json.dumps({
            "number": 34,
            "title": "Add a subtract function",
            "body": "Closes #12",
            "author": {"login": "alice"},
            "state": "MERGED",
            "isDraft": True,
            "url": "https://github.com/example/project/pull/34",
            "labels": [{"name": "factory"}],
        }))
        res = self.run_forge("mr", "view", "factory/001-test")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(),
                         [["gh", "pr", "view", "factory/001-test", "--json", MR_FIELDS]])
        self.assertEqual(json.loads(res.stdout), {
            "number": 34, "title": "Add a subtract function", "body": "Closes #12",
            "author": "alice", "state": "MERGED",
            "url": "https://github.com/example/project/pull/34",
            "labels": ["factory"], "draft": True,
        })

    def test_github_mr_create_keeps_a_multiline_body_in_one_argument(self):
        self.config()
        body = "Closes #12\n\nSummary"
        self.respond(stdout="https://github.com/example/project/pull/34\n")
        res = self.run_forge("mr", "create", "--draft", "--title",
                             "Add a subtract function", "--body", body,
                             "--label", "factory")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(),
                         [["gh", "pr", "create", "--draft", "--title",
                           "Add a subtract function", "--body", body,
                           "--base", "main", "--label", "factory"]])
        self.assertEqual(json.loads(res.stdout),
                         {"number": 34, "url": "https://github.com/example/project/pull/34"})

    def test_github_issue_create_parses_the_printed_url(self):
        self.config()
        self.respond(stdout="https://github.com/example/project/issues/12\n")
        res = self.run_forge("issue", "create", "--title", "T", "--body", "B",
                             "--label", "factory")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(),
                         [["gh", "issue", "create", "--title", "T", "--body", "B",
                           "--label", "factory"]])
        self.assertEqual(json.loads(res.stdout),
                         {"number": 12, "url": "https://github.com/example/project/issues/12"})

    def test_github_mr_merge_uses_the_configured_method_and_rereads_the_state(self):
        self.config()
        self.respond(stdout="")
        self.respond(stdout=json.dumps({
            "number": 34, "title": "T", "body": "B",
            "author": {"login": "alice"}, "state": "MERGED", "isDraft": False,
            "url": "https://github.com/example/project/pull/34", "labels": [],
        }))
        res = self.run_forge("mr", "merge", "34")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [
            ["gh", "pr", "merge", "34", "--squash"],
            ["gh", "pr", "view", "34", "--json", MR_FIELDS],
        ])
        self.assertEqual(json.loads(res.stdout), {"number": 34, "state": "MERGED"})

    def test_github_mr_merge_fails_when_the_state_is_not_merged(self):
        self.config()
        self.respond(stdout="")
        self.respond(stdout=json.dumps({
            "number": 34, "title": "T", "body": "B",
            "author": {"login": "alice"}, "state": "OPEN", "isDraft": False,
            "url": "https://github.com/example/project/pull/34", "labels": [],
        }))
        res = self.run_forge("mr", "merge", "34")
        self.assertEqual(res.returncode, 1)
        self.assertIn("OPEN", res.stderr)
        self.assertEqual(res.stdout, "")

    def test_github_mr_merge_pins_the_head_commit_when_given_a_sha(self):
        self.config()
        self.respond(stdout="")
        self.respond(stdout=json.dumps({
            "number": 34, "title": "T", "body": "B",
            "author": {"login": "alice"}, "state": "MERGED", "isDraft": False,
            "url": "https://github.com/example/project/pull/34", "labels": [],
        }))
        res = self.run_forge("mr", "merge", "34", "--sha", "abc1234def")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls()[0],
                         ["gh", "pr", "merge", "34", "--squash",
                          "--match-head-commit", "abc1234def"])

    def test_gitlab_mr_merge_pins_the_head_commit_when_given_a_sha(self):
        self.config(forge="gitlab")
        self.respond(stdout="")
        self.respond(stdout=json.dumps(self.gitlab_mr(state="merged")))
        res = self.run_forge("mr", "merge", "34", "--sha", "abc1234def")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls()[0],
                         ["glab", "mr", "merge", "34", "--squash",
                          "--sha", "abc1234def", "--auto-merge=false", "--yes"])

    def test_mr_merge_refuses_a_sha_that_is_not_a_commit_id(self):
        for forge in ("github", "gitlab", "gitea"):
            self.config(forge=forge)
            for bad in ("--admin", "main", "abc", "abc1234; rm -rf /"):
                with self.subTest(forge=forge, sha=bad):
                    res = self.run_forge("mr", "merge", "34", f"--sha={bad}")
                    self.assertEqual(res.returncode, 2)
                    self.assertEqual(res.stdout, "")
        self.assertEqual(self.calls(), [])

    def test_github_mr_list_state_mapping(self):
        self.config()
        rows = [{"number": 34, "url": "https://github.com/example/project/pull/34"}]
        self.respond(stdout=json.dumps(rows))
        self.respond(stdout=json.dumps(rows))
        first = self.run_forge("mr", "list", "--head", "factory/001-test")
        second = self.run_forge("mr", "list", "--head", "factory/001-test",
                                "--state", "closed")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.calls(), [
            ["gh", "pr", "list", "--head", "factory/001-test", "--state", "open",
             "--json", "number,url"],
            ["gh", "pr", "list", "--head", "factory/001-test", "--state", "closed",
             "--json", "number,url"],
        ])
        self.assertEqual(json.loads(first.stdout), rows)
        self.assertEqual(json.loads(second.stdout), rows)

    def test_github_issue_label_repeats_the_flag_per_label(self):
        self.config()
        res = self.run_forge("issue", "label", "12", "--add",
                             "factory,factory:needs-human",
                             "--remove", "factory:needs-info")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(),
                         [["gh", "issue", "edit", "12",
                           "--add-label", "factory",
                           "--add-label", "factory:needs-human",
                           "--remove-label", "factory:needs-info"]])

    def test_github_label_create_is_forced(self):
        self.config()
        first = self.run_forge("label", "create", "--name", "factory",
                               "--color", "1D76DB", "--description", "D")
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self.run_forge("label", "create", "--name", "factory",
                                "--color", "1D76DB", "--description", "D",
                                "--repo", "owner/repo")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.calls(), [
            ["gh", "label", "create", "factory", "--force", "--color", "1D76DB",
             "--description", "D"],
            ["gh", "label", "create", "factory", "--force", "--color", "1D76DB",
             "--description", "D", "--repo", "owner/repo"],
        ])

    def test_github_simple_mr_and_issue_commands(self):
        self.config()
        for _ in range(4):
            self.respond()
        runs = [
            ("issue", "comment", "12", "--body", "hi"),
            ("mr", "comment", "34", "--body", "hi"),
            ("mr", "ready", "34"),
            ("mr", "close", "34"),
        ]
        for args in runs:
            res = self.run_forge(*args)
            self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [
            ["gh", "issue", "comment", "12", "--body", "hi"],
            ["gh", "pr", "comment", "34", "--body", "hi"],
            ["gh", "pr", "ready", "34"],
            ["gh", "pr", "close", "34"],
        ])

    # ---- GitLab translation table (spec section 6) --------------------------

    def gitlab_issue(self, **overrides):
        issue = {"iid": 12, "title": "T", "description": "B",
                 "author": {"username": "alice"}, "state": "opened",
                 "web_url": "https://gitlab.example.com/g/p/-/issues/12",
                 "labels": []}
        issue.update(overrides)
        return issue

    def gitlab_mr(self, **overrides):
        mr = {"iid": 34, "title": "T", "description": "B",
              "author": {"username": "alice"}, "state": "opened",
              "web_url": "https://gitlab.example.com/g/p/-/merge_requests/34",
              "labels": []}
        mr.update(overrides)
        return mr

    def test_gitlab_issue_view_fetches_notes_separately_and_drops_system_notes(self):
        self.config(forge="gitlab")
        self.respond(stdout=json.dumps(self.gitlab_issue(
            title="Add a subtract function", description="Please add it.",
            labels=["factory"])))
        self.respond(stdout=json.dumps([
            {"body": "assigned to @alice", "system": True,
             "author": {"username": "alice"},
             "created_at": "2026-12-16T09:00:00Z"},
            {"body": "hi", "author": {"username": "bob"},
             "created_at": "2026-12-16T10:00:00Z"},
        ]))
        res = self.run_forge("issue", "view", "12")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [
            ["glab", "issue", "view", "12", "--output", "json"],
            ["glab", "api", "projects/:fullpath/issues/12/notes?sort=asc",
             "--paginate"],
        ])
        self.assertEqual(json.loads(res.stdout), {
            "number": 12,
            "title": "Add a subtract function",
            "body": "Please add it.",
            "author": "alice",
            "state": "OPEN",
            "url": "https://gitlab.example.com/g/p/-/issues/12",
            "labels": ["factory"],
            "updatedAt": "",
            "comments": [{"author": "bob", "body": "hi",
                          "createdAt": "2026-12-16T10:00:00Z"}],
        })

    def test_gitlab_issue_view_tolerates_missing_notes(self):
        self.config(forge="gitlab")
        self.respond(stdout=json.dumps(self.gitlab_issue()))
        self.respond(stdout="null")
        res = self.run_forge("issue", "view", "12")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)["comments"], [])

    def test_gitlab_issue_list_walks_pages_until_a_short_one(self):
        self.config(forge="gitlab")
        def page(*iids):
            return json.dumps([self.gitlab_issue(iid=iid) for iid in iids])
        self.respond(stdout=page(*range(1, 101)))
        self.respond(stdout=page(101))
        res = self.run_forge("issue", "list", "--label", "factory")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [
            ["glab", "issue", "list", "--label", "factory", "--per-page", "100",
             "--page", "1", "--output", "json"],
            ["glab", "issue", "list", "--label", "factory", "--per-page", "100",
             "--page", "2", "--output", "json"],
        ])
        issues = json.loads(res.stdout)
        self.assertEqual(len(issues), 101)
        self.assertEqual(issues[0]["number"], 1)
        self.assertEqual(issues[-1]["number"], 101)

    def test_gitlab_issue_list_maps_state_filters(self):
        self.config(forge="gitlab")
        one = json.dumps([self.gitlab_issue()])
        self.respond(stdout=one)
        self.respond(stdout=one)
        first = self.run_forge("issue", "list", "--state", "closed")
        second = self.run_forge("issue", "list", "--state", "all")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.calls(), [
            ["glab", "issue", "list", "--closed", "--per-page", "100",
             "--page", "1", "--output", "json"],
            ["glab", "issue", "list", "--all", "--per-page", "100",
             "--page", "1", "--output", "json"],
        ])

    def test_gitlab_mr_view_maps_work_in_progress_and_states(self):
        self.config(forge="gitlab")
        self.respond(stdout=json.dumps(self.gitlab_mr(state="merged",
                                                      work_in_progress=True)))
        self.respond(stdout=json.dumps(self.gitlab_mr()))
        self.respond(stdout=json.dumps(self.gitlab_mr(title="Draft: T")))
        first = self.run_forge("mr", "view", "34")
        second = self.run_forge("mr", "view", "34")
        third = self.run_forge("mr", "view", "34")
        for res in (first, second, third):
            self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(first.stdout)["draft"], True)
        self.assertEqual(json.loads(first.stdout)["state"], "MERGED")
        self.assertEqual(json.loads(second.stdout)["draft"], False)
        self.assertEqual(json.loads(second.stdout)["state"], "OPEN")
        self.assertEqual(json.loads(third.stdout)["draft"], True)

    def test_gitlab_mr_view_accepts_a_branch(self):
        self.config(forge="gitlab")
        self.respond(stdout=json.dumps(self.gitlab_mr()))
        res = self.run_forge("mr", "view", "factory/001-test")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(),
                         [["glab", "mr", "view", "factory/001-test",
                           "--output", "json"]])
        self.assertEqual(json.loads(res.stdout)["number"], 34)

    def test_gitlab_mr_list_uses_the_source_branch(self):
        self.config(forge="gitlab")
        self.respond(stdout=json.dumps([
            {"iid": 34,
             "web_url": "https://gitlab.example.com/g/p/-/merge_requests/34"}]))
        res = self.run_forge("mr", "list", "--head", "factory/001-test")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(),
                         [["glab", "mr", "list", "--source-branch",
                           "factory/001-test", "--output", "json"]])
        self.assertEqual(json.loads(res.stdout), [
            {"number": 34,
             "url": "https://gitlab.example.com/g/p/-/merge_requests/34"}])

    def test_gitlab_mr_create_reads_the_mr_back_by_branch(self):
        self.config(forge="gitlab")
        self.respond(stdout="")
        self.respond(stdout="factory/001-test\n")
        self.respond(stdout=json.dumps(self.gitlab_mr(
            title="Add a subtract function", work_in_progress=True)))
        res = self.run_forge("mr", "create", "--draft", "--title", "T",
                             "--body", "B", "--label", "factory")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [
            ["glab", "mr", "create", "--draft", "--title", "T",
             "--description", "B", "--target-branch", "main",
             "--label", "factory", "--yes", "--push=false"],
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            ["glab", "mr", "view", "factory/001-test", "--output", "json"],
        ])
        self.assertEqual(json.loads(res.stdout), {
            "number": 34,
            "url": "https://gitlab.example.com/g/p/-/merge_requests/34"})

    def test_gitlab_mr_merge_disables_auto_merge(self):
        self.config(forge="gitlab")
        self.respond(stdout="")
        self.respond(stdout=json.dumps(self.gitlab_mr(state="merged")))
        res = self.run_forge("mr", "merge", "34")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [
            ["glab", "mr", "merge", "34", "--squash", "--auto-merge=false",
             "--yes"],
            ["glab", "mr", "view", "34", "--output", "json"],
        ])
        self.assertEqual(json.loads(res.stdout), {"number": 34, "state": "MERGED"})

    def test_gitlab_mr_merge_rebase_and_merge_commit(self):
        self.config(forge="gitlab")
        for _ in range(2):
            self.respond(stdout="")
            self.respond(stdout=json.dumps(self.gitlab_mr(state="merged")))
        first = self.run_forge("mr", "merge", "34", "--method", "rebase")
        second = self.run_forge("mr", "merge", "34", "--method", "merge")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.calls(), [
            ["glab", "mr", "merge", "34", "--rebase", "--auto-merge=false",
             "--yes"],
            ["glab", "mr", "view", "34", "--output", "json"],
            ["glab", "mr", "merge", "34", "--auto-merge=false", "--yes"],
            ["glab", "mr", "view", "34", "--output", "json"],
        ])

    def test_gitlab_mr_comment_is_never_resolvable(self):
        self.config(forge="gitlab")
        self.respond()
        res = self.run_forge("mr", "comment", "34", "--body", "hi")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(),
                         [["glab", "mr", "note", "create", "34", "--message",
                           "hi", "--resolvable=false"]])

    def test_gitlab_mr_ready_and_close(self):
        self.config(forge="gitlab")
        self.respond()
        self.respond()
        first = self.run_forge("mr", "ready", "34")
        second = self.run_forge("mr", "close", "34")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.calls(), [
            ["glab", "mr", "update", "34", "--ready", "--yes"],
            ["glab", "mr", "close", "34"],
        ])

    def test_gitlab_issue_comment_and_label(self):
        self.config(forge="gitlab")
        self.respond()
        self.respond()
        first = self.run_forge("issue", "comment", "12", "--body", "hi")
        second = self.run_forge("issue", "label", "12", "--add", "a,b",
                                "--remove", "c")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.calls(), [
            ["glab", "issue", "note", "12", "--message", "hi"],
            ["glab", "issue", "update", "12", "--label", "a", "--label", "b",
             "--unlabel", "c"],
        ])

    def test_gitlab_label_create_is_idempotent(self):
        self.config(forge="gitlab")
        self.respond(stdout=json.dumps([{"name": "factory"}]))
        first = self.run_forge("label", "create", "--name", "factory",
                               "--color", "1D76DB", "--description", "D")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.respond(stdout=json.dumps([]))
        self.respond()
        second = self.run_forge("label", "create", "--name", "factory",
                                "--color", "1D76DB", "--description", "D")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.calls(), [
            ["glab", "label", "list", "--output", "json", "-P", "100"],
            ["glab", "label", "list", "--output", "json", "-P", "100"],
            ["glab", "label", "create", "--name", "factory", "--color",
             "#1D76DB", "--description", "D"],
        ])

    def test_gitlab_label_list_scopes_the_existence_check_to_the_repo(self):
        self.config(forge="gitlab")
        self.respond(stdout=json.dumps([]))
        self.respond()
        res = self.run_forge("label", "create", "--name", "factory",
                             "--color", "1D76DB", "--description", "D",
                             "--repo", "owner/repo")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [
            ["glab", "label", "list", "--output", "json", "-P", "100",
             "--repo", "owner/repo"],
            ["glab", "label", "create", "--name", "factory", "--color",
             "#1D76DB", "--description", "D", "--repo", "owner/repo"],
        ])

    def test_gitlab_issue_create_reads_web_url(self):
        self.config(forge="gitlab")
        self.respond(stdout=json.dumps(
            {"iid": 12, "web_url": "https://gitlab.example.com/g/p/-/issues/12"}))
        res = self.run_forge("issue", "create", "--title", "T", "--body", "B",
                             "--label", "factory")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(),
                         [["glab", "api", "projects/:fullpath/issues", "-X",
                           "POST", "-f", "title=T", "-f", "description=B",
                           "-f", "labels=factory"]])
        self.assertEqual(json.loads(res.stdout), {
            "number": 12,
            "url": "https://gitlab.example.com/g/p/-/issues/12"})

    def test_label_names_and_objects_normalize_identically(self):
        for forge in ("github", "gitlab"):
            for labels in (["a"], [{"name": "a"}]):
                self.config(forge=forge)
                if forge == "github":
                    self.respond(stdout=json.dumps({
                        "number": 12, "title": "T", "body": "B",
                        "author": {"login": "alice"}, "state": "OPEN",
                        "url": "https://github.com/g/p/issues/12",
                        "labels": labels, "comments": []}))
                else:
                    self.respond(stdout=json.dumps(self.gitlab_issue(labels=labels)))
                    self.respond(stdout="[]")
                with self.subTest(forge=forge, labels=labels):
                    res = self.run_forge("issue", "view", "12")
                    self.assertEqual(res.returncode, 0, res.stderr)
                    self.assertEqual(json.loads(res.stdout)["labels"], ["a"])

    def test_gitlab_mr_merge_fails_when_the_mr_stays_open(self):
        self.config(forge="gitlab")
        self.respond(stdout="")
        self.respond(stdout=json.dumps(
            self.gitlab_mr(detailed_merge_status="ci_must_pass")))
        res = self.run_forge("mr", "merge", "34")
        self.assertEqual(res.returncode, 1)
        self.assertIn("OPEN", res.stderr)
        self.assertIn("ci_must_pass", res.stderr)
        self.assertEqual(res.stdout, "")

    # ---- Gitea translation table (spec section 5) ---------------------------

    def gitea_issue(self, **overrides):
        issue = {"number": 12, "title": "T", "body": "B", "author": "alice",
                 "state": "open",
                 "url": "https://gitea.example.com/g/p/issues/12",
                 "labels": [], "updated_at": "2026-12-18T09:00:00Z"}
        issue.update(overrides)
        return issue

    def gitea_mr(self, **overrides):
        mr = {"number": 34, "title": "T", "body": "B", "author": "alice",
              "state": "open", "draft": False,
              "url": "https://gitea.example.com/g/p/pulls/34", "labels": []}
        mr.update(overrides)
        return mr

    def test_gitea_issue_view_reads_comments_with_a_second_call(self):
        self.config(forge="gitea")
        self.respond(stdout=json.dumps(self.gitea_issue(
            title="Add a subtract function",
            labels=[{"name": "factory", "color": "00ff00"}])))
        self.respond(stdout=json.dumps([
            {"author": "bob", "body": "hi",
             "created_at": "2026-12-18T10:00:00Z"}]))
        res = self.run_forge("issue", "view", "12")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [
            ["gt", "issue", "view", "12", "--json", GITEA_ISSUE_FIELDS,
             "--no-input"],
            ["gt", "issue", "comment", "list", "12", "--json",
             "author,body,created_at", "--limit", "1000", "--no-input"],
        ])
        self.assertEqual(json.loads(res.stdout), {
            "number": 12,
            "title": "Add a subtract function",
            "body": "B",
            "author": "alice",
            "state": "OPEN",
            "url": "https://gitea.example.com/g/p/issues/12",
            "labels": ["factory"],
            "updatedAt": "2026-12-18T09:00:00Z",
            "comments": [{"author": "bob", "body": "hi",
                          "createdAt": "2026-12-18T10:00:00Z"}],
        })

    def test_gitea_issue_view_tolerates_no_comments(self):
        self.config(forge="gitea")
        self.respond(stdout=json.dumps(self.gitea_issue()))
        self.respond(stdout="[]")
        res = self.run_forge("issue", "view", "12")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)["comments"], [])

    def test_gitea_issue_list_asks_for_the_normalized_fields(self):
        self.config(forge="gitea")
        self.respond(stdout=json.dumps([self.gitea_issue()]))
        self.respond(stdout=json.dumps([self.gitea_issue()]))
        first = self.run_forge("issue", "list", "--label", "factory",
                               "--state", "open")
        second = self.run_forge("issue", "list", "--state", "all")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.calls(), [
            ["gt", "issue", "list", "--label", "factory", "--state", "open",
             "--limit", "200", "--json", GITEA_ISSUE_FIELDS, "--no-input"],
            ["gt", "issue", "list", "--state", "all", "--limit", "200",
             "--json", GITEA_ISSUE_FIELDS, "--no-input"],
        ])
        self.assertEqual(json.loads(first.stdout)[0]["number"], 12)

    def test_gitea_mr_view_maps_state_and_accepts_a_branch(self):
        self.config(forge="gitea")
        self.respond(stdout=json.dumps(self.gitea_mr(state="merged")))
        res = self.run_forge("mr", "view", "factory/001-test")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [
            ["gt", "pr", "view", "factory/001-test", "--json",
             GITEA_MR_FIELDS, "--no-input"]])
        out = json.loads(res.stdout)
        self.assertEqual(out["state"], "MERGED")
        self.assertIs(out["draft"], False)
        self.assertEqual(out["author"], "alice")

    def test_gitea_mr_view_derives_draft_from_the_title(self):
        self.config(forge="gitea")
        for title in ("WIP: T", "[wip] T", "Wipe the cache"):
            self.respond(stdout=json.dumps(self.gitea_mr(title=title)))
        results = [self.run_forge("mr", "view", "34") for _ in range(3)]
        for res in results:
            self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual([json.loads(r.stdout)["draft"] for r in results],
                         [True, True, False])

    def test_gitea_mr_list_filters_by_head_and_state(self):
        self.config(forge="gitea")
        rows = [{"number": 34, "url": "https://gitea.example.com/g/p/pulls/34"}]
        self.respond(stdout=json.dumps(rows))
        res = self.run_forge("mr", "list", "--head", "factory/001-test",
                             "--state", "merged")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [
            ["gt", "pr", "list", "--head", "factory/001-test", "--state",
             "merged", "--json", "number,url", "--no-input"]])
        self.assertEqual(json.loads(res.stdout), rows)

    def test_gitea_whoami_parses_the_api_user_json(self):
        self.config(forge="gitea")
        self.respond(stdout=json.dumps({"login": "alice"}))
        res = self.run_forge("whoami")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [["gt", "api", "user", "--no-input"]])
        self.assertEqual(res.stdout, "alice\n")

    def test_gitea_issue_create_reads_the_json(self):
        self.config(forge="gitea")
        created = {"number": 12,
                   "url": "https://gitea.example.com/g/p/issues/12"}
        self.respond(stdout=json.dumps(created))
        res = self.run_forge("issue", "create", "--title", "T", "--body", "B",
                             "--label", "factory")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [
            ["gt", "issue", "create", "--title", "T", "--body", "B",
             "--label", "factory", "--json", "number,url", "--no-input"]])
        self.assertEqual(json.loads(res.stdout), created)

    def test_gitea_issue_comment_and_label(self):
        self.config(forge="gitea")
        self.respond()
        self.respond()
        first = self.run_forge("issue", "comment", "12", "--body", "hi")
        second = self.run_forge("issue", "label", "12", "--add", "a,b",
                                "--remove", "c")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.calls(), [
            ["gt", "issue", "comment", "12", "--body", "hi", "--no-input"],
            ["gt", "issue", "edit", "12", "--add-label", "a", "--add-label",
             "b", "--remove-label", "c", "--no-input"],
        ])

    def test_gitea_mr_create_keeps_a_multiline_body_in_one_argument(self):
        self.config(forge="gitea")
        body = "Closes #12\n\nSummary"
        created = {"number": 34,
                   "url": "https://gitea.example.com/g/p/pulls/34"}
        self.respond(stdout=json.dumps(created))
        res = self.run_forge("mr", "create", "--draft", "--title", "T",
                             "--body", body, "--label", "factory")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [
            ["gt", "pr", "create", "--draft", "--title", "T", "--body", body,
             "--base", "main", "--label", "factory", "--json", "number,url",
             "--no-input"]])
        self.assertEqual(json.loads(res.stdout), created)

    def test_gitea_mr_ready_strips_the_wip_prefix(self):
        self.config(forge="gitea")
        self.respond(stdout=json.dumps(self.gitea_mr(title="WIP: T")))
        self.respond()
        self.respond(stdout=json.dumps(self.gitea_mr(title="[WIP] T")))
        self.respond()
        for _ in range(2):
            res = self.run_forge("mr", "ready", "34")
            self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [
            ["gt", "pr", "view", "34", "--json", GITEA_MR_FIELDS, "--no-input"],
            ["gt", "pr", "edit", "34", "--title", "T", "--no-input"],
            ["gt", "pr", "view", "34", "--json", GITEA_MR_FIELDS, "--no-input"],
            ["gt", "pr", "edit", "34", "--title", "T", "--no-input"],
        ])

    def test_gitea_mr_ready_calls_pr_ready_when_the_title_is_clean(self):
        self.config(forge="gitea")
        self.respond(stdout=json.dumps(self.gitea_mr(title="T")))
        self.respond()
        res = self.run_forge("mr", "ready", "34")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls()[1],
                         ["gt", "pr", "ready", "34", "--no-input"])

    def test_gitea_mr_comment_and_close(self):
        self.config(forge="gitea")
        self.respond()
        self.respond()
        first = self.run_forge("mr", "comment", "34", "--body", "hi")
        second = self.run_forge("mr", "close", "34")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.calls(), [
            ["gt", "pr", "comment", "34", "--body", "hi", "--no-input"],
            ["gt", "pr", "close", "34", "--no-input"],
        ])

    def test_gitea_mr_merge_pins_the_head_commit_and_rereads_the_state(self):
        self.config(forge="gitea")
        self.respond()
        self.respond(stdout=json.dumps(self.gitea_mr(state="merged")))
        res = self.run_forge("mr", "merge", "34", "--sha", "abc1234def")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [
            ["gt", "pr", "merge", "34", "--squash", "--match-head-commit",
             "abc1234def", "--yes", "--no-input"],
            ["gt", "pr", "view", "34", "--json", GITEA_MR_FIELDS, "--no-input"],
        ])
        self.assertEqual(json.loads(res.stdout), {"number": 34, "state": "MERGED"})

    def test_gitea_mr_merge_methods(self):
        self.config(forge="gitea")
        for _ in range(3):
            self.respond()
            self.respond(stdout=json.dumps(self.gitea_mr(state="merged")))
        for method in ("merge", "rebase"):
            res = self.run_forge("mr", "merge", "34", "--method", method)
            self.assertEqual(res.returncode, 0, res.stderr)
        res = self.run_forge("mr", "merge", "34")
        self.assertEqual(res.returncode, 0, res.stderr)
        merges = [c for c in self.calls() if c[1:3] == ["pr", "merge"]]
        self.assertEqual(merges, [
            ["gt", "pr", "merge", "34", "--merge", "--yes", "--no-input"],
            ["gt", "pr", "merge", "34", "--rebase", "--yes", "--no-input"],
            ["gt", "pr", "merge", "34", "--squash", "--yes", "--no-input"],
        ])

    def test_gitea_mr_merge_fails_when_the_state_is_not_merged(self):
        self.config(forge="gitea")
        self.respond()
        self.respond(stdout=json.dumps(self.gitea_mr(state="open")))
        res = self.run_forge("mr", "merge", "34")
        self.assertEqual(res.returncode, 1)
        self.assertIn("OPEN", res.stderr)
        self.assertEqual(res.stdout, "")

    def test_gitea_mr_merge_propagates_a_moved_head(self):
        self.config(forge="gitea")
        message = "the head of pull request x#34 (T) is d1164ed, not deadbee"
        self.respond(status=1, stderr=f"{message}\n")
        res = self.run_forge("mr", "merge", "34", "--sha", "deadbee")
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stderr, f"forge: {message}\n")
        self.assertEqual(res.stdout, "")
        self.assertEqual(len(self.calls()), 1)

    def test_gitea_label_create_is_forced_and_drops_the_hash(self):
        self.config(forge="gitea")
        self.respond()
        self.respond()
        first = self.run_forge("label", "create", "--name", "factory",
                               "--color", "#1D76DB", "--description", "D",
                               "--repo", "owner/repo")
        second = self.run_forge("label", "create", "--name", "factory",
                                "--color", "1D76DB", "--description", "D")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.calls(), [
            ["gt", "label", "create", "factory", "--force", "--color",
             "1D76DB", "--description", "D", "--repo", "owner/repo",
             "--no-input"],
            ["gt", "label", "create", "factory", "--force", "--color",
             "1D76DB", "--description", "D", "--no-input"],
        ])

    # ---- Setup errors and tracing ------------------------------------------

    def test_github_whoami_parses_the_api_user_json(self):
        self.config()
        self.respond(stdout=json.dumps({"login": "alice"}))
        res = self.run_forge("whoami")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [["gh", "api", "user"]])
        self.assertEqual(res.stdout, "alice\n")

    def test_gitlab_whoami_parses_the_api_user_json_without_jq(self):
        # Some glab versions ship without the --jq flag, so forge parses the
        # JSON itself instead of delegating the filtering.
        self.config(forge="gitlab")
        self.respond(stdout=json.dumps({"username": "alice"}))
        res = self.run_forge("whoami")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), [["glab", "api", "user"]])
        self.assertEqual(res.stdout, "alice\n")

    def test_missing_config_is_a_setup_error(self):
        res = self.run_forge("whoami")
        self.assertEqual(res.returncode, 2)
        self.assertIn("factory/config.json", res.stderr)
        self.assertEqual(res.stdout, "")

    def test_invalid_json_is_a_setup_error(self):
        (self.root / "factory" / "config.json").write_text("{")
        res = self.run_forge("whoami")
        self.assertEqual(res.returncode, 2)
        self.assertIn("not valid JSON", res.stderr)
        self.assertEqual(res.stdout, "")

    def test_unknown_forge_value_is_a_setup_error(self):
        self.config(forge="bitbucket")
        res = self.run_forge("whoami")
        self.assertEqual(res.returncode, 2)
        self.assertIn("bitbucket", res.stderr)
        self.assertIn("github, gitlab or gitea", res.stderr)

    def test_invalid_merge_method_is_a_setup_error_on_every_forge(self):
        # argparse does not validate the config-derived --method default, so
        # forge itself must reject an unknown merge_method before any backend
        # call: exit 2, never GitHub's exit 1 and never a GitLab silent fallback.
        for forge in ("github", "gitlab", "gitea"):
            self.config(forge=forge, merge_method="reorg")
            with self.subTest(forge=forge):
                res = self.run_forge("mr", "merge", "34")
                self.assertEqual(res.returncode, 2)
                self.assertTrue(res.stderr.startswith("forge: "))
                self.assertIn("reorg", res.stderr)
                self.assertIn("squash", res.stderr)
                self.assertEqual(res.stdout, "")
        self.assertEqual(self.calls(), [])

    def test_missing_backend_is_a_setup_error(self):
        self.config(forge="gitlab")
        (self.fakebin / "glab").unlink()
        res = self.run_forge(
            "whoami",
            env={"PATH": f"{self.fakebin}{os.pathsep}{Path(sys.executable).parent}"})
        self.assertEqual(res.returncode, 2)
        self.assertIn("glab", res.stderr)

    def test_missing_gt_is_a_setup_error(self):
        self.config(forge="gitea")
        (self.fakebin / "gt").unlink()
        res = self.run_forge(
            "whoami",
            env={"PATH": f"{self.fakebin}{os.pathsep}{Path(sys.executable).parent}"})
        self.assertEqual(res.returncode, 2)
        self.assertIn("gt", res.stderr)

    def test_backend_failure_propagates_as_exit_1(self):
        self.config()
        self.respond(status=1, stderr="boom\nsecond line\n")
        res = self.run_forge("whoami")
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stderr, "forge: boom\n")
        self.assertEqual(res.stdout, "")

    def test_debug_traces_the_delegated_command(self):
        self.config()
        self.respond(stdout=json.dumps({"login": "alice"}))
        traced = self.run_forge("whoami", env={"FACTORY_DEBUG": "1"})
        self.assertEqual(traced.returncode, 0, traced.stderr)
        self.assertIn("forge: gh api user", traced.stderr)
        self.respond(stdout=json.dumps({"login": "alice"}))
        quiet = self.run_forge("whoami")
        self.assertEqual(quiet.returncode, 0, quiet.stderr)
        self.assertEqual(quiet.stderr, "")


if __name__ == "__main__":
    unittest.main()
