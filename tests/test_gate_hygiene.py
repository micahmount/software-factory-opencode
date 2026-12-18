"""Regression tests for gate hygiene: interpreter isolation and subprocess timeouts.

The gate must never execute code from the project checkout it judges (a local
`yaml.py` must not shadow PyYAML), and no factory script may invoke a
subprocess without a timeout — a hung `gh`, `glab`, `git` or project suite
must not freeze the factory forever.
"""

import ast
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from support import REPO

# Every factory script that contains Python, including the embedded shells.
PYTHON_SCRIPTS = (
    "factory/bin/forge",
    "factory/bin/gate",
    "factory/bin/job",
    "factory/bin/route",
    "factory/install",
    "factory/labels",
)


def subprocess_calls_without_timeout(source):
    """Return the lines of every subprocess.run/Popen call missing timeout=."""
    tree = ast.parse(source)
    missing = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        is_subprocess = (
            isinstance(func, ast.Attribute)
            and func.attr in ("run", "Popen")
            and isinstance(func.value, ast.Name)
            and func.value.id == "subprocess"
        )
        if not is_subprocess:
            continue
        if not any(kw.arg == "timeout" for kw in node.keywords):
            start = node.lineno
            missing.append(source.splitlines()[start - 1].strip())
    return missing


class InterpreterIsolationTests(unittest.TestCase):
    def test_checks_sh_ignores_a_yaml_module_inside_the_project(self):
        """A project checkout cannot shadow PyYAML or run code in the gate.

        The shadowing module plants a sentinel file on import; the gate must
        pass without ever importing it.
        """
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "yaml.py").write_text(
                "open('SHADOWED', 'w').write('imported by the gate')\n"
                "raise ImportError('shadowed yaml')\n"
            )
            env = {**os.environ, "FACTORY_PROJECT": tmp, "FACTORY_BASE": "no-such-base"}
            res = subprocess.run(
                ["bash", str(REPO / "factory" / "checks.sh")],
                capture_output=True, text=True, timeout=120, env=env,
            )
            self.assertFalse((tmp_path / "SHADOWED").exists(),
                             "the gate imported the project's yaml.py")
            self.assertNotIn("PyYAML is required", res.stdout + res.stderr)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)


class ProjectTestsInGateTests(unittest.TestCase):
    """checks.sh runs the factory's `test_command` against the project."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.factory = root / "factory-home"
        (self.factory / "factory").mkdir(parents=True)
        shutil.copy2(REPO / "factory" / "checks.sh", self.factory / "factory" / "checks.sh")
        self.project = root / "project"
        self.project.mkdir()

    def run_checks(self, test_command=None, project_config=None, extra_env=None):
        config = {} if test_command is None else {"test_command": test_command}
        (self.factory / "factory" / "config.json").write_text(json.dumps(config))
        if project_config is not None:
            (self.project / "factory").mkdir(exist_ok=True)
            (self.project / "factory" / "config.json").write_text(json.dumps(project_config))
        env = {**os.environ, "FACTORY_PROJECT": str(self.project),
               "FACTORY_BASE": "no-such-base", **(extra_env or {})}
        return subprocess.run(
            ["bash", str(self.factory / "factory" / "checks.sh")],
            capture_output=True, text=True, timeout=120, env=env,
        )

    def test_a_broken_python_file_fails_the_gate_when_tests_are_configured(self):
        (self.project / "app.py").write_text("def (\n")
        res = self.run_checks("python3 -m py_compile app.py")
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("FAIL  project tests", res.stdout)
        self.assertIn("SyntaxError", res.stdout)

    def test_passing_tests_pass_the_gate(self):
        res = self.run_checks("true")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("PASS  project tests", res.stdout)

    def test_no_test_command_is_skipped_loudly(self):
        for config in (None, ""):
            res = self.run_checks(config)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("SKIP  project tests", res.stdout)

    def test_tests_run_inside_the_project(self):
        (self.project / "marker.txt").write_text("here")
        res = self.run_checks("test -f marker.txt")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_the_project_cannot_choose_its_own_test_command(self):
        res = self.run_checks("false", project_config={"test_command": "true"})
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)

    def test_forge_credentials_are_not_visible_to_the_tests(self):
        out = self.project / "seen.txt"
        res = self.run_checks(
            'printf "%s|%s|%s" "${GH_TOKEN-}" "${GITLAB_TOKEN-}" "${KEEP_ME-}" > seen.txt',
            extra_env={"GH_TOKEN": "ghp_secret", "GITLAB_TOKEN": "glpat_secret",
                       "KEEP_ME": "visible"},
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(out.read_text(), "||visible")


class SubprocessTimeoutTests(unittest.TestCase):
    def test_every_subprocess_call_in_the_factory_has_a_timeout(self):
        sources = {name: (REPO / name).read_text() for name in PYTHON_SCRIPTS}
        # checks.sh keeps its Python in heredocs; scan those too.
        checks = (REPO / "factory" / "checks.sh").read_text()
        for match in re.finditer(r"<<-?'(\w+)'\n(.*?)\n\1\b", checks, re.S):
            sources[f"factory/checks.sh <{match.group(1)}>"] = match.group(2)
        missing = {name: subprocess_calls_without_timeout(source)
                   for name, source in sources.items()}
        missing = {name: lines for name, lines in missing.items() if lines}
        self.assertEqual(missing, {}, f"subprocess calls without timeout: {missing}")


if __name__ == "__main__":
    unittest.main()