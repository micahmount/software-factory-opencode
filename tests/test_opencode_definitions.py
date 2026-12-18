"""Tests for the OpenCode agent, command and project configuration port."""

import json
import re
import unittest

import yaml

from support import REPO, load_script

AGENTS = REPO / ".opencode" / "agents"
COMMAND = REPO / ".opencode" / "commands" / "factory.md"
CONFIG = REPO / "opencode.json"

EXPECTED_MODELS = {
    "intake": "anthropic/claude-fable-5-2",
    "spec-writer": "anthropic/claude-opus-5-5",
    "builder": "anthropic/claude-opus-5-5",
    "reviewer-code": "anthropic/claude-sonnet-5-5",
    "reviewer-security": "anthropic/claude-opus-5-5",
    "reviewer-ux": "anthropic/claude-sonnet-5-5",
    "reviewer-ui": "anthropic/claude-haiku-5-5",
    "approver": "anthropic/claude-opus-5-5",
}


def frontmatter(text):
    assert text.startswith("---\n"), "file has no YAML frontmatter"
    return yaml.safe_load(text.split("---\n", 2)[1])


def permissions(meta):
    return {(rule["action"], rule.get("resource")): rule["effect"]
            for rule in meta.get("permissions", [])}


class AgentDefinitionsTests(unittest.TestCase):
    def test_all_eight_agents_are_opencode_subagents(self):
        self.assertEqual(
            sorted(p.stem for p in AGENTS.glob("*.md")), sorted(EXPECTED_MODELS)
        )
        for name, model in EXPECTED_MODELS.items():
            meta = frontmatter((AGENTS / f"{name}.md").read_text())
            self.assertEqual(meta.get("mode"), "subagent", name)
            self.assertEqual(meta.get("model"), model, name)
            self.assertTrue(meta.get("description"), name)
            for legacy in ("tools", "hooks", "name", "permission", "prompt"):
                self.assertNotIn(legacy, meta, f"{name} still has {legacy}")

    def test_agent_permissions_match_their_remit(self):
        for name in EXPECTED_MODELS:
            meta = frontmatter((AGENTS / f"{name}.md").read_text())
            rules = permissions(meta)
            self.assertEqual(rules.get(("subagent", "*")), "deny", name)
            self.assertEqual(rules.get(("execute", "*")), "deny", name)
            self.assertEqual(rules.get(("question", "*")), "deny", name)
            self.assertEqual(rules.get(("read", "*")), "allow", name)
        self.assertEqual(
            permissions(frontmatter((AGENTS / "intake.md").read_text())).get(("shell", "*")),
            "deny",
        )
        for name in ("spec-writer", "builder", "reviewer-code", "approver"):
            self.assertEqual(
                permissions(frontmatter((AGENTS / f"{name}.md").read_text())).get(("shell", "*")),
                "allow",
                name,
            )
        for name in ("reviewer-code", "reviewer-security", "reviewer-ux", "reviewer-ui"):
            self.assertEqual(
                permissions(frontmatter((AGENTS / f"{name}.md").read_text())).get(("edit", "*")),
                "deny",
                name,
            )

    def test_no_claude_harness_language_survives(self):
        banned = ("Claude", "CLAUDE", ".claude", "SendMessage", "Agent tool",
                  "subagent_type", "agent_transcript_path")
        for path in list(AGENTS.glob("*.md")) + [COMMAND]:
            text = path.read_text()
            for word in banned:
                self.assertNotIn(word, text, f"{word} found in {path}")

    def test_shell_agents_cannot_merge_or_push_to_the_base_directly(self):
        # The sanctioned merge is `factory/bin/forge mr merge` behind the gate;
        # every agent allowed to run a shell must not be able to bypass it with
        # a raw forge CLI merge, an ungated forge merge, or a push straight
        # onto the base branch.
        shell_agents = ("spec-writer", "builder", "reviewer-code",
                        "reviewer-security", "reviewer-ux", "reviewer-ui",
                        "approver")
        for name in shell_agents:
            rules = permissions(frontmatter((AGENTS / f"{name}.md").read_text()))
            self.assertEqual(rules.get(("shell", "gh pr merge *")), "deny", name)
            self.assertEqual(rules.get(("shell", "glab mr merge *")), "deny", name)
            self.assertEqual(rules.get(("shell", "gt pr merge *")), "deny", name)
            self.assertEqual(rules.get(("shell", "git push origin HEAD:main")),
                             "deny", name)
            self.assertEqual(rules.get(("shell", "factory/bin/forge mr merge *")),
                             "deny", name)
            self.assertEqual(rules.get(("shell", "./factory/bin/forge mr merge *")),
                             "deny", name)


