"""The Argos reviews only a pull request that merges into main without a conflict.

Runs the `ci` step of .github/workflows/argos.yml against the fake `gh` of test_argos_waits_for_ci.py, which also
answers the pull request with a fixture, reads what argos.yml does with the step's answer, and decides argos/verdict
on a conflicted head.

    python3 -m pytest .github/scripts -q -k argos
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import argos_verdict
from argos_hold_test import evaluate
from argos_verdict_test import APPROVED, pr, unlabeled
from argos_verdict_test import HEAD as VERDICT_HEAD
from test_argos_hardening import TEXT
import test_argos_waits_for_ci as waits
from test_argos_waits_for_ci import GATE, JOBS, ci_run, job, step_block, step_condition

CONFLICT = "merge conflict with main"


class TheStepAsksWhetherThePullRequestMerges(unittest.TestCase):
    """#220/AC-1, AC-3, AC-4: the `ci` step reads `mergeable` and says whether the Argos may review."""

    # The harness of #62 and #183, imported as a module so its tests are not collected here a second time.
    setUp = waits.WaitsForTheCi.setUp
    tearDown = waits.WaitsForTheCi.tearDown
    runs = waits.WaitsForTheCi.runs
    run_step = waits.WaitsForTheCi.run_step
    outputs = waits.WaitsForTheCi.outputs
    checks = waits.WaitsForTheCi.checks

    def pulls(self, *sequence: Any) -> None:
        """The pull request's `mergeable`, one answer per call; the last one repeats."""
        for old in [*self.fixtures.glob("pull.*.json"), self.fixtures / "pull-count"]:
            old.unlink(missing_ok=True)
        for index, mergeable in enumerate(sequence):
            (self.fixtures / f"pull.{index}.json").write_text(json.dumps({"number": 7, "mergeable": mergeable}))

    def asked(self) -> int:
        return sum("/pulls/" in line for line in (self.fixtures / "calls").read_text().splitlines())

    def green(self) -> None:
        self.runs([ci_run(7, "completed", "success", "2026-11-29T10:00:10Z")])

    def test_a_conflicted_pull_request_is_not_reviewed(self) -> None:
        """#220/AC-1"""
        self.green()
        self.pulls(False)
        done = self.run_step()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual(self.outputs()["review"], "false")
        self.assertEqual(self.outputs()["conflict"], "true")
        self.assertIn(CONFLICT, done.stdout)

    def test_the_conflict_wins_over_any_other_answer_of_the_step(self) -> None:
        """#220/AC-1: a red ci, a ci that does not finish, no ci to read: a conflicted head is not reviewed."""
        cases = (
            ({}, [ci_run(7, "completed", "failure", "2026-11-29T10:00:10Z")]),
            ({"WAIT_SECONDS": "0"}, [ci_run(7, "in_progress", None, "2026-11-29T10:00:10Z")]),
            ({"START_SECONDS": "0"}, []),
        )
        for env, workflow_runs in cases:
            with self.subTest(env=env):
                (self.fixtures / "count").unlink(missing_ok=True)
                self.runs(workflow_runs)
                self.pulls(False)
                done = self.run_step(**env)
                self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
                self.assertEqual((self.outputs()["review"], self.outputs()["conflict"]), ("false", "true"))
        with self.subTest(runs="truncated"):
            # A page of fork runs that may hide this repository's: the ci's wait, and the conflict still wins.
            (self.fixtures / "count").unlink(missing_ok=True)
            forks = [
                ci_run(100 + n, "completed", "success", f"2026-11-29T10:01:{n:02d}Z", repo="fork/r") for n in range(50)
            ]
            (self.fixtures / "runs.0.json").write_text(json.dumps({"total_count": 51, "workflow_runs": forks}))
            self.pulls(False)
            done = self.run_step()
            self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
            self.assertEqual((self.outputs()["review"], self.outputs()["conflict"]), ("false", "true"))
        with self.subTest(actions="denied"):
            (self.fixtures / "error").write_text("gh: Resource not accessible by integration (HTTP 403)")
            done = self.run_step()
            self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
            self.assertEqual((self.outputs()["review"], self.outputs()["conflict"]), ("false", "true"))

    def test_a_null_mergeable_is_asked_again_until_it_is_known(self) -> None:
        """#220/AC-3"""
        self.green()
        self.pulls(None, None, True)
        done = self.run_step()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual(self.outputs()["review"], "true")
        self.assertNotIn("conflict", self.outputs())
        self.assertEqual(self.asked(), 3)

    def test_a_mergeable_still_null_at_the_end_is_not_read_as_clean(self) -> None:
        """#220/AC-3: the step asks a bounded number of times, and an unknown answer is not ready."""
        self.green()
        self.pulls(None)
        done = self.run_step(MERGEABLE_TRIES="4")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual((self.outputs()["review"], self.outputs()["conflict"]), ("false", "true"))
        self.assertEqual(self.asked(), 4)
        self.assertIn(CONFLICT, done.stdout)

    def test_a_pull_request_the_api_does_not_answer_is_not_read_as_clean(self) -> None:
        """#220/AC-3"""
        self.green()
        (self.fixtures / "pull-error").write_text("gh: Server Error (HTTP 502)")
        done = self.run_step(MERGEABLE_TRIES="2")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual((self.outputs()["review"], self.outputs()["conflict"]), ("false", "true"))
        self.assertEqual(self.asked(), 2)

    def test_the_wait_for_mergeable_is_bounded_in_the_workflow(self) -> None:
        """#220/AC-3: a few seconds at most, with a pause between asks and none after the last."""
        step = step_block("- name: o ci do head, antes da review")
        tries = int(step.split("MERGEABLE_TRIES: '")[1].split("'")[0])
        pause = int(step.split("MERGEABLE_SECONDS: '")[1].split("'")[0])
        self.assertGreaterEqual(tries, 2)
        self.assertLessEqual((tries - 1) * pause, 30)
        self.assertIn('sleep "$MERGEABLE_SECONDS"', step)

    def test_a_clean_pull_request_with_a_green_ci_is_reviewed_as_before(self) -> None:
        """#220/AC-4"""
        (self.fixtures / "jobs.json").write_text(json.dumps({"jobs": [JOBS[0]]}))
        self.green()
        self.pulls(True)
        done = self.run_step()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual(self.outputs()["review"], "true")
        self.assertNotIn("conflict", self.outputs())
        self.assertEqual(self.checks(), [{"name": "lint", "conclusion": "success", "url": JOBS[0]["html_url"]}])
        self.assertEqual(self.asked(), 1)

    def test_the_pull_request_number_reaches_the_step_by_env(self) -> None:
        """#220/AC-1: the path is built from env, and no PR text is expanded into the script."""
        step = step_block("- name: o ci do head, antes da review")
        self.assertIn('"repos/$REPO/pulls/$PR"', step)
        run = step[step.index("run: |") :]
        self.assertNotIn("${{", run)


