"""The Claude Code and Codex install check (barte-ai-services/.github#86, plan #87): the script, the cases and the workflow.

A case of claude-settings-cases/ is a repository root: .claude/settings.json, .codex/config.toml, CLAUDE.md, AGENTS.md.
The script cases are offline. The directive cases run the real installer of ahrena-framework, whose path is in
AHRENA_INSTALLER (the scripts-test job fetches it from ahrena-framework main), and the installer of the previous pin in
AHRENA_PREVIOUS_INSTALLER; without them they skip locally and fail under CI. The dual directive check is also tested
offline, against fake installers.

The Ahrena is never pinned (barte-ai-services/.github#181, plan #184): the `ahrena` marketplace and the installer follow
ahrenatechnology/ahrena-framework main, like `barte`. During the switch the check also accepts the previous pin
(PREVIOUS) and the directive of its installer, so no repository turns red before its own pull request lands; stage 2
(#185) drops both.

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
import time
import tomllib
import unittest
from unittest import mock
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
# `#184`: the installer checkout is `repository: ahrenatechnology/ahrena-framework`, its `ref:`, the comment, and its `path:`.
INSTALLER_REF = re.compile(r"repository: ahrenatechnology/ahrena-framework\n\s+ref: (\S+)(?: +# (.+))?\n\s+path: (\S+)")
# `#184`: the commit the `ahrena` marketplace and the installer were pinned to (`#118`); accepted only during the switch to main.
PREVIOUS = "b68b90f292a491f504ab79354c8d2924ff753ad4"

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
PREVIOUS_INSTALLER = os.environ.get("AHRENA_PREVIOUS_INSTALLER")


def call(*args: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = claude_settings_check.main(list(args))
    return code, out.getvalue()


def pin() -> str:
    """The commit the source declares for the `ahrena` marketplace in agents/claude-settings.json."""
    source = json.loads(SOURCE.read_text(encoding="utf-8"))
    return str(source["extraKnownMarketplaces"]["ahrena"]["source"]["ref"])


def with_ahrena_ref(directory: Path, ref: str) -> None:
    """Moves the `ahrena` ref of the two files under `directory` (a source folder or a repository root) to `ref`, and only it."""
    for json_path in (directory / "claude-settings.json", directory / ".claude" / "settings.json"):
        if json_path.is_file():
            data = json.loads(json_path.read_text(encoding="utf-8"))
            data["extraKnownMarketplaces"]["ahrena"]["source"]["ref"] = ref
            json_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    for toml_path in (directory / "codex-config.toml", directory / ".codex" / "config.toml"):
        if toml_path.is_file():
            moved = claude_settings_check.move_codex_ref(toml_path.read_text(encoding="utf-8"), "ahrena", ref)
            assert moved is not None, toml_path
            toml_path.write_text(moved, encoding="utf-8")


def fake_installer(directory: Path, name: str, code: int, says: str) -> Path:
    """An install.py that answers `--check` with `code` and `says`, and records the root it was given."""
    path = directory / name / "install.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        "import pathlib, sys\n"
        f"pathlib.Path({str(path.parent / 'called')!r}).write_text(' '.join(sys.argv[1:]))\n"
        f"print({says!r})\n"
        f"sys.exit({code})\n",
        encoding="utf-8",
    )
    return path


def directive(root: Path, *installers: Path | str) -> tuple[int, str]:
    args: list[str] = ["--root", str(root)]
    for path in installers:
        args += ["--directive", str(path)]
    return call(*args)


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


class MainTest(unittest.TestCase):
    """The `ahrena` marketplace follows main in both sources, never a pin (barte-ai-services/.github#181, plan #184)."""

    def setUp(self) -> None:
        self.claude_text = SOURCE.read_text(encoding="utf-8")
        self.codex_text = CODEX_SOURCE.read_text(encoding="utf-8")

    def test_the_claude_source_points_ahrena_and_barte_at_main(self) -> None:
        # `#184/AC-3`
        source = json.loads(self.claude_text)
        self.assertEqual(source["extraKnownMarketplaces"]["ahrena"]["source"]["ref"], "main")
        self.assertEqual(source["extraKnownMarketplaces"]["barte"]["source"]["ref"], "main")
        self.assertNotIn(PREVIOUS, self.claude_text)

    def test_the_codex_source_points_ahrena_and_barte_at_main(self) -> None:
        # `#184/AC-3`
        codex = tomllib.loads(self.codex_text)
        self.assertEqual(codex["marketplaces"]["ahrena"]["ref"], "main")
        self.assertEqual(codex["marketplaces"]["barte"]["ref"], "main")
        self.assertNotIn(PREVIOUS, self.codex_text)

    def test_the_claude_source_stays_strict_json_without_a_comment(self) -> None:
        # `#118/AC-1`: Claude Code reads strict JSON; the why lives in docs/claude-settings.md.
        text = self.claude_text
        self.assertNotIn("//", text.replace("https://", ""))
        self.assertNotIn("/*", text)
        json.loads(text)

    def test_the_codex_source_says_the_ahrena_is_never_pinned(self) -> None:
        # `#184/AC-3`
        comments = " ".join(line for line in self.codex_text.splitlines() if line.lstrip().startswith("#"))
        self.assertIn("never pinned", comments)
        self.assertIn("#181", comments)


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

    def test_main_is_accepted_for_ahrena_in_both_files(self) -> None:
        # `#184/AC-1`: a repository that declares `ahrena` on main, in the Claude JSON and the Codex TOML, passes.
        code, errors = run("complete-with-extras")
        self.assertEqual((code, errors), (0, []))
        settings = json.loads((CASES / "complete-with-extras" / ".claude" / "settings.json").read_text(encoding="utf-8"))
        config = tomllib.loads((CASES / "complete-with-extras" / ".codex" / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(settings["extraKnownMarketplaces"]["ahrena"]["source"]["ref"], "main")
        self.assertEqual(config["marketplaces"]["ahrena"]["ref"], "main")

    def test_the_previous_pin_is_accepted_during_the_switch_with_a_warning(self) -> None:
        # `#184/AC-2`: a repository still on b68b90f2 in both files passes, and is told it is on the previous pin.
        code, text = call("--root", str(CASES / "previous-pin"), "--source-dir", str(REPO / "agents"))
        self.assertEqual(code, 0, text)
        self.assertEqual([line for line in text.splitlines() if line.startswith("::error")], [])
        warnings = [line for line in text.splitlines() if line.startswith("::warning")]
        self.assertEqual(len(warnings), 2, text)
        for line in warnings:
            self.assertIn(PREVIOUS, line)
            self.assertIn("--apply", line)

    def test_the_previous_pin_is_accepted_only_for_ahrena(self) -> None:
        # `#184/AC-2`: the switch is the Ahrena's; `barte` on that commit is still another ref.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            shutil.copytree(CASES / "complete-with-extras", root)
            settings = root / ".claude" / "settings.json"
            data = json.loads(settings.read_text(encoding="utf-8"))
            data["extraKnownMarketplaces"]["barte"]["source"]["ref"] = PREVIOUS
            settings.write_text(json.dumps(data), encoding="utf-8")
            code, text = call("--root", str(root), "--source-dir", str(REPO / "agents"))
        errors = [line for line in text.splitlines() if line.startswith("::error")]
        self.assertEqual(code, 1, text)
        self.assertEqual(len(errors), 1, text)
        self.assertIn("marketplace `barte`", errors[0])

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

    def test_a_tag_or_another_commit_is_refused_for_ahrena_and_names_the_ref(self) -> None:
        # `#184/AC-1`: only main (and, during the switch, the previous pin) passes; a tag or another SHA fails in each file.
        for other in ("v1", "0123456789abcdef0123456789abcdef01234567"):
            with self.subTest(ref=other), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "repo"
                shutil.copytree(CASES / "complete-with-extras", root)
                with_ahrena_ref(root, other)
                code, text = call("--root", str(root), "--source-dir", str(REPO / "agents"))
                errors = [line for line in text.splitlines() if line.startswith("::error")]
                self.assertEqual(code, 1, text)
                self.assertEqual(len(errors), 2, text)
                for line in errors:
                    self.assertIn("marketplace `ahrena`", line)
                    self.assertIn(repr(other), line)
                    self.assertIn(repr(pin()), line)

    def test_the_check_accepts_whatever_ref_the_source_declares(self) -> None:
        # `#118/AC-2`: the source decides the ref; the script knows only the previous pin, for the switch.
        other = "0123456789abcdef0123456789abcdef01234567"
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source_dir = base / "agents"
            shutil.copytree(REPO / "agents", source_dir)
            with_ahrena_ref(source_dir, other)
            root = base / "repo"
            shutil.copytree(CASES / "complete-with-extras", root)
            code, text = call("--root", str(root), "--source-dir", str(source_dir))
            errors = [line for line in text.splitlines() if line.startswith("::error")]
            self.assertEqual(code, 1, text)
            self.assertEqual(len(errors), 2, text)
            with_ahrena_ref(root, other)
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
             "no-claude-md", "no-agents-md", "directive-absent", "directive-stale", "stale-ref", "previous-pin"},
        )


class DirectiveTest(unittest.TestCase):
    """The directive is the installer's to judge: `install.py --check` of ahrena-framework main, then of the previous pin."""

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
            code, text = installer("--scope", "project", str(root))
            self.assertEqual(code, 0, text)
            code, text = installer("--check", str(root))
            self.assertEqual(code, 0, text)
            self.assertEqual(call("--root", str(root), "--source-dir", str(REPO / "agents"))[0], 0)


class DualDirectiveTest(unittest.TestCase):
    """`--directive` runs each installer's `--check` in order: main first, the previous pin only during the switch (#184)."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "repo"
        self.root.mkdir()

    def test_the_directive_of_main_passes_without_asking_the_previous_installer(self) -> None:
        # `#184/AC-1`
        current = fake_installer(self.base, "main", 0, "claude: directive present and current in CLAUDE.md")
        previous = fake_installer(self.base, "previous", 1, "never asked")
        code, text = directive(self.root, current, previous)
        self.assertEqual(code, 0, text)
        self.assertIn("present and current", text)
        self.assertEqual((current.parent / "called").read_text(encoding="utf-8"), f"--check {self.root}")
        self.assertFalse((previous.parent / "called").exists())
        self.assertNotIn("::warning", text)

    def test_the_directive_of_the_previous_pin_passes_during_the_switch_with_a_warning(self) -> None:
        # `#184/AC-2`: the directive the b68b90f2 installer wrote is STALE for main's installer, and still passes.
        current = fake_installer(self.base, "main", 1, "claude: directive STALE in CLAUDE.md; run install.py to refresh it")
        previous = fake_installer(self.base, "previous", 0, "claude: directive present and current in CLAUDE.md")
        code, text = directive(self.root, current, previous)
        self.assertEqual(code, 0, text)
        warnings = [line for line in text.splitlines() if line.startswith("::warning")]
        self.assertEqual(len(warnings), 1, text)
        self.assertIn("#181", warnings[0])
        self.assertIn("main", warnings[0])

    def test_a_directive_no_installer_accepts_is_refused_with_the_report_of_main(self) -> None:
        # `#184/AC-1`, `#184/AC-2`
        current = fake_installer(self.base, "main", 1, "claude: directive ABSENT from CLAUDE.md")
        previous = fake_installer(self.base, "previous", 1, "claude: directive ABSENT from CLAUDE.md")
        code, text = directive(self.root, current, previous)
        self.assertEqual(code, 1, text)
        self.assertIn("directive ABSENT", text)
        self.assertEqual(len([line for line in text.splitlines() if line.startswith("::error")]), 1, text)

    def test_a_malformed_settings_error_of_main_is_not_hidden_by_the_previous_installer(self) -> None:
        # `#184/AC-2`: exit 2 is an error of the repository, not a stale directive; the fallback does not apply.
        current = fake_installer(self.base, "main", 2, "settings.json is malformed")
        previous = fake_installer(self.base, "previous", 0, "fine")
        code, text = directive(self.root, current, previous)
        self.assertEqual(code, 2, text)
        self.assertFalse((previous.parent / "called").exists())

    def test_a_missing_installer_is_an_error(self) -> None:
        # `#184/AC-1`
        code, text = directive(self.root, self.base / "absent" / "install.py")
        self.assertEqual(code, 2, text)
        self.assertIn("::error", text)


GRACE = HERE / "claude-settings-grace" / "install.py"
SKILL = Path("engineering") / "development" / "skills" / "installing-the-agency"
HOUR = 3600
# `#243`: no developer or org git configuration (signing, hooks) reaches the fixture histories.
GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(repo: Path, *args: str, at: float | None = None) -> str:
    env = dict(GIT_ENV)
    if at is not None:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"@{int(at)} +0000"
    done = subprocess.run(["git", "-C", str(repo), "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", *args],
                          capture_output=True, text=True, env=env, check=True)
    return done.stdout.strip()


class FrameworkHistory:
    """A temporary git repository shaped like ahrena-framework, whose installer is the fixture, one commit per version."""

    def __init__(self, base: Path) -> None:
        self.repo = base / "framework"
        self.repo.mkdir()
        self.installer = self.repo / SKILL / "scripts" / "install.py"
        self.installer.parent.mkdir(parents=True)
        (self.repo / SKILL / "references").mkdir()
        git(self.repo, "init", "-q", "-b", "main")

    def commit(self, hours_ago: float, directive: str | None = None, stale_exit: int = 1, other: str | None = None) -> str:
        """Commits the installer with `directive` (or the agency file `other`, or a file outside the skill), `hours_ago`."""
        if directive is not None:
            text = GRACE.read_text(encoding="utf-8")
            text = text.replace('DIRECTIVE = "Fixture directive, version one."', f"DIRECTIVE = {directive!r}")
            text = text.replace("STALE_EXIT = 1", f"STALE_EXIT = {stale_exit}")
            self.installer.write_text(text, encoding="utf-8")
        if other is not None:
            (self.repo / SKILL / "references" / "agency.json").write_text(json.dumps({"note": other}) + "\n", encoding="utf-8")
        if directive is None and other is None:
            (self.repo / "README.md").write_text(f"outside the skill, {hours_ago}\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", f"fixture {hours_ago}", at=time.time() - hours_ago * HOUR)
        return git(self.repo, "rev-parse", "HEAD")


def caller(base: Path, history: FrameworkHistory, revision: str, name: str = "caller") -> Path:
    """A repository whose CLAUDE.md and AGENTS.md hold the block the fixture installer of `revision` wrote."""
    root = base / name
    root.mkdir()
    for filename in ("CLAUDE.md", "AGENTS.md"):
        (root / filename).write_text(f"# {filename}\n\nThe repository's own text.\n", encoding="utf-8")
    script = base / f"install-{revision[:12]}.py"
    script.write_text(git(history.repo, "show", f"{revision}:{(SKILL / 'scripts' / 'install.py').as_posix()}") + "\n", encoding="utf-8")
    subprocess.run([sys.executable, "-I", str(script), str(root)], capture_output=True, text=True, check=True)
    return root


def grace(root: Path, history: FrameworkHistory, *previous: Path) -> tuple[int, str]:
    args: list[str] = ["--root", str(root), "--directive", str(history.installer)]
    for path in previous:
        args += ["--directive", str(path)]
    return call(*args, "--directive-history", str(history.repo))


def annotations(text: str, kind: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith(f"::{kind}")]


class GraceWindowTest(unittest.TestCase):
    """`#243`: the directive the installer wrote before its newest directive change passes for 72 hours, with a warning."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.history = FrameworkHistory(self.base)
        self.old = self.history.commit(400, "Fixture directive, version one.")
        self.history.commit(300, other="an agency change that leaves the directive")

    def change(self, hours_ago: float, stale_exit: int = 1) -> str:
        """The newest directive change, `hours_ago`, followed by commits that do not change the directive."""
        changed = self.history.commit(hours_ago, "Fixture directive, version two.", stale_exit)
        self.history.commit(hours_ago / 2, other="a later agency change")
        self.history.commit(hours_ago / 4)
        return changed

    def hours_left(self, warning: str) -> int:
        match = re.search(r"(\d+) hours left", warning)
        self.assertIsNotNone(match, warning)
        return int(match.group(1)) if match else -1

    def test_the_previous_directive_passes_with_a_warning_naming_the_commit_and_the_hours_left(self) -> None:
        # `#243/AC-1`: the stale directive fails `--check` (as once ahrena-framework#514 lands) and the window lets it pass.
        changed = self.change(10)
        root = caller(self.base, self.history, self.old)
        code, text = grace(root, self.history)
        self.assertEqual(code, 0, text)
        warnings = annotations(text, "warning")
        self.assertEqual(len(warnings), 1, text)
        self.assertIn(changed, warnings[0])
        self.assertIn(self.hours_left(warnings[0]), (61, 62), warnings[0])
        self.assertEqual(annotations(text, "error"), [], text)

    def test_the_previous_directive_passes_without_asking_the_previous_pin(self) -> None:
        # `#243/AC-1`, `#184`: the window decides before the installer of the previous pin is asked.
        self.change(10)
        root = caller(self.base, self.history, self.old)
        pin_installer = fake_installer(self.base, "previous", 1, "never asked")
        code, text = grace(root, self.history, pin_installer)
        self.assertEqual(code, 0, text)
        self.assertFalse((pin_installer.parent / "called").exists())

    def test_while_the_installer_passes_a_stale_directive_the_window_still_warns_with_the_hours_left(self) -> None:
        # `#243/AC-1`: today ahrena-framework#506 exits 0 on a stale directive; the check stays green and names the window.
        changed = self.change(10, stale_exit=0)
        root = caller(self.base, self.history, self.old)
        code, text = grace(root, self.history)
        self.assertEqual(code, 0, text)
        warnings = annotations(text, "warning")
        self.assertEqual(len(warnings), 1, text)
        self.assertIn(changed, warnings[0])
        self.assertIn(self.hours_left(warnings[0]), (61, 62), warnings[0])

    def test_the_current_directive_passes_without_a_warning(self) -> None:
        # `#243/AC-1`: the window says nothing to a repository that is up to date.
        changed = self.change(10)
        root = caller(self.base, self.history, changed)
        code, text = grace(root, self.history)
        self.assertEqual((code, annotations(text, "warning"), annotations(text, "error")), (0, [], []), text)

    def test_the_previous_directive_fails_once_the_change_is_72_hours_old(self) -> None:
        # `#243/AC-2`
        changed = self.change(80)
        root = caller(self.base, self.history, self.old)
        code, text = grace(root, self.history)
        self.assertEqual(code, 1, text)
        errors = annotations(text, "error")
        self.assertEqual(len(errors), 1, text)
        self.assertIn(changed, errors[0])
        self.assertIn("72", errors[0])
        self.assertEqual(annotations(text, "warning"), [], text)

    def test_the_window_closes_at_exactly_72_hours(self) -> None:
        # `#243/AC-2`: at 72 hours the directive fails; one second before, it passes.
        changed = self.change(100)
        root = caller(self.base, self.history, self.old)
        at = int(git(self.history.repo, "log", "-1", "--format=%ct", changed))
        args = (root, [self.history.installer], self.history.repo)
        for now, expected in ((at + 72 * HOUR, 1), (at + 72 * HOUR - 1, 0)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = claude_settings_check.check_directive(*args, now=now)
            self.assertEqual(code, expected, out.getvalue())

    def test_while_the_installer_passes_a_stale_directive_an_expired_window_does_not_turn_the_caller_red(self) -> None:
        # `#243/AC-2`: before ahrena-framework#514 the installer decides; the check warns that the window is over.
        changed = self.change(80, stale_exit=0)
        root = caller(self.base, self.history, self.old)
        code, text = grace(root, self.history)
        self.assertEqual(code, 0, text)
        warnings = annotations(text, "warning")
        self.assertEqual(len(warnings), 1, text)
        self.assertIn(changed, warnings[0])
        self.assertNotIn("hours left", warnings[0])

    def test_an_absent_directive_fails_as_today(self) -> None:
        # `#243/AC-3`
        self.change(10)
        root = self.base / "caller"
        root.mkdir()
        (root / "CLAUDE.md").write_text("# CLAUDE.md\n", encoding="utf-8")
        (root / "AGENTS.md").write_text("# AGENTS.md\n", encoding="utf-8")
        code, text = grace(root, self.history)
        self.assertEqual(code, 1, text)
        self.assertIn("directive ABSENT", text)
        self.assertEqual(len(annotations(text, "error")), 1, text)
        self.assertEqual(annotations(text, "warning"), [], text)

    def test_a_directive_that_is_neither_current_nor_previous_fails_as_today(self) -> None:
        # `#243/AC-3`: the directive before the previous one is not in the window.
        older = self.history.commit(250, "Fixture directive, version zero.")
        self.history.commit(240, "Fixture directive, version one.")
        self.change(10)
        root = caller(self.base, self.history, older)
        code, text = grace(root, self.history)
        self.assertEqual(code, 1, text)
        self.assertEqual(len(annotations(text, "error")), 1, text)
        self.assertEqual(annotations(text, "warning"), [], text)

    def test_one_file_previous_and_the_other_edited_fails(self) -> None:
        # `#243/AC-3`: the window takes a file only when it is exactly the previous block.
        self.change(10)
        root = caller(self.base, self.history, self.old)
        agents = root / "AGENTS.md"
        agents.write_text(agents.read_text(encoding="utf-8").replace("version one.", "version one, edited."), encoding="utf-8")
        code, text = grace(root, self.history)
        self.assertEqual(code, 1, text)
        self.assertEqual(annotations(text, "warning"), [], text)

    def test_the_window_does_not_hide_another_failure_of_the_installer(self) -> None:
        # `#243/AC-3`: a missing plugin still fails, even with the previous directive inside the window.
        self.change(10)
        root = caller(self.base, self.history, self.old)
        (root / "other-failure").write_text("", encoding="utf-8")
        code, text = grace(root, self.history)
        self.assertEqual(code, 1, text)
        self.assertIn("a plugin of the agency is missing", text)
        self.assertEqual(annotations(text, "warning"), [], text)

    def test_an_installer_error_is_not_a_stale_directive(self) -> None:
        # `#243/AC-3`, `#184`: exit 2 fails at once; the window and the previous pin are not asked.
        self.change(10)
        root = caller(self.base, self.history, self.old)
        broken = fake_installer(self.base, "main", 2, "settings.json is malformed")
        pin_installer = fake_installer(self.base, "previous", 0, "fine")
        code, text = call("--root", str(root), "--directive", str(broken), "--directive", str(pin_installer),
                          "--directive-history", str(self.history.repo))
        self.assertEqual(code, 2, text)
        self.assertFalse((pin_installer.parent / "called").exists())
        self.assertEqual(annotations(text, "warning"), [], text)

    def test_a_history_with_no_directive_change_fails_a_stale_directive_as_today(self) -> None:
        # `#243/AC-3`: commits that leave the block (an agency change, a file outside the skill) open no window.
        self.history.commit(5, other="another agency change")
        self.history.commit(4)
        root = self.base / "caller"
        root.mkdir()
        (root / "AGENTS.md").write_text("<!-- ahrena:agency:start -->\nsomething else\n<!-- ahrena:agency:end -->\n", encoding="utf-8")
        code, text = grace(root, self.history)
        self.assertEqual(code, 1, text)
        self.assertEqual(annotations(text, "warning"), [], text)

    def test_a_history_that_is_not_a_git_repository_fails_a_stale_directive_as_today(self) -> None:
        # `#243/AC-3`: the window degrades to today's check; it never passes what it cannot read.
        self.change(10)
        root = caller(self.base, self.history, self.old)
        shutil.rmtree(self.history.repo / ".git")
        code, text = grace(root, self.history)
        self.assertEqual(code, 1, text)
        self.assertEqual(annotations(text, "warning"), [], text)

    def test_the_window_reads_only_the_local_history_and_writes_nothing_in_the_caller(self) -> None:
        # `#243/AC-4`: no network, no credential: git reads the checkout; the caller's files are left as they were.
        self.change(10)
        root = caller(self.base, self.history, self.old)
        before = {path.name: path.read_bytes() for path in root.iterdir()}
        with mock.patch.dict(os.environ, {"GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "file"}):
            code, text = grace(root, self.history)
        self.assertEqual(code, 0, text)
        self.assertEqual({path.name: path.read_bytes() for path in root.iterdir()}, before)


class FrameworkHistoryTest(unittest.TestCase):
    """`#243`: the window reads the real history of ahrena-framework, whose checkout is in AHRENA_HISTORY under CI."""

    def test_the_newest_directive_change_of_ahrena_framework_is_found_and_rendered(self) -> None:
        # `#243/AC-1`, `#243/AC-4`
        history = os.environ.get("AHRENA_HISTORY")
        if not history or not INSTALLER:
            if os.environ.get("CI"):
                raise AssertionError("AHRENA_HISTORY is not set: the job must fetch ahrena-framework main with its history")
            raise unittest.SkipTest("AHRENA_HISTORY is not set")
        change = claude_settings_check.directive_change(Path(history), Path(INSTALLER))
        self.assertIsNotNone(change)
        assert change is not None
        self.assertRegex(change.commit, SHA)
        for name in ("CLAUDE.md", "AGENTS.md"):
            self.assertTrue(change.previous[name].startswith("<!-- ahrena:agency:start -->"), name)
            self.assertTrue(change.current[name].endswith("<!-- ahrena:agency:end -->"), name)
            self.assertNotEqual(change.previous[name], change.current[name], name)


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

    def test_apply_moves_the_previous_pin_to_main(self) -> None:
        # `#184/AC-2`, `#118`: the previous pin on the same repository is brought to the source's main, in both files.
        floating = {"extraKnownMarketplaces": {"ahrena": {"source": {"source": "github", "repo": "ahrenatechnology/ahrena-framework", "ref": PREVIOUS}}}}
        self.settings.parent.mkdir()
        self.settings.write_text(json.dumps(floating), encoding="utf-8")
        self.config.parent.mkdir()
        self.config.write_text(f'[marketplaces.ahrena]\nsource_type = "git"\nsource = "https://github.com/ahrenatechnology/ahrena-framework.git"\nref = "{PREVIOUS}"\n', encoding="utf-8")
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
        # `#118`: without --apply a differing ref is a failure, one line per marketplace and file; `#184/AC-2`: the previous pin
        # in the Codex file is a warning, not a failure.
        code, errors = self.check()
        self.assertEqual(code, 1, errors)
        self.assertEqual(len(errors), 3, errors)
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
        moved = self.before[1].replace(f'ref = "{PREVIOUS}"   # the previous pin', f'ref = "{pin()}"   # the previous pin').replace("ref = 'v0'", "ref = 'main'")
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
        inline = '[marketplaces]\nahrena = { source_type = "git", source = "https://github.com/ahrenatechnology/ahrena-framework.git", ref = "v1" }\n'
        self.config.write_text(inline, encoding="utf-8")
        code, text = self.apply()
        self.assertEqual(code, 0, text)
        self.assertTrue(self.config.read_text(encoding="utf-8").startswith(inline))
        self.assertEqual(tomllib.loads(self.config.read_text(encoding="utf-8"))["marketplaces"]["ahrena"]["ref"], "v1")
        self.assertIn("marketplace ahrena is declared differently; left as is", text)
        self.assertEqual(self.check()[0], 1)

    def test_apply_moves_a_ref_under_a_quoted_header_and_still_appends_what_is_missing(self) -> None:
        # #118: the header and its comment stay, the ref moves, and the tables the file lacks are appended after.
        head = '[marketplaces."ahrena"]  # the catalog\nsource_type = "git"\nsource = "https://github.com/ahrenatechnology/ahrena-framework.git"\n'
        self.config.write_text(head + 'ref = "v1"\n', encoding="utf-8")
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

    def test_it_checks_the_directive_with_the_installer_of_main_then_of_the_previous_pin(self) -> None:
        # `#184/AC-1`, `#184/AC-2`: the script runs `install.py --check` of main first, and of b68b90f2 only as the fallback.
        self.assertIn("repository: ahrenatechnology/ahrena-framework", self.text)
        self.assertIn("engineering/development/skills/installing-the-agency", self.text)
        self.assertRegex(
            self.text,
            r"claude_settings_check\.py[^\n]*\\\n\s+--directive \.ahrena-framework/\S+/install\.py \\\n\s+--directive \.ahrena-framework-previous/\S+/install\.py",
        )
        self.assertIn("name: claude-settings", self.text)

    def test_the_directive_step_reads_the_history_of_the_installer_checkout(self) -> None:
        # `#243/AC-1`, `#243/AC-2`: the window finds the previous directive in the history of the main checkout.
        self.assertRegex(
            self.text,
            r"--directive \.ahrena-framework-previous/\S+/install\.py \\\n\s+--directive-history \.ahrena-framework\n",
        )

    def test_the_history_comes_from_the_public_framework_with_no_credential(self) -> None:
        # `#243/AC-4`: a full-history checkout of ahrenatechnology/ahrena-framework, no token, no secret, no new permission.
        for name, text in (("claude-settings-check.yml", self.text), ("scripts-test.yml", SCRIPTS_TEST.read_text(encoding="utf-8"))):
            step = re.search(r"repository: ahrenatechnology/ahrena-framework\n\s+ref: main\n\s+path: \.ahrena-framework\n((?:\s+[a-z-]+: .*\n)+)", text)
            self.assertIsNotNone(step, name)
            assert step is not None
            self.assertIn("fetch-depth: 0", step.group(1), name)
            self.assertIn("persist-credentials: false", step.group(1), name)
            self.assertNotIn("token:", step.group(1), name)
        self.assertNotIn("secrets.", self.text)
        self.assertNotIn("id-token", self.text)
        permissions = re.findall(r"permissions:\n((?:\s+[a-z-]+: \S+\n)+)", self.text)
        self.assertEqual([block.split() for block in permissions], [["contents:", "read"], ["contents:", "read"]])

    def test_actions_are_pinned_by_sha(self) -> None:
        # #86/AC-3
        for line in self.text.splitlines():
            if line.lstrip().startswith("#"):
                continue
            match = re.search(r"uses:\s*(\S+)", line)
            if match and not match.group(1).startswith("./"):
                self.assertRegex(match.group(1), r"@[0-9a-f]{40}$", line)

    def test_the_installer_is_fetched_from_main_and_the_previous_one_from_the_old_pin(self) -> None:
        # `#184/AC-1`, `#184/AC-2`, `#184/AC-3`: in the check workflow and in the scripts-test job, main and the previous pin.
        for name, text in (("claude-settings-check.yml", self.text), ("scripts-test.yml", SCRIPTS_TEST.read_text(encoding="utf-8"))):
            found = {path: (ref, comment) for ref, comment, path in INSTALLER_REF.findall(text)}
            self.assertEqual(set(found), {".ahrena-framework", ".ahrena-framework-previous"}, name)
            self.assertEqual(found[".ahrena-framework"][0], "main", name)
            self.assertEqual(found[".ahrena-framework-previous"][0], PREVIOUS, name)
            self.assertIn("#181", found[".ahrena-framework-previous"][1], name)

    def test_the_header_says_the_ahrena_follows_main(self) -> None:
        # `#184/AC-3`
        self.assertIn("never pinned", self.text)
        self.assertNotIn("Move the pin", self.text)

    def test_scripts_test_runs_this_module(self) -> None:
        # #86/AC-3
        text = SCRIPTS_TEST.read_text(encoding="utf-8")
        self.assertIn("claude_settings_check_test.py", text)
        self.assertIn('".github/workflows/claude-settings-check.yml"', text)
        self.assertIn('"docs/claude-settings.md"', text)
        self.assertIn("AHRENA_INSTALLER", text)
        self.assertIn("AHRENA_PREVIOUS_INSTALLER", text)
        self.assertIn("AHRENA_HISTORY: ${{ github.workspace }}/.ahrena-framework\n", text)
        self.assertIn("repository: ahrenatechnology/ahrena-framework", text)


class RepositoryTest(unittest.TestCase):
    def test_this_repository_has_the_four_things_and_calls_the_check(self) -> None:
        # #86/AC-4
        code, text = call("--root", str(REPO), "--source-dir", str(REPO / "agents"))
        self.assertEqual(code, 0, text)
        ci = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("claude-settings:", ci)
        self.assertIn("claude-settings-check.yml", ci)

    def test_this_repository_has_a_directive_the_dual_check_accepts(self) -> None:
        # `#86/AC-4`, `#184/AC-2`: main's installer, or during the switch the previous pin's; this repository's own files move with `#185`.
        installer("--check", str(REPO)) if not PREVIOUS_INSTALLER else None
        if not PREVIOUS_INSTALLER:
            if os.environ.get("CI"):
                raise AssertionError("AHRENA_PREVIOUS_INSTALLER is not set: the job must fetch ahrena-framework at the previous pin")
            raise unittest.SkipTest("AHRENA_PREVIOUS_INSTALLER is not set")
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": home, "HOME": home}):
            code, text = directive(REPO, str(INSTALLER), PREVIOUS_INSTALLER)
        self.assertEqual(code, 0, text)

    def test_this_repository_declares_ahrena_on_a_ref_the_check_accepts_in_both_files(self) -> None:
        # `#184/AC-2`: main, or the previous pin until this repository's own files move (`#185`).
        settings = json.loads((REPO / ".claude" / "settings.json").read_text(encoding="utf-8"))
        config = tomllib.loads((REPO / ".codex" / "config.toml").read_text(encoding="utf-8"))
        self.assertIn(settings["extraKnownMarketplaces"]["ahrena"]["source"]["ref"], {pin(), PREVIOUS})
        self.assertIn(config["marketplaces"]["ahrena"]["ref"], {pin(), PREVIOUS})

    def test_the_doc_exists(self) -> None:
        # #86/AC-1
        doc = DOC.read_text(encoding="utf-8")
        self.assertIn("agents/claude-settings.json", doc)
        self.assertIn("agents/codex-config.toml", doc)
        self.assertIn("install.py", doc)

    def test_the_doc_says_the_ahrena_is_never_pinned_and_why(self) -> None:
        # `#184/AC-4` (checked by review; this keeps the statement from being dropped)
        doc = DOC.read_text(encoding="utf-8")
        self.assertIn("O Ahrena nunca é fixado", doc)
        self.assertIn("é nosso", doc)
        self.assertIn("melhorias", doc)
        self.assertIn("27/12/2026", doc)
        self.assertIn("#181", doc)
        self.assertIn(PREVIOUS, doc)
        self.assertNotIn("A ref atual do `ahrena`", doc)
        self.assertNotIn("Como subir o pin", doc)

    def test_the_doc_explains_the_grace_window(self) -> None:
        # `#243/AC-1`, `#243/AC-2`, `#243/AC-4` (checked by review; this keeps the statement from being dropped)
        doc = DOC.read_text(encoding="utf-8")
        for said in ("72 horas", "#243", "--directive-history", "ahrena-framework#506", "ahrena-framework#514", "contents: read", "claude-settings-grace"):
            self.assertIn(said, doc)

    def test_the_doc_names_the_files_and_the_tests(self) -> None:
        # `#118/AC-4`, `#184/AC-4`
        doc = DOC.read_text(encoding="utf-8")
        for name in ("claude_settings_check_test.py", "scripts-test.yml", "claude-settings-check.yml", "barte-ai-services/barte-forge", "git-subdir", "marketplace.json"):
            self.assertIn(name, doc)

    def test_the_doc_says_apply_brings_the_ref_forward_in_one_run_per_repository(self) -> None:
        # `#118`, `#184/AC-2`: one --apply moves the previous pin to main, in both files.
        doc = DOC.read_text(encoding="utf-8")
        self.assertIn("um único `--apply` por repositório", doc)
        self.assertRegex(doc, r"(?s)`--apply`.{0,300}troca a ref.{0,300}mesmo repositório")
        for stale in ("nunca reescreve uma ref", "não troca uma ref", "a troca é à mão", "O `--apply` só acrescenta", "O `--apply` continua só"):
            self.assertNotIn(stale, doc)

    def test_no_comment_says_the_ahrena_is_pinned(self) -> None:
        # `#184/AC-3`: the comments of the Codex source and of scripts-test say main.
        codex = CODEX_SOURCE.read_text(encoding="utf-8")
        self.assertNotIn("is pinned to a commit", codex)
        self.assertNotIn("pinned commit", SCRIPTS_TEST.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
