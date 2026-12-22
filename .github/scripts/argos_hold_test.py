"""The Argos reusable turns auto-merge off only with a published opinion (#100, plan #102).

The step held the PR with argos:hold until #116 made it a person's label; its condition is the same. When the Argos step fails or is skipped, or the opinion is not
published, the step does not run, and the job fails so that it can be re-run. Reads the steps
of .github/workflows/argos.yml as text and runs the script against a fake `gh`, standard
library only. Needs bash and jq on the PATH.

    python3 -m unittest discover -s .github/scripts -p argos_hold_test.py -v
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from test_argos_release import TEXT, Run, condition, step

HOLD = "- name: Turns auto-merge off when the Argos does not release the pull request"
PUBLISH = "- name: o parecer, no PR"
ARGOS = "- name: o Argos lê o PR"
INHERIT = "- name: o parecer herdado, quando o head só mescla a base"


def block(marker: str) -> str:
    """The whole step whose header contains the marker, up to the next step."""
    at = TEXT[TEXT.index(marker) :]
    end = at.find("\n      - name:", 1)
    return at if end == -1 else at[:end]


def evaluate(cond: str, outcomes: dict[str, str], inherited: str = "") -> bool:
    """The `if:` as GitHub reads it: an expression with no status function gets an implicit success().

    Knows only the pieces the hold condition is made of, and fails loudly on any other.
    """
    if "always()" in cond or "failure()" in cond or "cancelled()" in cond:
        raise AssertionError("the hold must not run on a failed job: " + cond)
    previous_ok = all(v in ("success", "skipped") for v in outcomes.values())
    result = previous_ok
    for part in cond.split("&&"):
        part = part.strip()
        if part == "success()":
            continue
        if part.startswith("steps.") and ".outcome ==" in part:
            name = part.split(".")[1]
            wanted = part.split("==")[1].strip().strip("'")
            result = result and outcomes.get(name) == wanted
        elif part == "steps.inherit.outputs.inherited != 'true'":
            result = result and inherited != "true"
        else:
            raise AssertionError("unknown piece of the condition: " + part)
    return result


class NoOpinionNoHold(unittest.TestCase):
    def setUp(self) -> None:
        self.cond = condition(HOLD)

    def runs(self, **outcomes: str) -> bool:
        base = {"argos": "success", "publish": "success"}
        return evaluate(self.cond, {**base, **outcomes})

    def test_the_hold_does_not_run_when_the_argos_step_fails(self) -> None:
        """#100/AC-1: quota, model error, invalid output, no token: the step exits 1."""
        self.assertFalse(self.runs(argos="failure", publish="skipped"))

    def test_the_hold_does_not_run_when_the_argos_step_is_skipped(self) -> None:
        """#100/AC-1: a step before it (skill packs, the diff file) failed."""
        self.assertFalse(self.runs(argos="skipped", publish="skipped", packs_collect="failure"))
        self.assertFalse(self.runs(argos="skipped", publish="skipped"))

    def test_the_hold_does_not_run_when_the_opinion_is_not_published(self) -> None:
        """#100/AC-2: the step that publishes the opinion fails."""
        self.assertFalse(self.runs(publish="failure"))
        self.assertFalse(self.runs(publish="skipped"))

    def test_the_hold_runs_with_a_published_opinion(self) -> None:
        """#100/AC-3: the condition lets a published opinion through."""
        self.assertTrue(self.runs())

    def test_an_inherited_opinion_leaves_auto_merge_alone(self) -> None:
        """#100/AC-3: an inherited opinion leaves auto-merge as it is."""
        self.assertFalse(evaluate(self.cond, {"argos": "success", "publish": "success"}, "true"))

    def test_a_run_without_opinion_changes_nothing(self) -> None:
        """#100/AC-5: with no opinion the step is skipped, and its script stops before it reads anything."""
        for outcomes in ({"argos": "failure", "publish": "skipped"}, {"argos": "skipped", "publish": "skipped"}):
            self.assertFalse(evaluate(self.cond, outcomes))
        self.assertIn("exit 1", step(HOLD).split("approve")[0])

    def test_the_condition_does_not_run_on_a_cancelled_job(self) -> None:
        """#100/AC-1: a cancelled job has a cancelled step, which is neither success nor skipped."""
        self.assertFalse(self.runs(argos="cancelled", publish="skipped"))

    def test_the_condition_names_the_argos_and_the_publish_steps(self) -> None:
        """#100/AC-1 #100/AC-2"""
        self.assertIn("steps.argos.outcome == 'success'", self.cond)
        self.assertIn("steps.publish.outcome == 'success'", self.cond)
        self.assertNotIn("always()", self.cond)
        self.assertNotIn("steps.argos.conclusion", self.cond)

    def test_the_publish_step_has_the_id_the_hold_reads(self) -> None:
        """#100/AC-2"""
        self.assertIn("id: publish\n", block(PUBLISH))

    def test_the_publish_step_comes_after_the_argos_step_and_before_the_hold(self) -> None:
        """#100/AC-2 #100/AC-6"""
        self.assertLess(TEXT.index(ARGOS), TEXT.index(PUBLISH))
        self.assertLess(TEXT.index(PUBLISH), TEXT.index(HOLD))

    def test_the_header_no_longer_says_that_a_run_without_opinion_holds(self) -> None:
        """#100/AC-1"""
        self.assertNotIn("o Argos que não rodou", TEXT)
        self.assertNotIn("o Argos que não rodou", block(HOLD))