class CommandTests(unittest.TestCase):
    def test_factory_command_uses_the_opencode_subagent_contract(self):
        self.assertTrue(COMMAND.exists())
        text = COMMAND.read_text()
        meta = frontmatter(text)
        self.assertTrue(meta.get("description"))
        self.assertIn("$ARGUMENTS", text)
        for phrase in ("subagent", "sessionID", "job session", "job merge",
                       "Job folder:", "quoted data", "base_branch"):
            self.assertIn(phrase, text, phrase)
        self.assertIn("factory/bin/forge mr merge", text)
        self.assertIn("/factory run", text)

    def test_approver_decision_semantics_match_upstream(self):
        command = COMMAND.read_text()
        approver = (AGENTS / "approver.md").read_text()
        for phrase in ("job merge <id>", "factory/bin/forge mr merge", "APPROVE", "ESCALATE"):
            self.assertIn(phrase, command, phrase)
        self.assertNotIn("job handoff", command)
        self.assertNotIn("human makes the final merge", command)
        self.assertIn("merges the PR with no human looking", approver)
        self.assertIn("factory/bin/forge mr merge", approver)
        for condition in ("money, access or identity", "deploy, CI or hosting",
                          "database schema", "adds a\n  dependency",
                          "product or business decision"):
            self.assertIn(condition, approver, condition)
        self.assertNotIn("human handoff", approver)

    def test_command_covers_the_full_pipeline(self):
        text = COMMAND.read_text()
        for stage in ("intake", "route", "spec", "build", "gate", "review", "approve"):
            self.assertIn(stage, text, stage)
        self.assertIn("NEEDS-INFO", text)
        self.assertIn("REJECT", text)
        self.assertIn("needs-human", text)
        self.assertIn("WAIT FOR ALL", text)

    def test_agents_never_call_a_forge_cli_directly(self):
        # Deny rules in the frontmatter legitimately name the commands they
        # block; the prompt body is where a direct `gh`/`glab`/`gt` call is a breach.
        pattern = re.compile(r"\b(?:gh|glab|gt)\s")
        for path in list(AGENTS.glob("*.md")) + [COMMAND]:
            text = path.read_text()
            body = text.split("---\n", 2)[2] if text.startswith("---\n") else text
            self.assertIsNone(pattern.search(body), path)

    def test_prompts_only_quote_declared_forge_subcommands(self):
        declared = load_script("forge").SUBCOMMANDS
        calls = re.compile(r"factory/bin/forge ([a-z]+)(?: ([a-z]+))?")
        for path in list(AGENTS.glob("*.md")) + [COMMAND]:
            for group, verb in calls.findall(path.read_text()):
                candidates = {(group,), (group, verb)} if verb else {(group,)}
                self.assertTrue(candidates & declared, f"{path}: forge {group} {verb or ''}".strip())


class ProjectConfigTests(unittest.TestCase):
    def test_opencode_config_is_v2_and_scopes_the_factory(self):
        self.assertTrue(CONFIG.exists())
        config = json.loads(CONFIG.read_text())
        self.assertEqual(config["$schema"], "https://opencode.ai/config.json")
        self.assertEqual(config["worktree"]["directory"], ".worktrees")
        self.assertEqual(config["model"], "anthropic/claude-sonnet-5-5")
        self.assertTrue(any(rule["action"] == "subagent" for rule in config["permissions"]))

    def test_opencode_config_denies_direct_merge_and_base_push(self):
        config = json.loads(CONFIG.read_text())
        rules = {(rule["action"], rule.get("resource")): rule["effect"]
                 for rule in config["permissions"]}
        # The sanctioned merge asks; the raw CLI merge and a push onto the base
        # branch are denied outright, so only the gate-backed path can merge.
        self.assertEqual(rules.get(("shell", "factory/bin/forge mr merge *")), "ask")
        self.assertEqual(rules.get(("shell", "./factory/bin/forge mr merge *")), "ask")
        self.assertEqual(rules.get(("shell", "gh pr merge *")), "deny")
        self.assertEqual(rules.get(("shell", "glab mr merge *")), "deny")
        self.assertEqual(rules.get(("shell", "gt pr merge *")), "deny")
        self.assertEqual(rules.get(("shell", "git push origin HEAD:main")), "deny")

    def test_job_state_machine_has_no_handoff_command(self):
        job = (REPO / "factory" / "bin" / "job").read_text()
        self.assertIn("def cmd_merge(job):", job)
        self.assertIn('forge("mr", "merge", str(job["pr"]), "--sha", head)', job)
        self.assertNotIn("isDraft", job)
        self.assertNotIn("cmd_handoff", job)
        self.assertNotIn("job handoff", job)
        self.assertNotIn("alias for handoff", job)

    def test_no_claude_agent_directory_is_left(self):
        self.assertFalse((REPO / ".claude").exists())
