"""The Argos reusable releases the merge on an approve with 0 blockers; the follow-ups are test_argos_follow_ups.py's.

Runs the step that turns auto-merge off of .github/workflows/argos.yml, read as text with the
standard library only, against a fake `gh` defined as a shell function, which logs each call with
the token it ran under. Needs bash and jq on the PATH, as the runner has them.

    python3 -m unittest discover -s .github/scripts -v
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "argos.yml"
TEXT = WORKFLOW.read_text(encoding="utf-8")


def step(marker: str) -> str:
    """The run script of the step whose header contains the marker."""
    at = TEXT[TEXT.index(marker) :]
    block = at[at.index("        run: |\n") + len("        run: |\n") :]
    lines = []
    for line in block.splitlines():
        if line and not line.startswith(" " * 10):
            break
        lines.append(line[10:])
    return "\n".join(lines) + "\n"


def condition(marker: str) -> str:
    """The `if:` of the step whose header contains the marker, on one line."""
    at = TEXT[TEXT.index(marker) :]
    block = at[at.index("        if: >-\n") + len("        if: >-\n") :]
    lines = []
    for line in block.splitlines():
        if not line.startswith(" " * 10):
            break
        lines.append(line.strip())
    return " ".join(lines)


# The fake gh: answers by the call, and fails the calls the scenario says the token cannot make.
FAKE_GH = r"""
gh() {
  echo "gh $* [token=${GH_TOKEN:-}]" >> "$LOG"
  case "$*" in
    "pr view"*"--json labels"*) echo "enhancement,ci";;
    "pr view"*"--json autoMergeRequest"*) echo "${AUTOMERGE:-false}";;
    "api --paginate repos/o/r/issues"*)
      # A token without Issues read lists pull requests only: nothing, and success.
      [ "${GH_TOKEN:-}" = "${BLIND:-none}" ] && return 0
      [ -n "${KNOWN:-}" ] && printf '7\t%s\n' "$KNOWN";;
    "api repos/o/r/issues -f"*)
      # A failed gh api writes its error body to stdout, as the real one does.
      case " ${DENY_CREATE:-} " in
        *" ${GH_TOKEN:-} "*) echo '{"message":"Resource not accessible by integration","status":"403"}'; return 1;;
      esac
      echo 42;;
    *) ;;
  esac
  return 0
}
"""


class Run:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.log = root / "log"
        self.log.touch()

    def __call__(self, script: str, **env: str) -> subprocess.CompletedProcess[str]:
        path = self.root / "step.sh"
        path.write_text(FAKE_GH + script)
        base = {
            "PATH": os.environ["PATH"],
            "LOG": str(self.log),
            "RUNNER_TEMP": str(self.root),
            "GITHUB_OUTPUT": str(self.root / "output"),
            "GITHUB_STEP_SUMMARY": str(self.root / "summary"),
            "PR": "5",
            "HEAD": "a" * 40,
            "REPO": "o/r",
            "PR_URL": "https://github.com/o/r/pull/5",
            "PR_CREATED": "2026-11-01T00:00:00Z",
        }
        return subprocess.run(
            ["bash", "-e", str(path)], env={**base, **env}, capture_output=True, text=True
        )

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()


class Hold(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.run_step = Run(Path(self.tmp.name))
        self.script = step("- name: Turns auto-merge off when the Argos does not release the pull request")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_an_approve_with_no_blocker_changes_nothing_whatever_the_decisor(self) -> None:
        """#45/AC-1 #116/AC-3"""
        self.run_step(
            self.script, GH_TOKEN="app", VERDICT="approve", BLOCKING="0", FIXED="false",
            DECISION="hold_for_human: risco=medium, auto_merge=0.16",
        )
        self.assertEqual(self.run_step.calls(), [])

    def test_anything_else_turns_auto_merge_off(self) -> None:
        """#45/AC-5: a published opinion; no opinion (an empty verdict) is in argos_hold_test.py, #100/AC-4."""
        for verdict, blocking in (("request_changes", "1"), ("approve", "1"), ("comment", "0")):
            with self.subTest(verdict=verdict, blocking=blocking):
                self.run_step.log.write_text("")
                self.run_step(
                    self.script, GH_TOKEN="app", VERDICT=verdict, BLOCKING=blocking, FIXED="false",
                    DECISION="auto_merge: risco=low", AUTOMERGE="true",
                )
                self.assertTrue(any("--disable-auto" in c for c in self.run_step.calls()))

    def test_auto_merge_is_turned_off_with_the_apps_token(self) -> None:
        """#45/AC-6"""
        at = TEXT[TEXT.index("- name: Turns auto-merge off when the Argos does not release the pull request") :]
        self.assertIn("GH_TOKEN: ${{ steps.app.outputs.token || github.token }}", at[: at.index("run: |")])

    def test_an_erodos_fix_leaves_the_decision_to_the_next_review(self) -> None:
        """#45/AC-7"""
        self.run_step(self.script, GH_TOKEN="app", VERDICT="approve", BLOCKING="0", FIXED="true", DECISION="fixed: rodada 1")
        self.assertEqual(self.run_step.calls(), [])


class Push(unittest.TestCase):
    def test_the_erodos_pushes_with_the_apps_token_only(self) -> None:
        """#45/AC-7"""
        self.assertIn("ARGOS_PUSH_TOKEN: ${{ steps.push.outputs.token }}", TEXT)
        self.assertIn("ARGOS_FIX: ${{ inputs.fix && steps.push.outputs.token != '' }}", TEXT)
        push = TEXT[TEXT.index("        id: push\n") :]
        push = push[: push.index("\n\n")]
        self.assertIn("permission-contents: write", push)
        self.assertIn("repositories: ${{ github.event.repository.name }}", push)


if __name__ == "__main__":
    unittest.main()