class HoldScript(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.run_step = Run(Path(self.tmp.name))
        self.script = step(HOLD)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def hold(self, verdict: str, blocking: str, **env: str) -> subprocess.CompletedProcess[str]:
        return self.run_step(
            self.script, GH_TOKEN="app", VERDICT=verdict, BLOCKING=blocking, FIXED="false",
            DECISION="auto_merge: risco=low", AUTOMERGE="true", **env,
        )

    def test_a_published_opinion_that_does_not_release_turns_auto_merge_off_and_leaves_the_label(self) -> None:
        """#100/AC-3 #100/AC-7 #116/AC-3: with a blocker, with request_changes, with comment."""
        for verdict, blocking in (("approve", "1"), ("request_changes", "1"), ("comment", "0")):
            with self.subTest(verdict=verdict, blocking=blocking):
                self.run_step.log.write_text("")
                done = self.hold(verdict, blocking)
                self.assertEqual(done.returncode, 0, done.stderr)
                calls = self.run_step.calls()
                self.assertTrue(any("--disable-auto" in c for c in calls))
                self.assertFalse(any("label" in c for c in calls))

    def test_an_approve_with_no_blocker_leaves_the_label(self) -> None:
        """#116/AC-3: infra#665, where the approve took off a hold someone else had put."""
        done = self.hold("approve", "0")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.run_step.calls(), [])

    def test_an_approve_the_decisor_did_not_release_leaves_auto_merge_on(self) -> None:
        """#116/AC-1"""
        done = self.run_step(
            self.script, GH_TOKEN="app", VERDICT="approve", BLOCKING="0", FIXED="false",
            DECISION="hold_for_human: risco=medium", AUTOMERGE="true",
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.run_step.calls(), [])

    def test_an_empty_verdict_adds_no_label_and_fails(self) -> None:
        """#100/AC-4 #100/AC-5: the script, called with no VERDICT, touches neither label nor auto-merge."""
        for blocking in ("", "0", "1"):
            with self.subTest(blocking=blocking):
                self.run_step.log.write_text("")
                done = self.hold("", blocking)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("::error::", done.stdout + done.stderr)
                calls = self.run_step.calls()
                self.assertFalse(any("--add-label" in c or "--remove-label" in c for c in calls))
                self.assertFalse(any("--disable-auto" in c for c in calls))
                self.assertFalse(any(c.startswith("gh label create") for c in calls))


class ReRun(unittest.TestCase):
    def test_a_run_without_opinion_posts_no_comment_for_the_next_run_to_inherit(self) -> None:
        """#100/AC-6: only the publish step writes the opinion comment, and it runs after the Argos step."""
        for marker in (ARGOS, INHERIT, HOLD):
            self.assertNotIn("gh pr comment", block(marker))
            self.assertNotIn("-X PATCH", block(marker))
        publish = block(PUBLISH)
        self.assertIn("gh pr comment", publish)
        self.assertLess(TEXT.index(ARGOS), TEXT.index(PUBLISH))

    def test_the_publish_step_does_not_run_after_a_failed_argos_step(self) -> None:
        """#100/AC-6: the failed run posts no comment, so the re-run inherits nothing."""
        line = [l.strip() for l in block(PUBLISH).splitlines() if l.strip().startswith("if:")][0]
        cond = line.removeprefix("if:").strip()
        self.assertFalse(evaluate(cond, {"argos": "failure"}))
        self.assertFalse(evaluate(cond, {"argos": "skipped", "packs_collect": "failure"}))
        self.assertTrue(evaluate(cond, {"argos": "success"}))

    def test_the_inherit_step_reads_the_comment_and_runs_before_the_argos_step(self) -> None:
        """#100/AC-6: with no comment from the failed run, inherit finds nothing and the review is a new one."""
        self.assertLess(TEXT.index(INHERIT), TEXT.index(ARGOS))
        self.assertIn("<!-- ahrena-review -->", block(INHERIT))
        self.assertIn("inherited=false", block(INHERIT))


if __name__ == "__main__":
    unittest.main()
