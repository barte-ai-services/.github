"""The Claude Code settings check (barte-ai-services/.github#86, plan #87): the script, the cases and the workflow.

Offline: the cases of claude-settings-cases/ are the settings.json files the script reads.

    python3 -m unittest discover -s .github/scripts -p claude_settings_check_test.py -v
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))

import claude_settings_check  # noqa: E402  (after the path insert)

CASES = HERE / "claude-settings-cases"
SOURCE = REPO / "agents" / "claude-settings.json"
WORKFLOW = REPO / ".github" / "workflows" / "claude-settings-check.yml"

MINIMUM = {
    "ahrena-foundation@ahrena",
    "ahrena-contributing@ahrena",
    "ahrena-engineering-fundamentals@ahrena",
    "ahrena-engineering-development@ahrena",
    "ahrena-engineering-delivery@ahrena",
    "ahrena-engineering-code-review@ahrena",
    "ahrena-engineering-quality@ahrena",
    "ahrena-engineering-security@ahrena",
    "barte-ontology@barte",
}


def run(case: str) -> tuple[int, list[str]]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = claude_settings_check.main(["--settings", str(CASES / case / "settings.json"), "--source", str(SOURCE)])
    return code, [line for line in out.getvalue().splitlines() if line.startswith("::error")]


class SourceTest(unittest.TestCase):
    def test_the_source_has_the_two_marketplaces_and_the_minimum(self) -> None:
        # #86/AC-1
        source = json.loads(SOURCE.read_text(encoding="utf-8"))
        markets = source["extraKnownMarketplaces"]
        self.assertEqual(
            markets["ahrena"]["source"],
            {"source": "github", "repo": "ahrenatechnology/ahrena-framework", "ref": "main"},
        )
        self.assertEqual(
            markets["barte"]["source"],
            {"source": "github", "repo": "barte-ai-services/barte-forge", "ref": "main"},
        )
        self.assertEqual({p for p, on in source["enabledPlugins"].items() if on}, MINIMUM)

    def test_the_source_passes_its_own_check(self) -> None:
        # #86/AC-1
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = claude_settings_check.main(["--settings", str(SOURCE), "--source", str(SOURCE)])
        self.assertEqual(code, 0, out.getvalue())


class CheckTest(unittest.TestCase):
    def test_complete_with_extra_plugins_and_keys_passes(self) -> None:
        # #86/AC-2
        code, errors = run("complete-with-extras")
        self.assertEqual((code, errors), (0, []))

    def test_missing_file_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("missing-file")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("does not exist", errors[0])

    def test_invalid_json_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("invalid-json")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("not valid JSON", errors[0])

    def test_no_ahrena_marketplace_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("no-ahrena")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("marketplace `ahrena` is missing", errors[0])

    def test_no_barte_marketplace_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("no-barte")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("marketplace `barte` is missing", errors[0])

    def test_wrong_repository_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("wrong-repo")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("repo", errors[0])
        self.assertIn("barte-ai-services/barte-forge", errors[0])

    def test_wrong_ref_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("wrong-ref")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("ref", errors[0])

    def test_missing_minimum_plugin_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("plugin-missing")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("ahrena-engineering-quality@ahrena", errors[0])
        self.assertIn("missing", errors[0])

    def test_disabled_minimum_plugin_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("plugin-off")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("ahrena-engineering-security@ahrena", errors[0])
        self.assertIn("disabled", errors[0])

    def test_non_boolean_plugin_value_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("plugin-invalid-value")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("ahrena-engineering-quality@ahrena", errors[0])

    def test_every_case_folder_is_exercised(self) -> None:
        # #86/AC-2
        names = {path.name for path in CASES.iterdir() if path.is_dir()}
        self.assertEqual(
            names,
            {"complete-with-extras", "missing-file", "invalid-json", "no-ahrena", "no-barte",
             "wrong-repo", "wrong-ref", "plugin-missing", "plugin-off", "plugin-invalid-value"},
        )


class WorkflowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def test_it_is_reusable_with_a_settings_input_and_read_only(self) -> None:
        # #86/AC-3
        self.assertIn("workflow_call:", self.text)
        self.assertIn("default: .claude/settings.json", self.text)
        self.assertIn("claude-settings:", self.text)
        self.assertIn("name: claude-settings", self.text)
        self.assertIn("contents: read", self.text)
        self.assertNotIn("write", self.text.replace("write-all", "").split("permissions:", 1)[1].split("jobs:", 1)[0])

    def test_it_runs_this_repositorys_script_and_source_from_main(self) -> None:
        # #86/AC-3
        self.assertIn("repository: barte-ai-services/.github", self.text)
        self.assertIn("claude_settings_check.py", self.text)
        self.assertIn("agents/claude-settings.json", self.text)
        self.assertIn("default: main", self.text)

    def test_actions_are_pinned_by_sha(self) -> None:
        # #86/AC-3
        for line in self.text.splitlines():
            if line.lstrip().startswith("#"):
                continue
            match = re.search(r"uses:\s*(\S+)", line)
            if match and not match.group(1).startswith("./"):
                self.assertRegex(match.group(1), r"@[0-9a-f]{40}$", line)

    def test_scripts_test_runs_this_module(self) -> None:
        # #86/AC-3
        text = (REPO / ".github" / "workflows" / "scripts-test.yml").read_text(encoding="utf-8")
        self.assertIn("claude_settings_check_test.py", text)
        self.assertIn('".github/workflows/claude-settings-check.yml"', text)
        self.assertIn('"docs/claude-settings.md"', text)


class RepositoryTest(unittest.TestCase):
    def test_this_repository_carries_the_pattern_and_calls_the_check(self) -> None:
        # #86/AC-4
        code = claude_settings_check.main(["--settings", str(REPO / ".claude" / "settings.json"), "--source", str(SOURCE)])
        self.assertEqual(code, 0)
        ci = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("claude-settings:", ci)
        self.assertIn("claude-settings-check.yml", ci)

    def test_the_doc_exists(self) -> None:
        # #86/AC-1
        doc = (REPO / "docs" / "claude-settings.md").read_text(encoding="utf-8")
        self.assertIn("agents/claude-settings.json", doc)


if __name__ == "__main__":
    unittest.main()
