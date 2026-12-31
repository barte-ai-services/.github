"""The 72-hour grace window of handbook-check.yml (barte-ai-services/.github#264, plan #265).

Offline and stdlib only: the step of the workflow runs against temporary git repositories and a fake curl.

    python3 -m unittest discover -s .github/scripts -p handbook_grace_test.py -v
"""

from __future__ import annotations

import contextlib
import importlib
import io
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from handbook_block_test import REPO, WORKFLOWS, check_script, job

HOUR = 3600
BLOCK_PATH = "agents/handbook-block.md"
SCRIPT_PATH = ".github/scripts/handbook_grace.py"
STALE = "The handbook block in AGENTS.md is stale. Copy agents/handbook-block.md from barte-ai-services/.github over it."
# No developer or org git configuration (signing, hooks) reaches the fixtures.
GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def block(text: str) -> str:
    return f"<!-- barte:handbook:start -->\n{text}\n<!-- barte:handbook:end -->\n"


def git(repo: Path, *args: str, at: float | None = None) -> str:
    env = dict(GIT_ENV)
    if at is not None:
        env["GIT_COMMITTER_DATE"] = f"@{int(at)} +0000"
        env["GIT_AUTHOR_DATE"] = "@1000000000 +0000"  # the author's date never counts
    done = subprocess.run(["git", "-C", str(repo), "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", *args],
                          capture_output=True, text=True, env=env, check=True)
    return done.stdout.strip()


def runner_commands(stdout: str) -> list[str]:
    """The workflow commands the runner would obey: a carriage return ends a line, and stop-commands is honoured."""
    obeyed: list[str] = []
    token: str | None = None
    for line in re.split(r"\r\n|\r|\n", stdout):
        line = line.strip()
        if token is not None:
            if line == f"::{token}::":
                token = None
            continue
        stop = re.fullmatch(r"::stop-commands::(\S+)", line)
        if stop:
            token = stop.group(1)
        elif line.startswith("::") or "##[" in line:
            obeyed.append(line)
    if token is not None:
        obeyed.append("commands were never resumed")
    return obeyed


class GraceCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.now = time.time()
        self.source = self.base / "source"
        (self.source / "agents").mkdir(parents=True)
        git(self.source, "init", "-q", "-b", "main")
        # github.com serves partial clones; the fixture does the same, so the lazy fetch of the script is exercised.
        git(self.source, "config", "uploadpack.allowFilter", "true")
        git(self.source, "config", "uploadpack.allowAnySHA1InWant", "true")
        script = REPO / SCRIPT_PATH
        if script.is_file():
            (self.source / SCRIPT_PATH).parent.mkdir(parents=True)
            shutil.copyfile(script, self.source / SCRIPT_PATH)

    def publish(self, text: str, hours_ago: float) -> str:
        """Commits `text` as the block of main, `hours_ago`, and returns the commit."""
        (self.source / BLOCK_PATH).write_text(block(text), encoding="utf-8")
        return self.commit(hours_ago)

    def commit(self, hours_ago: float) -> str:
        git(self.source, "add", "-A")
        git(self.source, "commit", "-q", "-m", "fixture", at=self.now - hours_ago * HOUR)
        return git(self.source, "rev-parse", "HEAD")

    def check(self, agents: str, source_path: str = "", history: str | None = None, served: str | None = None,
              failures: int = 0) -> subprocess.CompletedProcess[str]:
        """Runs the step on a caller whose AGENTS.md is `agents`; the first `failures` clones fail."""
        script, _ = check_script()
        work = self.base / "caller"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        (work / "AGENTS.md").write_bytes(agents.encode("utf-8"))
        main = self.base / "main-block.md"
        main.write_text((self.source / BLOCK_PATH).read_text(encoding="utf-8") if served is None else served, encoding="utf-8")
        if source_path:
            (work / source_path).parent.mkdir(parents=True)
            shutil.copyfile(main, work / source_path)
        self.git_log = self.base / "git.log"
        self.git_log.unlink(missing_ok=True)
        fakes = (
            'curl() { while [ $# -gt 0 ]; do if [ "$1" = -o ]; then cp "$MAIN_BLOCK" "$2"; fi; shift; done; }\n'
            "sleep() { :; }\n"
            "git() {\n"
            '  printf "%s\\n" "$*" >> "$GIT_LOG"\n'
            '  case " $* " in *" clone "*)\n'
            '    if [ "$(grep -c " clone " "$GIT_LOG")" -le "$FAILURES" ]; then echo "fatal: 503" >&2; return 128; fi;;\n'
            "  esac\n"
            '  command git "$@"\n'
            "}\n"
        )
        environment = {
            "PATH": os.environ["PATH"], "HOME": str(self.base), "TMPDIR": str(self.base), "MAIN_BLOCK": str(main),
            "GIT_LOG": str(self.git_log), "FAILURES": str(failures), "FILE": "AGENTS.md", "SOURCE": "main",
            "SOURCE_PATH": source_path, "HISTORY": history or self.source.as_uri(),
        }
        done = subprocess.run(["bash", "-c", fakes + script], cwd=work, env=environment, capture_output=True, timeout=60, check=False)
        return subprocess.CompletedProcess(done.args, done.returncode, done.stdout.decode("utf-8"), done.stderr.decode("utf-8"))

    def clones(self) -> int:
        return self.git_log.read_text(encoding="utf-8").count(" clone ") if self.git_log.exists() else 0

    def assert_warned(self, done: subprocess.CompletedProcess[str], commit: str, hours_left: int) -> None:
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        commands = runner_commands(done.stdout)
        self.assertEqual(len(commands), 1, done.stdout)
        self.assertTrue(commands[0].startswith("::warning file=AGENTS.md::"), commands[0])
        self.assertIn(commit, commands[0])
        found = re.search(r"(\d+) hours left", commands[0])
        self.assertIsNotNone(found, commands[0])
        # The test's own seconds may round the hours down by one.
        self.assertIn(int(found.group(1)), (hours_left, hours_left - 1), commands[0])

    def assert_refused(self, done: subprocess.CompletedProcess[str], *says: str) -> None:
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        commands = runner_commands(done.stdout)
        self.assertEqual(len(commands), 1, done.stdout)
        self.assertTrue(commands[0].startswith("::error file=AGENTS.md::"), commands[0])
        for phrase in says:
            self.assertIn(phrase, commands[0])


