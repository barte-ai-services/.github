"""The Claude Code and Codex install check (barte-ai-services/.github#86, plan #87): the script, the cases and the workflow.

A case of claude-settings-cases/ is a repository root: .claude/settings.json, .codex/config.toml, CLAUDE.md, AGENTS.md.
The script cases are offline. The directive cases run the real installer of ahrena-framework, whose path is in
AHRENA_INSTALLER (the scripts-test job fetches it at the pinned commit of the `ahrena` marketplace); without it they
skip locally and fail under CI.

The `ahrena` catalog and the installer are pinned to one commit of ahrenatechnology/ahrena-framework
(barte-ai-services/.github#117, plan #118): the source of the minimum set declares it, the two workflows fetch the
installer at it, and a test keeps the three in step. The plugin code is not pinned: the catalog's entries are
`git-subdir` with `ref: main`. `barte` stays on main.

    python3 -m unittest discover -s .github/scripts -p claude_settings_check_test.py -v
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))

import claude_settings_check  # noqa: E402  (after the path insert)

CASES = HERE / "claude-settings-cases"
SOURCE = REPO / "agents" / "claude-settings.json"
CODEX_SOURCE = REPO / "agents" / "codex-config.toml"
WORKFLOW = REPO / ".github" / "workflows" / "claude-settings-check.yml"
SCRIPTS_TEST = REPO / ".github" / "workflows" / "scripts-test.yml"
DOC = REPO / "docs" / "claude-settings.md"
SHA = re.compile(r"[0-9a-f]{40}")
# #118: the installer checkout is `repository: ahrenatechnology/ahrena-framework`, its `ref:`, and the comment naming the version.
INSTALLER_REF = re.compile(r"repository: ahrenatechnology/ahrena-framework\n\s+ref: (\S+)(?: +# (.+))?")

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


INSTALLER = os.environ.get("AHRENA_INSTALLER")


def call(*args: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = claude_settings_check.main(list(args))
    return code, out.getvalue()


def pin() -> str:
    """The commit the source declares for the `ahrena` marketplace in agents/claude-settings.json."""
    source = json.loads(SOURCE.read_text(encoding="utf-8"))
    return str(source["extraKnownMarketplaces"]["ahrena"]["source"]["ref"])


def run(case: str) -> tuple[int, list[str]]:
    code, text = call("--root", str(CASES / case), "--source-dir", str(REPO / "agents"))
    return code, [line for line in text.splitlines() if line.startswith("::error")]


def installer(*args: str) -> tuple[int, str]:
    """The real installer of ahrena-framework, isolated from the user's own settings."""
    if not INSTALLER:
        if os.environ.get("CI"):
            raise AssertionError("AHRENA_INSTALLER is not set: the job must fetch ahrena-framework at the pinned commit")
        raise unittest.SkipTest("AHRENA_INSTALLER is not set")
    with tempfile.TemporaryDirectory() as home:
        env = {**os.environ, "CLAUDE_CONFIG_DIR": home, "HOME": home}
        done = subprocess.run([sys.executable, "-I", INSTALLER, *args], capture_output=True, text=True, env=env, check=False)
    return done.returncode, done.stdout + done.stderr