class TheWorkflowSkipsTheReviewOnAConflict(unittest.TestCase):
    """#220/AC-1 and AC-2: what argos.yml does with the step's `conflict`."""

    def test_the_model_step_and_the_opinion_wait_for_the_step(self) -> None:
        """#220/AC-1: `review=false` skips the model, and without it no opinion is published."""
        self.assertEqual(step_condition("- name: o Argos lê o PR"), GATE)
        self.assertFalse(evaluate(step_condition("- name: o parecer, no PR"), {"ci": "success", "argos": "skipped"}))

    def test_the_review_job_tells_the_verdict_about_the_conflict(self) -> None:
        """#220/AC-2"""
        self.assertIn("      merge-conflict: ${{ steps.ci.outputs.conflict == 'true' }}\n", job("review"))
        self.assertIn("          MERGE_CONFLICT: ${{ needs.review.outputs.merge-conflict }}\n", job("verdict"))

    def test_the_merge_job_does_not_run_on_a_pending_verdict(self) -> None:
        """#220/AC-2: a pending verdict, and the skipped model gives no approve."""
        merge = job("merge")
        self.assertIn("needs.verdict.outputs.pending != 'true'", merge)
        self.assertIn("needs.review.outputs.verdict == 'approve'", merge)

    def test_the_summary_names_the_conflict(self) -> None:
        """#220/AC-2"""
        summary = step_block("- name: o resumo")
        self.assertIn("CI_CONFLICT: ${{ steps.ci.outputs.conflict }}", summary)
        self.assertIn("conflito de merge com a main", summary)

    def test_the_second_review_is_not_touched(self) -> None:
        """#220/AC-2: the `second` job reads no conflict (#182 owns it)."""
        self.assertNotIn("conflict", job("second"))

    def test_the_header_says_a_conflicted_head_is_not_reviewed(self) -> None:
        """#220/AC-1"""
        header = TEXT[: TEXT.index("\non:")]
        self.assertIn("reviews only a pull request that merges into main without a conflict", header)
        self.assertIn(CONFLICT, header)