class GraceWindow(GraceCase):
    def test_AC1_a_version_replaced_less_than_72_hours_ago_passes_with_a_warning(self) -> None:
        """#264/AC-1: the warning names the commit that replaced it and the hours left."""
        self.publish("one", 400)
        replaced = self.publish("two", 10)
        (self.source / "README.md").write_text("a later commit that leaves the block\n", encoding="utf-8")
        self.commit(5)
        self.assert_warned(self.check("# AGENTS\n\n" + block("one") + "\nmore\n"), replaced, 62)

    def test_AC1_a_merge_counts_from_when_it_reached_main(self) -> None:
        """#264/AC-1: a commit written long ago on a branch replaces the block only when main takes it."""
        self.publish("one", 400)
        git(self.source, "switch", "-q", "-c", "topic")
        self.publish("two", 200)
        git(self.source, "switch", "-q", "main")
        git(self.source, "merge", "-q", "--no-ff", "-m", "merge", "topic", at=self.now - 10 * HOUR)
        self.assert_warned(self.check(block("one")), git(self.source, "rev-parse", "HEAD"), 62)

    def test_AC2_the_same_version_fails_after_72_hours(self) -> None:
        """#264/AC-2: the error says the window is over."""
        self.publish("one", 400)
        replaced = self.publish("two", 80)
        self.assert_refused(self.check(block("one")), "72-hour window", "is over", replaced)

    def test_AC2_the_window_closes_at_exactly_72_hours(self) -> None:
        """#264/AC-1, #264/AC-2: one second before 72 hours it passes, and at 72 hours it fails."""
        handbook_grace = importlib.import_module("handbook_grace")
        self.publish("one", 400)
        replaced = self.publish("two", 100)
        at = int(git(self.source, "log", "-1", "--format=%ct", replaced))
        carried = self.base / "actual.md"
        carried.write_text(block("one"), encoding="utf-8")
        for now, code, says in ((at + 72 * HOUR - 1, 0, "::warning "), (at + 72 * HOUR, 1, "::error ")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(handbook_grace.check(self.source, carried, "AGENTS.md", now), code, out.getvalue())
            self.assertTrue(out.getvalue().startswith(says), out.getvalue())

    def test_AC3_a_block_that_was_never_the_source_fails_at_once(self) -> None:
        """#264/AC-3: with the message of before the window."""
        self.publish("one", 400)
        self.publish("two", 10)
        self.assert_refused(self.check(block("one, edited")), STALE)

    def test_AC3_a_file_without_a_block_fails_at_once(self) -> None:
        """#264/AC-3: and the history is not read."""
        self.publish("one", 400)
        self.publish("two", 10)
        self.assert_refused(self.check("# AGENTS\n"), "AGENTS.md has no handbook block.")
        self.assertEqual(self.clones(), 0)

    def test_AC4_two_changes_inside_72_hours_do_not_shorten_the_window(self) -> None:
        """#264/AC-4: each version counts from the moment it was replaced."""
        self.publish("one", 400)
        first = self.publish("two", 60)
        second = self.publish("three", 10)
        self.assert_warned(self.check(block("one")), first, 12)
        self.assert_warned(self.check(block("two")), second, 62)

    def test_AC4_a_later_change_does_not_reopen_an_expired_window(self) -> None:
        """#264/AC-4"""
        self.publish("one", 400)
        first = self.publish("two", 80)
        self.publish("three", 10)
        self.assert_refused(self.check(block("one")), "is over", first)

    def test_AC4_a_version_that_came_back_counts_from_its_last_replacement(self) -> None:
        """#264/AC-4"""
        self.publish("one", 400)
        self.publish("two", 300)
        self.publish("one", 200)
        last = self.publish("three", 10)
        self.assert_warned(self.check(block("one")), last, 62)

    def test_a_version_that_came_back_is_the_current_one(self) -> None:
        """#264/AC-4: main decides, even while the download still serves the version before it."""
        self.publish("one", 400)
        self.publish("two", 300)
        self.publish("one", 1)
        done = self.check(block("one"), served=block("two"))
        self.assertEqual((done.returncode, runner_commands(done.stdout)), (0, []), done.stdout + done.stderr)

    def test_AC6_with_source_path_the_comparison_is_exact(self) -> None:
        """#264/AC-6: a version inside the window fails here, and the history is not read."""
        self.publish("one", 400)
        self.publish("two", 10)
        self.assert_refused(self.check(block("one"), source_path=BLOCK_PATH), STALE)
        self.assertEqual(self.clones(), 0)


class History(GraceCase):
    def setUp(self) -> None:
        super().setUp()
        self.publish("one", 400)
        self.replaced = self.publish("two", 10)

    def test_a_current_block_passes_without_the_history(self) -> None:
        """#264/AC-5: a repository that is up to date runs what it ran before the window."""
        done = self.check(block("two"), history="file:///nowhere")
        self.assertEqual((done.returncode, runner_commands(done.stdout)), (0, []), done.stdout + done.stderr)
        self.assertEqual(self.clones(), 0)

    def test_an_unreadable_history_does_not_pass_a_stale_block(self) -> None:
        """#264/AC-3: and the error says the history was not read."""
        self.assert_refused(self.check(block("one"), failures=99), "history", "could not be read")
        self.assertEqual(self.clones(), 5)

    def test_a_transient_failure_is_tried_again(self) -> None:
        """#264/AC-1"""
        self.assert_warned(self.check(block("one"), failures=2), self.replaced, 62)
        self.assertEqual(self.clones(), 3)

    def test_a_history_without_the_block_does_not_pass(self) -> None:
        """#264/AC-3"""
        handbook_grace = importlib.import_module("handbook_grace")
        empty = self.base / "empty"
        empty.mkdir()
        git(empty, "init", "-q", "-b", "main")
        git(empty, "commit", "-q", "--allow-empty", "-m", "a main that never held the block")
        carried = self.base / "actual.md"
        carried.write_text(block("one"), encoding="utf-8")
        for repository in (empty, self.base / "missing"):
            out = io.StringIO()
            with self.subTest(repository=repository.name), contextlib.redirect_stdout(out):
                self.assertEqual(handbook_grace.check(repository, carried, "AGENTS.md", self.now), 1)
            self.assertIn("could not be read", out.getvalue())

    def test_the_text_of_the_caller_is_never_a_command(self) -> None:
        """#264/AC-3: neither the shell nor the runner obeys a line of AGENTS.md, a bare carriage return included."""
        planted = "$(touch planted)\n`touch planted`\n::warning::planted\nx\r::notice::planted\n##[error]planted"
        for source_path in ("", BLOCK_PATH):
            with self.subTest(source_path=source_path):
                self.assert_refused(self.check(block(planted), source_path=source_path), STALE)
                self.assertFalse((self.base / "caller" / "planted").exists())


class Contract(unittest.TestCase):
    def setUp(self) -> None:
        self.text = (WORKFLOWS / "handbook-check.yml").read_text(encoding="utf-8")

    def test_AC5_the_callers_change_nothing(self) -> None:
        """#264/AC-5: the same permission, inputs and call, and no credential for the history."""
        body = self.text.split("\non:\n", 1)[1]
        self.assertEqual(re.findall(r"^ *permissions:\n((?: +[a-z-]+: \w+\n)+)", body, re.M), ["  contents: read\n"])
        self.assertEqual(re.findall(r"^      (\w+):$", body.split("\npermissions:", 1)[0], re.M), ["file", "source_path"])
        self.assertNotRegex(body, r"secrets\.|github\.token|GITHUB_TOKEN")
        self.assertIn("persist-credentials: false", body)
        _, env = check_script()
        self.assertEqual(env.get("HISTORY"), "https://github.com/barte-ai-services/.github.git")
        handbook = job((REPO / "workflow-templates" / "ci.yml").read_text(encoding="utf-8"), "handbook")
        self.assertRegex(handbook, r"permissions:\n\s+contents: read\n")
        self.assertNotIn("with:", handbook)

    def test_the_ci_runs_these_tests(self) -> None:
        """#264/AC-1"""
        text = (WORKFLOWS / "scripts-test.yml").read_text(encoding="utf-8")
        self.assertIn("-p 'handbook_*test.py'", job(text, "handbook-block"))
        for path in (".github/scripts/**", ".github/workflows/handbook-check.yml", "workflow-templates/ci.yml"):
            self.assertIn(f'      - "{path}"\n', text)


if __name__ == "__main__":
    unittest.main()