class SourceTest(unittest.TestCase):
    def test_the_source_has_the_two_marketplaces_and_the_minimum(self) -> None:
        # #86/AC-1
        source = json.loads(SOURCE.read_text(encoding="utf-8"))
        markets = source["extraKnownMarketplaces"]
        self.assertEqual(
            markets["ahrena"]["source"],
            {"source": "github", "repo": "ahrenatechnology/ahrena-framework", "ref": pin()},
        )
        self.assertEqual(
            markets["barte"]["source"],
            {"source": "github", "repo": "barte-ai-services/barte-forge", "ref": "main"},
        )
        self.assertEqual({p for p, on in source["enabledPlugins"].items() if on}, MINIMUM)

    def test_the_codex_source_has_the_same_marketplaces_and_minimum(self) -> None:
        # #86/AC-1
        codex = tomllib.loads(CODEX_SOURCE.read_text(encoding="utf-8"))
        self.assertEqual(
            codex["marketplaces"]["ahrena"],
            {"source_type": "git", "source": "https://github.com/ahrenatechnology/ahrena-framework.git", "ref": pin()},
        )
        self.assertEqual(
            codex["marketplaces"]["barte"],
            {"source_type": "git", "source": "https://github.com/barte-ai-services/barte-forge.git", "ref": "main"},
        )
        self.assertEqual({p for p, table in codex["plugins"].items() if table["enabled"] is True}, MINIMUM)

    def test_the_sources_are_a_repository_that_passes_the_check(self) -> None:
        # #86/AC-1
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude").mkdir()
            (root / ".codex").mkdir()
            shutil.copy(SOURCE, root / ".claude" / "settings.json")
            shutil.copy(CODEX_SOURCE, root / ".codex" / "config.toml")
            (root / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
            (root / "AGENTS.md").write_text("# AGENTS.md\n", encoding="utf-8")
            code, text = call("--root", str(root), "--source-dir", str(REPO / "agents"))
        self.assertEqual(code, 0, text)


class PinTest(unittest.TestCase):
    """The `ahrena` marketplace is pinned to a commit in both sources (barte-ai-services/.github#117, plan #118)."""

    def setUp(self) -> None:
        self.claude_text = SOURCE.read_text(encoding="utf-8")
        self.codex_text = CODEX_SOURCE.read_text(encoding="utf-8")

    def test_the_claude_source_pins_ahrena_to_a_full_commit_and_keeps_barte_on_main(self) -> None:
        # #118/AC-1, #117/AC-1: a full lowercase SHA (what Claude Code accepts as a marketplace `ref` from v2.1.324).
        self.assertRegex(pin(), SHA.pattern)
        self.assertEqual(len(pin()), 40)
        self.assertEqual(pin(), "b68b90f292a491f504ab79354c8d2924ff753ad4")
        source = json.loads(self.claude_text)
        self.assertEqual(source["extraKnownMarketplaces"]["barte"]["source"]["ref"], "main")

    def test_the_claude_source_stays_strict_json_without_a_comment(self) -> None:
        # #118/AC-1: Claude Code reads strict JSON; the version of the pin lives in docs/claude-settings.md.
        text = self.claude_text
        self.assertNotIn("//", text.replace("https://", ""))
        self.assertNotIn("/*", text)
        json.loads(text)

    def test_the_codex_source_names_the_pinned_commit_and_its_date_in_a_comment(self) -> None:
        # #118/AC-1, #117/AC-1
        lines = self.codex_text.splitlines()
        comments = [line for line in lines if line.lstrip().startswith("#")]
        self.assertTrue(any(pin() in line and "2026-12-08" in line for line in comments), comments)

    def test_the_two_sources_pin_the_same_commit(self) -> None:
        # #118/AC-1, #117/AC-1
        codex = tomllib.loads(self.codex_text)
        self.assertEqual(codex["marketplaces"]["ahrena"]["ref"], pin())
        self.assertEqual(codex["marketplaces"]["barte"]["ref"], "main")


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
        # #86/AC-2, #118/AC-2, #117/AC-2
        code, errors = run("wrong-ref")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("ref", errors[0])
        self.assertIn("'v1'", errors[0])
        self.assertIn(repr(pin()), errors[0])

    def test_the_pinned_ref_is_accepted_in_both_files(self) -> None:
        # #118/AC-2, #117/AC-2: a repository that declares `ahrena` at the SHA of the source passes.
        code, errors = run("complete-with-extras")
        self.assertEqual((code, errors), (0, []))
        settings = json.loads((CASES / "complete-with-extras" / ".claude" / "settings.json").read_text(encoding="utf-8"))
        config = tomllib.loads((CASES / "complete-with-extras" / ".codex" / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(settings["extraKnownMarketplaces"]["ahrena"]["source"]["ref"], pin())
        self.assertEqual(config["marketplaces"]["ahrena"]["ref"], pin())

    def test_main_and_a_tag_are_refused_for_ahrena_and_name_the_ref(self) -> None:
        # #118/AC-2, #117/AC-2: the floating refs the pin replaces fail, in each file, naming the ref found.
        for floating in ("main", "v1"):
            with self.subTest(ref=floating), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "repo"
                shutil.copytree(CASES / "complete-with-extras", root)
                settings = root / ".claude" / "settings.json"
                config = root / ".codex" / "config.toml"
                settings.write_text(settings.read_text(encoding="utf-8").replace(pin(), floating), encoding="utf-8")
                config.write_text(config.read_text(encoding="utf-8").replace(pin(), floating), encoding="utf-8")
                code, text = call("--root", str(root), "--source-dir", str(REPO / "agents"))
                errors = [line for line in text.splitlines() if line.startswith("::error")]
                self.assertEqual(code, 1, text)
                self.assertEqual(len(errors), 2, text)
                for line in errors:
                    self.assertIn("marketplace `ahrena`", line)
                    self.assertIn(repr(floating), line)
                    self.assertIn(repr(pin()), line)

    def test_the_check_accepts_whatever_ref_the_source_declares(self) -> None:
        # #118/AC-2, #117/AC-2: nothing in the script knows a ref; the source decides, so a bump is a change to the source.
        other = "0123456789abcdef0123456789abcdef01234567"
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source_dir = base / "agents"
            source_dir.mkdir()
            (source_dir / "claude-settings.json").write_text(SOURCE.read_text(encoding="utf-8").replace(pin(), other), encoding="utf-8")
            (source_dir / "codex-config.toml").write_text(CODEX_SOURCE.read_text(encoding="utf-8").replace(pin(), other), encoding="utf-8")
            root = base / "repo"
            shutil.copytree(CASES / "complete-with-extras", root)
            code, text = call("--root", str(root), "--source-dir", str(source_dir))
            errors = [line for line in text.splitlines() if line.startswith("::error")]
            self.assertEqual(code, 1, text)
            self.assertEqual(len(errors), 2, text)
            for path in (root / ".claude" / "settings.json", root / ".codex" / "config.toml"):
                path.write_text(path.read_text(encoding="utf-8").replace(pin(), other), encoding="utf-8")
            code, text = call("--root", str(root), "--source-dir", str(source_dir))
            self.assertEqual(code, 0, text)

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

    def test_no_codex_config_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("codex-missing")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn(".codex/config.toml", errors[0])
        self.assertIn("does not exist", errors[0])

    def test_invalid_toml_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("codex-invalid-toml")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("not valid TOML", errors[0])

    def test_codex_without_the_ahrena_marketplace_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("codex-no-ahrena")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("marketplace `ahrena` is missing", errors[0])

    def test_codex_without_the_barte_marketplace_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("codex-no-barte")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("marketplace `barte` is missing", errors[0])

    def test_codex_wrong_source_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("codex-wrong-source")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("source", errors[0])
        self.assertIn("https://github.com/barte-ai-services/barte-forge.git", errors[0])

    def test_codex_wrong_ref_is_refused(self) -> None:
        # #86/AC-2, #118/AC-2, #117/AC-2
        code, errors = run("codex-wrong-ref")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("ref", errors[0])
        self.assertIn("'v1'", errors[0])
        self.assertIn(repr(pin()), errors[0])

    def test_codex_missing_minimum_plugin_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("codex-plugin-missing")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("ahrena-engineering-quality@ahrena", errors[0])
        self.assertIn("missing", errors[0])

    def test_codex_disabled_minimum_plugin_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("codex-plugin-off")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("ahrena-engineering-security@ahrena", errors[0])
        self.assertIn("disabled", errors[0])

    def test_codex_non_boolean_plugin_value_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("codex-plugin-invalid-value")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("ahrena-engineering-quality@ahrena", errors[0])

    def test_no_claude_md_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("no-claude-md")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("CLAUDE.md does not exist", errors[0])

    def test_no_agents_md_is_refused(self) -> None:
        # #86/AC-2
        code, errors = run("no-agents-md")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("AGENTS.md does not exist", errors[0])

    def test_every_problem_is_one_error_line(self) -> None:
        # #86/AC-2: a repository with nothing reports each of the four things.
        with tempfile.TemporaryDirectory() as tmp:
            code, text = call("--root", tmp, "--source-dir", str(REPO / "agents"))
        self.assertNotEqual(code, 0)
        errors = [line for line in text.splitlines() if line.startswith("::error")]
        self.assertEqual(len(errors), 4, text)

    def test_every_case_folder_is_exercised(self) -> None:
        # #86/AC-2
        names = {path.name for path in CASES.iterdir() if path.is_dir()}
        self.assertEqual(
            names,
            {"complete-with-extras", "missing-file", "invalid-json", "no-ahrena", "no-barte",
             "wrong-repo", "wrong-ref", "plugin-missing", "plugin-off", "plugin-invalid-value",
             "codex-missing", "codex-invalid-toml", "codex-no-ahrena", "codex-no-barte", "codex-wrong-source",
             "codex-wrong-ref", "codex-plugin-missing", "codex-plugin-off", "codex-plugin-invalid-value",
             "no-claude-md", "no-agents-md", "directive-absent", "directive-stale", "stale-ref"},
        )


class DirectiveTest(unittest.TestCase):
    """The directive is the installer's to judge: `install.py --check` of ahrena-framework at the pinned commit."""

    def test_the_script_leaves_the_directive_to_the_installer(self) -> None:
        # #86/AC-2
        for case in ("directive-absent", "directive-stale"):
            self.assertEqual(run(case), (0, []), case)

    def test_absent_directive_is_refused_by_the_installer(self) -> None:
        # #86/AC-2
        code, text = installer("--check", str(CASES / "directive-absent"))
        self.assertEqual(code, 1, text)
        self.assertIn("directive ABSENT from CLAUDE.md", text)
        self.assertIn("directive ABSENT from AGENTS.md", text)

    def test_stale_directive_is_refused_by_the_installer(self) -> None:
        # #86/AC-2
        code, text = installer("--check", str(CASES / "directive-stale"))
        self.assertEqual(code, 1, text)
        self.assertIn("directive STALE in CLAUDE.md", text)
        self.assertIn("directive STALE in AGENTS.md", text)

    def test_the_complete_repository_passes_after_the_installer_writes(self) -> None:
        # #86/AC-2: apply, then the installer, then the check: the order each repository runs.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            shutil.copytree(CASES / "directive-absent", root)
            code, text = installer(str(root))
            self.assertEqual(code, 0, text)
            code, text = installer("--check", str(root))
            self.assertEqual(code, 0, text)
            self.assertEqual(call("--root", str(root), "--source-dir", str(REPO / "agents"))[0], 0)


class ApplyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
        (self.root / "AGENTS.md").write_text("# AGENTS.md\n", encoding="utf-8")
        self.settings = self.root / ".claude" / "settings.json"
        self.config = self.root / ".codex" / "config.toml"

    def apply(self) -> tuple[int, str]:
        return call("--apply", "--root", str(self.root), "--source-dir", str(REPO / "agents"))

    def check(self) -> int:
        return call("--root", str(self.root), "--source-dir", str(REPO / "agents"))[0]

    def test_apply_writes_both_files_in_an_empty_repository_and_the_check_passes(self) -> None:
        # #86/AC-1
        code, text = self.apply()
        self.assertEqual(code, 0, text)
        self.assertTrue(self.settings.is_file())
        self.assertTrue(self.config.is_file())
        self.assertEqual(self.check(), 0)

    def test_a_second_apply_changes_nothing(self) -> None:
        # #86/AC-1
        self.apply()
        before = (self.settings.read_bytes(), self.config.read_bytes())
        code, text = self.apply()
        self.assertEqual(code, 0, text)
        self.assertEqual((self.settings.read_bytes(), self.config.read_bytes()), before)
        self.assertIn("nothing to change", text)

    def test_apply_keeps_the_other_keys_and_their_order(self) -> None:
        # #86/AC-1
        self.settings.parent.mkdir()
        original = {
            "$schema": "https://json.schemastore.org/claude-code-settings.json",
            "permissions": {"allow": ["Bash(make check)"]},
            "extraKnownMarketplaces": {"mine": {"source": {"source": "github", "repo": "me/plugins"}}},
            "enabledPlugins": {"mine-tools@mine": True, "ahrena-engineering-python@ahrena": True},
        }
        self.settings.write_text(json.dumps(original, indent=2) + "\n", encoding="utf-8")
        self.config.parent.mkdir()
        toml = '# mine\nmodel = "gpt-5"\n\n[mcp_servers.docs]\ncommand = "docs"\n'
        self.config.write_text(toml, encoding="utf-8")
        code, text = self.apply()
        self.assertEqual(code, 0, text)
        merged = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(list(merged), list(original))
        self.assertEqual(merged["permissions"], original["permissions"])
        self.assertEqual(list(merged["extraKnownMarketplaces"])[:1], ["mine"])
        self.assertEqual(list(merged["enabledPlugins"])[:2], ["mine-tools@mine", "ahrena-engineering-python@ahrena"])
        self.assertTrue(self.config.read_text(encoding="utf-8").startswith(toml))
        self.assertEqual(tomllib.loads(self.config.read_text(encoding="utf-8"))["mcp_servers"]["docs"]["command"], "docs")
        self.assertEqual(self.check(), 0)

    def test_apply_never_turns_a_disabled_plugin_on(self) -> None:
        # #86/AC-1
        self.settings.parent.mkdir()
        self.settings.write_text(json.dumps({"enabledPlugins": {"ahrena-engineering-security@ahrena": False}}), encoding="utf-8")
        self.config.parent.mkdir()
        self.config.write_text('[plugins."ahrena-engineering-quality@ahrena"]\nenabled = false\n', encoding="utf-8")
        code, text = self.apply()
        self.assertEqual(code, 0, text)
        self.assertIs(json.loads(self.settings.read_text(encoding="utf-8"))["enabledPlugins"]["ahrena-engineering-security@ahrena"], False)
        self.assertIs(tomllib.loads(self.config.read_text(encoding="utf-8"))["plugins"]["ahrena-engineering-quality@ahrena"]["enabled"], False)
        self.assertEqual(self.check(), 1)

    def test_apply_writes_the_pin_to_both_files_in_an_empty_repository(self) -> None:
        # #118/AC-2, #117/AC-2
        self.apply()
        settings = json.loads(self.settings.read_text(encoding="utf-8"))
        config = tomllib.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(settings["extraKnownMarketplaces"]["ahrena"]["source"]["ref"], pin())
        self.assertEqual(config["marketplaces"]["ahrena"]["ref"], pin())

    def test_apply_moves_an_ahrena_ref_that_is_not_the_pin(self) -> None:
        # #118: a floating ref on the same repository is brought to the source's, in both files, and the check then passes.
        floating = {"extraKnownMarketplaces": {"ahrena": {"source": {"source": "github", "repo": "ahrenatechnology/ahrena-framework", "ref": "main"}}}}
        self.settings.parent.mkdir()
        self.settings.write_text(json.dumps(floating), encoding="utf-8")
        self.config.parent.mkdir()
        self.config.write_text('[marketplaces.ahrena]\nsource_type = "git"\nsource = "https://github.com/ahrenatechnology/ahrena-framework.git"\nref = "main"\n', encoding="utf-8")
        code, text = self.apply()
        self.assertEqual(code, 0, text)
        self.assertEqual(json.loads(self.settings.read_text(encoding="utf-8"))["extraKnownMarketplaces"]["ahrena"]["source"]["ref"], pin())
        self.assertEqual(tomllib.loads(self.config.read_text(encoding="utf-8"))["marketplaces"]["ahrena"]["ref"], pin())
        self.assertEqual(self.check(), 0)

    def test_apply_adds_the_missing_ref_to_the_ahrena_marketplace_the_installer_wrote(self) -> None:
        # #86/AC-1, #118/AC-2: the installer declares `ahrena` without a ref; the check wants the pin.
        self.settings.parent.mkdir()
        self.settings.write_text(json.dumps({"extraKnownMarketplaces": {"ahrena": {"source": {"source": "github", "repo": "ahrenatechnology/ahrena-framework"}}}}), encoding="utf-8")
        self.apply()
        market = json.loads(self.settings.read_text(encoding="utf-8"))["extraKnownMarketplaces"]["ahrena"]
        self.assertEqual(market["source"]["ref"], pin())

    def test_apply_leaves_a_marketplace_that_points_elsewhere(self) -> None:
        # #86/AC-1
        self.settings.parent.mkdir()
        elsewhere = {"extraKnownMarketplaces": {"barte": {"source": {"source": "github", "repo": "someone/else", "ref": "v1"}}}}
        self.settings.write_text(json.dumps(elsewhere), encoding="utf-8")
        self.apply()
        market = json.loads(self.settings.read_text(encoding="utf-8"))["extraKnownMarketplaces"]["barte"]
        self.assertEqual(market["source"], elsewhere["extraKnownMarketplaces"]["barte"]["source"])
        self.assertEqual(self.check(), 1)

    def test_apply_does_not_touch_an_invalid_file(self) -> None:
        # #86/AC-1
        self.settings.parent.mkdir()
        self.settings.write_text("{not json", encoding="utf-8")
        self.config.parent.mkdir()
        self.config.write_text("[broken", encoding="utf-8")
        code, text = self.apply()
        self.assertEqual(code, 1, text)
        self.assertEqual(self.settings.read_text(encoding="utf-8"), "{not json")
        self.assertEqual(self.config.read_text(encoding="utf-8"), "[broken")

    def test_apply_does_not_write_the_instruction_files(self) -> None:
        # #86/AC-1: CLAUDE.md and AGENTS.md are the installer's.
        (self.root / "CLAUDE.md").unlink()
        self.apply()
        self.assertFalse((self.root / "CLAUDE.md").exists())


class RefRewriteTest(unittest.TestCase):
    """`--apply` brings a declared ref forward to the source's (barte-ai-services/.github#118): a rollout is one `--apply` per repository."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "repo"
        shutil.copytree(CASES / "stale-ref", self.root)
        self.settings = self.root / ".claude" / "settings.json"
        self.config = self.root / ".codex" / "config.toml"
        self.before = (self.settings.read_text(encoding="utf-8"), self.config.read_text(encoding="utf-8"))

    def apply(self, root: Path | None = None) -> tuple[int, str]:
        return call("--apply", "--root", str(root or self.root), "--source-dir", str(REPO / "agents"))

    def check(self, root: Path | None = None) -> tuple[int, list[str]]:
        code, text = call("--root", str(root or self.root), "--source-dir", str(REPO / "agents"))
        return code, [line for line in text.splitlines() if line.startswith("::error")]

    def test_the_check_refuses_each_stale_ref_and_writes_nothing(self) -> None:
        # #118: without --apply a differing ref is a failure, one line per marketplace and file.
        code, errors = self.check()
        self.assertEqual(code, 1, errors)
        self.assertEqual(len(errors), 4, errors)
        self.assertEqual((self.settings.read_text(encoding="utf-8"), self.config.read_text(encoding="utf-8")), self.before)

    def test_apply_moves_each_stale_ref_to_the_source_and_the_check_passes(self) -> None:
        # #118: both marketplaces of the source, in the Claude JSON and in the Codex TOML.
        code, text = self.apply()
        self.assertEqual(code, 0, text)
        settings = json.loads(self.settings.read_text(encoding="utf-8"))["extraKnownMarketplaces"]
        config = tomllib.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual((settings["ahrena"]["source"]["ref"], settings["barte"]["source"]["ref"]), (pin(), "main"))
        self.assertEqual((config["marketplaces"]["ahrena"]["ref"], config["marketplaces"]["barte"]["ref"]), (pin(), "main"))
        self.assertIn("moved marketplace ahrena ref '0123456789abcdef0123456789abcdef01234567' to " + repr(pin()), text)
        self.assertEqual(self.check(), (0, []))

    def test_apply_changes_only_the_ref_values_and_keeps_every_other_key_and_line(self) -> None:
        # #118: JSON key order and the other entries stay; the TOML is edited as text, so comments and the neighbours stay.
        self.apply()
        expected = json.loads(self.before[0])
        expected["extraKnownMarketplaces"]["ahrena"]["source"]["ref"] = pin()
        expected["extraKnownMarketplaces"]["barte"]["source"]["ref"] = "main"
        self.assertEqual(self.settings.read_text(encoding="utf-8"), json.dumps(expected, indent=2) + "\n")
        self.assertEqual(list(json.loads(self.settings.read_text(encoding="utf-8"))["extraKnownMarketplaces"]["ahrena"]["source"]), ["source", "ref", "repo"])
        moved = self.before[1].replace('ref = "main"   # follows the branch', f'ref = "{pin()}"   # follows the branch').replace("ref = 'v0'", "ref = 'main'")
        self.assertNotEqual(moved, self.before[1])
        self.assertEqual(self.config.read_text(encoding="utf-8"), moved)

    def test_a_second_apply_after_the_rewrite_changes_nothing(self) -> None:
        # #118: idempotent.
        self.apply()
        after = (self.settings.read_bytes(), self.config.read_bytes())
        code, text = self.apply()
        self.assertEqual(code, 0, text)
        self.assertEqual((self.settings.read_bytes(), self.config.read_bytes()), after)
        self.assertIn("nothing to change", text)

    def test_the_wrong_ref_cases_pass_once_applied(self) -> None:
        # #118: the cases the check refuses (#118/AC-2) are the ones a single --apply repairs.
        for case in ("wrong-ref", "codex-wrong-ref"):
            with self.subTest(case=case):
                root = Path(self.tmp.name) / case
                shutil.copytree(CASES / case, root)
                self.assertEqual(self.check(root)[0], 1)
                code, text = self.apply(root)
                self.assertEqual(code, 0, text)
                self.assertEqual(self.check(root), (0, []))

    def test_apply_moves_no_ref_when_the_repository_or_the_source_differs(self) -> None:
        # #118: conservative; another repository, another source or another source type is the repository's own and stays a failure.
        claude = {"source": "github", "repo": "barte-ai-services/barte-forge", "ref": "v1"}
        codex = {"source_type": "git", "source": "https://github.com/barte-ai-services/barte-forge.git", "ref": "v1"}
        for field, value in (("repo", "someone/else"), ("source", "git")):
            with self.subTest(file="claude", field=field):
                self.settings.write_text(json.dumps({"extraKnownMarketplaces": {"barte": {"source": {**claude, field: value}}}}), encoding="utf-8")
                self.apply()
                kept = json.loads(self.settings.read_text(encoding="utf-8"))["extraKnownMarketplaces"]["barte"]["source"]
                self.assertEqual(kept, {**claude, field: value})
                self.assertEqual(self.check()[0], 1)
        for field, value in (("source", "https://github.com/someone/else.git"), ("source_type", "https")):
            with self.subTest(file="codex", field=field):
                table = "[marketplaces.barte]\n" + "".join(f'{key} = "{val}"\n' for key, val in {**codex, field: value}.items())
                self.config.write_text(table, encoding="utf-8")
                self.apply()
                self.assertTrue(self.config.read_text(encoding="utf-8").startswith(table))
                self.assertEqual(tomllib.loads(self.config.read_text(encoding="utf-8"))["marketplaces"]["barte"], {**codex, field: value})
                self.assertEqual(self.check()[0], 1)

    def test_apply_leaves_a_codex_ref_it_cannot_find_as_a_line_of_its_table(self) -> None:
        # #118: an inline table has no `ref` line to edit; the text is not guessed at, the note says so and the check still fails.
        inline = '[marketplaces]\nahrena = { source_type = "git", source = "https://github.com/ahrenatechnology/ahrena-framework.git", ref = "main" }\n'
        self.config.write_text(inline, encoding="utf-8")
        code, text = self.apply()
        self.assertEqual(code, 0, text)
        self.assertTrue(self.config.read_text(encoding="utf-8").startswith(inline))
        self.assertEqual(tomllib.loads(self.config.read_text(encoding="utf-8"))["marketplaces"]["ahrena"]["ref"], "main")
        self.assertIn("marketplace ahrena is declared differently; left as is", text)
        self.assertEqual(self.check()[0], 1)

    def test_apply_moves_a_ref_under_a_quoted_header_and_still_appends_what_is_missing(self) -> None:
        # #118: the header and its comment stay, the ref moves, and the tables the file lacks are appended after.
        head = '[marketplaces."ahrena"]  # the catalog\nsource_type = "git"\nsource = "https://github.com/ahrenatechnology/ahrena-framework.git"\n'
        self.config.write_text(head + 'ref = "main"\n', encoding="utf-8")
        code, text = self.apply()
        self.assertEqual(code, 0, text)
        self.assertTrue(self.config.read_text(encoding="utf-8").startswith(head + f'ref = "{pin()}"\n'))
        self.assertEqual(self.check(), (0, []))

    def test_the_module_docstring_no_longer_says_an_existing_entry_is_never_rewritten(self) -> None:
        # #118: the header describes what --apply does with a ref.
        doc = claude_settings_check.__doc__ or ""
        self.assertNotIn("never rewrites an entry that exists", doc)
        self.assertNotIn("add-only", doc)
        self.assertIn("moved to the source's", doc)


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

    def test_it_checks_the_directive_with_the_installer_of_ahrena_framework_at_the_pin(self) -> None:
        # #86/AC-3, #118/AC-3, #117/AC-3
        self.assertIn("repository: ahrenatechnology/ahrena-framework", self.text)
        self.assertNotIn("ref: main", self.text)
        self.assertIn("engineering/development/skills/installing-the-agency", self.text)
        self.assertRegex(self.text, r"python3 -I \S*install\.py --check")
        self.assertIn("name: claude-settings", self.text)

    def test_actions_are_pinned_by_sha(self) -> None:
        # #86/AC-3
        for line in self.text.splitlines():
            if line.lstrip().startswith("#"):
                continue
            match = re.search(r"uses:\s*(\S+)", line)
            if match and not match.group(1).startswith("./"):
                self.assertRegex(match.group(1), r"@[0-9a-f]{40}$", line)

    def test_the_installer_is_fetched_at_the_commit_of_the_source_with_its_version_in_a_comment(self) -> None:
        # #118/AC-3, #117/AC-3: one pin, kept in sync: the sources, the check workflow and the scripts-test job.
        codex_pin = tomllib.loads(CODEX_SOURCE.read_text(encoding="utf-8"))["marketplaces"]["ahrena"]["ref"]
        for name, text in (("claude-settings-check.yml", self.text), ("scripts-test.yml", SCRIPTS_TEST.read_text(encoding="utf-8"))):
            found = INSTALLER_REF.findall(text)
            self.assertEqual(len(found), 1, name)
            ref, comment = found[0]
            self.assertRegex(ref, SHA.pattern, name)
            self.assertEqual(ref, pin(), name)
            self.assertEqual(ref, codex_pin, name)
            self.assertTrue(comment, f"{name}: the pin carries its version in a comment")
            self.assertIn("2026-12-08", comment, name)

    def test_the_header_no_longer_says_the_installer_is_main(self) -> None:
        # #118/AC-3
        self.assertNotIn("installer of ahrena-framework main", self.text)
        self.assertNotIn("da `main` do ahrena-framework", DOC.read_text(encoding="utf-8"))

    def test_scripts_test_runs_this_module(self) -> None:
        # #86/AC-3
        text = SCRIPTS_TEST.read_text(encoding="utf-8")
        self.assertIn("claude_settings_check_test.py", text)
        self.assertIn('".github/workflows/claude-settings-check.yml"', text)
        self.assertIn('"docs/claude-settings.md"', text)
        self.assertIn("AHRENA_INSTALLER", text)
        self.assertIn("repository: ahrenatechnology/ahrena-framework", text)


class RepositoryTest(unittest.TestCase):
    def test_this_repository_has_the_four_things_and_calls_the_check(self) -> None:
        # #86/AC-4
        code, text = call("--root", str(REPO), "--source-dir", str(REPO / "agents"))
        self.assertEqual(code, 0, text)
        ci = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("claude-settings:", ci)
        self.assertIn("claude-settings-check.yml", ci)

    def test_this_repository_has_the_current_directive(self) -> None:
        # #86/AC-4
        code, text = installer("--check", str(REPO))
        self.assertEqual(code, 0, text)

    def test_this_repository_declares_ahrena_at_the_pin_in_both_files(self) -> None:
        # #118/AC-1, #117/AC-1: its own `ci` passes the check against the source.
        settings = json.loads((REPO / ".claude" / "settings.json").read_text(encoding="utf-8"))
        config = tomllib.loads((REPO / ".codex" / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(settings["extraKnownMarketplaces"]["ahrena"]["source"]["ref"], pin())
        self.assertEqual(config["marketplaces"]["ahrena"]["ref"], pin())

    def test_the_doc_exists(self) -> None:
        # #86/AC-1
        doc = DOC.read_text(encoding="utf-8")
        self.assertIn("agents/claude-settings.json", doc)
        self.assertIn("agents/codex-config.toml", doc)
        self.assertIn("install.py", doc)

    def test_the_doc_explains_the_pin_the_current_ref_and_how_to_bump_it(self) -> None:
        # #118/AC-4, #117/AC-4
        doc = DOC.read_text(encoding="utf-8")
        self.assertIn(pin(), doc)
        self.assertIn("2.1.324", doc)
        self.assertIn("claude_settings_check_test.py", doc)
        self.assertIn("scripts-test.yml", doc)
        self.assertIn("claude-settings-check.yml", doc)
        self.assertIn("barte-ai-services/barte-forge", doc)
        self.assertNotIn("`main` é obrigatória", doc)
        self.assertNotRegex(doc, r"outra ref\b")

    def test_the_doc_says_the_pin_fixes_the_catalog_and_not_the_plugin_code(self) -> None:
        # #118/AC-4, #117/AC-4: the catalog at the pin is `git-subdir` with `ref: main` and no `sha`; the pin holds the catalog and the installer, not the plugin code.
        doc = DOC.read_text(encoding="utf-8")
        self.assertIn("marketplace.json", doc)
        self.assertIn("git-subdir", doc)
        self.assertRegex(doc, r"(?s)código dos plugins.{0,200}segue a `main` do `ahrena-framework`")
        self.assertRegex(doc, r"(?s)Codex.{0,300}não foi verificado")
        self.assertIn("até o catálogo fixar as próprias entradas", doc)
        for overclaim in (
            "a org inteira roda o mesmo código de terceiros",
            "qualquer commit novo dela passaria a rodar em\ntoda sessão",
            "o mesmo vale para os plugins que ele liga",
        ):
            self.assertNotIn(overclaim, doc)

    def test_the_doc_says_apply_brings_the_pin_forward_in_one_run_per_repository(self) -> None:
        # #118: the doc no longer sends a consumer to edit the ref by hand; one --apply moves it, in both files.
        doc = DOC.read_text(encoding="utf-8")
        self.assertIn("um único `--apply` por repositório", doc)
        self.assertRegex(doc, r"(?s)`--apply`.{0,300}troca a ref.{0,300}mesmo repositório")
        for stale in ("nunca reescreve uma ref", "não troca uma ref", "a troca é à mão", "O `--apply` só acrescenta", "O `--apply` continua só"):
            self.assertNotIn(stale, doc)

    def test_no_comment_says_the_pin_fixes_the_hooks_and_agents(self) -> None:
        # #118/AC-4: the comments beside the pin say what it holds; the installer in the scripts-test header is at the pin.
        codex = CODEX_SOURCE.read_text(encoding="utf-8")
        self.assertNotIn("its hooks and agents run in every session", codex)
        self.assertIn("git-subdir", codex)
        self.assertIn("plugin code", codex)
        self.assertNotIn("installer of ahrena-framework main", SCRIPTS_TEST.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