class TheVerdictWaitsForNoConflict(unittest.TestCase):
    """#220/AC-2 and AC-5: argos/verdict on a conflicted head."""

    def test_the_verdict_is_pending_and_names_the_conflict(self) -> None:
        """#220/AC-2"""
        verdict = argos_verdict.decide(pr(merge_conflict=True, waits_for_ci=True))
        self.assertEqual((verdict.pending, verdict.passed), (True, False))
        self.assertIn(CONFLICT, verdict.reason)

    def test_a_verdict_reached_on_a_conflicted_head_rejects_and_names_the_conflict(self) -> None:
        """#220/AC-5: an approve of this head, of a commit it only merges the base into, or an admin's lift."""
        for conflicted in (
            pr(merge_conflict=True),
            pr(merge_conflict=True, review=APPROVED),
            pr(merge_conflict=True, same_diff=True),
            pr(merge_conflict=True, review=None, hold_event=unlabeled()),
        ):
            verdict = argos_verdict.decide(conflicted)
            self.assertFalse(verdict.passed)
            self.assertIn(CONFLICT, verdict.reason)

    def test_without_a_conflict_the_verdict_is_as_before(self) -> None:
        """#220/AC-4"""
        self.assertTrue(argos_verdict.decide(pr()).passed)

    def test_the_pull_request_s_own_mergeable_false_is_a_conflict(self) -> None:
        """#220/AC-5: a head the review did not gate (a caller that passes `checks`, a label event, an inherited
        opinion, a base that moved after the review): load reads `mergeable: false` from the pull request."""
        for mergeable, conflicted in ((False, True), (True, False), (None, False)):
            with self.subTest(mergeable=mergeable):
                self.assertEqual(argos_verdict.conflicted({"mergeable": mergeable}), conflicted)
        self.assertFalse(argos_verdict.conflicted({}))

    def test_the_script_reads_the_conflict_from_its_environment(self) -> None:
        """#220/AC-2"""
        env = {
            "REPO": "o/r",
            "PR": "7",
            "BASE": "0" * 40,
            "HEAD": VERDICT_HEAD,
            "ARGOS_RESULT": "success",
            "SECOND_RESULT": "skipped",
        }
        for value, conflict in (("true", True), ("false", False), (None, False)):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                out, reason = Path(tmp) / "out", Path(tmp) / "reason"
                more = {"GITHUB_OUTPUT": str(out), "VERDICT_REASON_FILE": str(reason)}
                more |= {} if value is None else {"MERGE_CONFLICT": value}
                seen: list[argos_verdict.Run] = []

                def load(repo: str, number: str, run: argos_verdict.Run) -> argos_verdict.PullRequest:
                    seen.append(run)
                    return pr(merge_conflict=run.merge_conflict)

                with mock.patch.dict(os.environ, env | more, clear=True), mock.patch("argos_verdict.load", load):
                    self.assertEqual(argos_verdict.main(), 0)
                self.assertEqual(seen[0].merge_conflict, conflict)
                self.assertEqual(CONFLICT in reason.read_text(), conflict)
                self.assertEqual("pending=true" in (out.read_text() if out.exists() else ""), conflict)


if __name__ == "__main__":
    unittest.main()
