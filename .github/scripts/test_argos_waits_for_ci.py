"""The Argos reviews a finished ci and takes its jobs to the Decisor (barte-ai-services/.github#62), and reviews
only when that ci ended green (barte-ai-services/.github#183).

Runs the `ci` step of .github/workflows/argos.yml with bash and jq against a fake `gh` that answers the Actions
API from fixtures, and reads what the file says about the step.

    python3 -m unittest discover -s .github/scripts -v
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import argos_verdict
from argos_hold_test import evaluate
from argos_verdict_test import APPROVED, pr, unlabeled
from argos_verdict_test import HEAD as VERDICT_HEAD
from test_argos_hardening import TEXT, step_script
from test_argos_release import condition

HEAD = "b" * 40
JOBS = [
    {"name": "lint", "conclusion": "success", "html_url": "https://github.com/o/r/actions/runs/7/job/1"},
    {"name": "test", "conclusion": "failure", "html_url": "https://github.com/o/r/actions/runs/7/job/2"},
]

# Answers `gh api <path> --jq <filter>` from the fixture the path names, the way gh applies --jq. The runs fixture
# is a sequence: each call reads the next file, and the last one repeats. A file `error` makes every call fail with
# its text on stderr, as gh does on an HTTP error.
FAKE_GH = """#!/bin/bash
path="$2"; filter="${4:-.}"
echo "$path" >> "$FIXTURES/calls"
if [ -f "$FIXTURES/error" ]; then cat "$FIXTURES/error" >&2; exit 1; fi
case "$path" in
  */jobs*) if [ -f "$FIXTURES/jobs-error" ]; then echo "gh: Server Error (HTTP 502)" >&2; exit 1; fi ;;
esac
case "$path" in
  */actions/workflows/ci.yml/runs*)
    n=$(cat "$FIXTURES/count" 2>/dev/null || echo 0)
    file="$FIXTURES/runs.$n.json"
    if [ -f "$file" ]; then echo $((n + 1)) > "$FIXTURES/count"; else file="$FIXTURES/runs.$((n - 1)).json"; fi
    ;;
  */actions/runs/*/jobs*) file="$FIXTURES/jobs.json" ;;
  *) echo "unexpected path $path" >&2; exit 1 ;;
esac
jq "$filter" "$file"
"""


def ci_run(
    run_id: int, status: str, conclusion: str | None, created: str, repo: str = "o/r"
) -> dict[str, object]:
    return {
        "id": run_id,
        "status": status,
        "conclusion": conclusion,
        "created_at": created,
        "head_repository": {"full_name": repo},
    }


class WaitsForTheCi(unittest.TestCase):
    """#62/AC-1 to AC-3: the step waits for the head's newest ci run and hands its jobs to the Argos."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.fixtures = root / "fixtures"
        self.fixtures.mkdir()
        bin_dir = root / "bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text(FAKE_GH)
        (bin_dir / "gh").chmod(0o755)
        (self.fixtures / "jobs.json").write_text(json.dumps({"jobs": JOBS}))
        self.output = root / "output"
        self.env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "FIXTURES": str(self.fixtures),
            "GITHUB_OUTPUT": str(self.output),
            "RUNNER_TEMP": str(root),
            "REPO": "o/r",
            "HEAD": HEAD,
            "CI_WORKFLOW": "ci.yml",
            "ACTION": "synchronize",
            "EVENT_AT": "2026-11-29T10:00:00Z",
            "WAIT_SECONDS": "60",
            "START_SECONDS": "60",
            "POLL_SECONDS": "0",
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def runs(self, *sequence: list[dict[str, object]]) -> None:
        for index, workflow_runs in enumerate(sequence):
            (self.fixtures / f"runs.{index}.json").write_text(json.dumps({"workflow_runs": workflow_runs}))

    def run_step(self, **env: str) -> subprocess.CompletedProcess[str]:
        self.output.write_text("")
        return subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", step_script("ci")],
            check=False,
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=30,
        )

    def outputs(self) -> dict[str, str]:
        """Each `key=value` line the step wrote, once each (#183)."""
        lines = self.output.read_text().splitlines()
        written = dict(line.split("=", 1) for line in lines)
        self.assertEqual(len(written), len(lines), lines)
        return written

    def checks(self) -> list[dict[str, str]]:
        written = self.outputs()
        self.assertEqual(set(written) - {"review"}, {"checks"}, written)
        parsed: list[dict[str, str]] = json.loads(written["checks"])
        return parsed

    def test_it_waits_until_the_run_completes_and_hands_over_its_jobs(self) -> None:
        """#62/AC-1"""
        self.runs(
            [],
            [ci_run(7, "queued", None, "2026-11-29T10:00:10Z")],
            [ci_run(7, "completed", "failure", "2026-11-29T10:00:10Z")],
        )
        done = self.run_step()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        calls = (self.fixtures / "calls").read_text().splitlines()
        self.assertEqual(sum("/runs?" in call for call in calls), 3)
        self.assertIn(f"repos/o/r/actions/workflows/ci.yml/runs?head_sha={HEAD}&event=pull_request&per_page=50", calls)
        self.assertEqual(calls[-1], "repos/o/r/actions/runs/7/jobs?per_page=100")
        self.assertEqual(
            self.checks(), [{"name": j["name"], "conclusion": j["conclusion"], "url": j["html_url"]} for j in JOBS]
        )
        self.assertIn("run 7 of", done.stdout)

    def test_a_run_older_than_the_push_is_not_read(self) -> None:
        """#62/AC-2: the old completed run may be listed before the new one starts."""
        self.runs(
            [ci_run(6, "completed", "cancelled", "2026-11-29T09:00:00Z")],
            [
                ci_run(6, "completed", "cancelled", "2026-11-29T09:00:00Z"),
                ci_run(7, "completed", "success", "2026-11-29T10:00:30Z"),
            ],
        )
        done = self.run_step()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertIn("run 7 of", done.stdout)

    def test_a_run_of_a_fork_on_the_same_head_is_not_read(self) -> None:
        """#62/AC-1: a fork's PR can run the ci on the same SHA, later than the PR's own run."""
        self.runs(
            [
                ci_run(7, "completed", "failure", "2026-11-29T10:00:10Z"),
                ci_run(8, "completed", "success", "2026-11-29T10:00:20Z", repo="fork/r"),
            ]
        )
        done = self.run_step()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertIn("run 7 of", done.stdout)

    def test_a_job_name_is_cut_and_has_no_control_character(self) -> None:
        """#62/AC-1: the head's ci.yml names its jobs, and the name reaches a model."""
        name = "line\nchecks=forged\u0007" + "x" * 200
        (self.fixtures / "jobs.json").write_text(
            json.dumps({"jobs": [{"name": name, "conclusion": "success", "html_url": "u"}]})
        )
        self.runs([ci_run(7, "completed", "success", "2026-11-29T10:00:10Z")])
        done = self.run_step()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        [job] = self.checks()
        self.assertEqual(job["name"], ("linechecks=forged" + "x" * 200)[:100])

    def test_ready_for_review_reads_the_last_run(self) -> None:
        """#62/AC-2: marking a draft ready starts no run, so the head's last one counts."""
        self.runs([ci_run(6, "completed", "success", "2026-11-29T09:00:00Z")])
        done = self.run_step(ACTION="ready_for_review")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertIn("run 6 of", done.stdout)

    def test_a_ci_that_does_not_finish_reaches_the_argos_as_timed_out(self) -> None:
        """#62/AC-3"""
        self.runs([ci_run(7, "in_progress", None, "2026-11-29T10:00:10Z")])
        done = self.run_step(WAIT_SECONDS="0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual(self.checks(), [{"name": "ci.yml", "conclusion": "timed_out"}])

    def test_without_actions_read_the_argos_reviews_as_before(self) -> None:
        """#62/AC-3: a caller that gives no actions: read, or has no such workflow, breaks nothing."""
        for error in ("gh: Resource not accessible by integration (HTTP 403)", "gh: Not Found (HTTP 404)"):
            with self.subTest(error=error):
                (self.fixtures / "error").write_text(error)
                done = self.run_step()
                self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
                self.assertIn("::warning::the job cannot read the runs", done.stdout)
                self.assertEqual(self.output.read_text(), "")

    def test_a_rate_limit_is_not_read_as_a_missing_permission(self) -> None:
        """#62/AC-3: GitHub answers a rate limit with a 403 too."""
        (self.fixtures / "error").write_text("gh: API rate limit exceeded for installation (HTTP 403)")
        self.runs([ci_run(7, "completed", "success", "2026-11-29T10:00:10Z")])
        fixer = subprocess.Popen(["bash", "-c", f"sleep 1; rm {self.fixtures / 'error'}"])
        done = self.run_step(POLL_SECONDS="1")
        fixer.wait()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertNotIn("cannot read the runs", done.stdout)
        self.assertIn("run 7 of", done.stdout)

    def test_without_the_jobs_the_argos_gets_the_run_s_conclusion(self) -> None:
        """#62/AC-3: a failure of the jobs call does not leave the PR without a review."""
        (self.fixtures / "jobs-error").write_text("")
        self.runs([ci_run(7, "completed", "failure", "2026-11-29T10:00:10Z")])
        done = self.run_step()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual(self.checks(), [{"name": "ci.yml", "conclusion": "failure"}])

    def test_api_failures_without_a_run_end_at_the_start_deadline(self) -> None:
        """#62/AC-3: not as a timed_out ci, which the Argos would hold."""
        (self.fixtures / "error").write_text("gh: Server Error (HTTP 502)")
        done = self.run_step(START_SECONDS="0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertIn("::warning::no run of ci.yml", done.stdout)
        self.assertEqual(self.output.read_text(), "")

    def test_with_no_run_of_the_head_the_argos_reviews_as_before(self) -> None:
        """#62/AC-3"""
        self.runs([])
        done = self.run_step(START_SECONDS="0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertIn("::warning::no run of ci.yml", done.stdout)
        self.assertEqual(self.output.read_text(), "")

    def test_a_passing_api_failure_is_tried_again(self) -> None:
        """#62/AC-3"""
        (self.fixtures / "error").write_text("gh: Server Error (HTTP 502)")
        self.runs([ci_run(7, "completed", "success", "2026-11-29T10:00:10Z")])
        fixer = subprocess.Popen(["bash", "-c", f"sleep 1; rm {self.fixtures / 'error'}"])
        done = self.run_step(POLL_SECONDS="1")
        fixer.wait()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertIn("run 7 of", done.stdout)


class TheStepInTheWorkflow(unittest.TestCase):
    """#62/AC-1, AC-3 and AC-4: what the file says about the step."""

    def test_the_step_runs_only_without_the_caller_s_checks_and_on_a_fresh_review(self) -> None:
        """#62/AC-1"""
        self.assertIn(
            "        if: inputs.checks == '' && inputs.ci-workflow != '' && steps.inherit.outputs.inherited != 'true'\n",
            TEXT,
        )

    def test_the_step_comes_before_the_argos(self) -> None:
        """#62/AC-1"""
        self.assertLess(TEXT.index("        id: ci\n"), TEXT.index("        id: argos\n"))

    def test_the_wait_fits_in_the_job_s_timeout(self) -> None:
        """#62/AC-3"""
        self.assertIn("    timeout-minutes: 75\n", TEXT)
        self.assertIn("          WAIT_SECONDS: '2400'\n", TEXT)

    def test_the_header_asks_the_caller_for_actions_read(self) -> None:
        """#62/AC-4: and keeps checks: read and statuses: read, which the Argos reads without a run to wait for."""
        template = (Path(__file__).resolve().parents[2] / "workflow-templates" / "argos.yml").read_text(encoding="utf-8")
        for scope in ("actions", "statuses"):
            self.assertIn(f"#     {scope}: read", TEXT)
        self.assertIn("#     checks: write", TEXT)  # the caller example grants what the verdict job requires (#108)
        for scope in ("actions", "checks", "statuses"):
            if scope != "checks":
                self.assertIn(f"\n  {scope}: read", template)
        self.assertIn("\n  checks: write", template)  # the reusable's verdict job creates the argos/verdict check (#108)


class OnlyAGreenCiLetsTheArgosReview(unittest.TestCase):
    """#183/AC-1, AC-3 to AC-5: the `ci` step says whether the Argos may review the head."""

    # The same harness as WaitsForTheCi, without running its tests a second time.
    setUp = WaitsForTheCi.setUp
    tearDown = WaitsForTheCi.tearDown
    runs = WaitsForTheCi.runs
    run_step = WaitsForTheCi.run_step
    outputs = WaitsForTheCi.outputs
    checks = WaitsForTheCi.checks

    def test_a_ci_that_did_not_end_green_does_not_let_the_argos_review(self) -> None:
        """#183/AC-1"""
        for conclusion in ("failure", "cancelled", "timed_out", "action_required", "skipped"):
            with self.subTest(conclusion=conclusion):
                (self.fixtures / "count").unlink(missing_ok=True)
                self.runs([ci_run(7, "completed", conclusion, "2026-11-29T10:00:10Z")])
                done = self.run_step()
                self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
                self.assertEqual(self.outputs()["review"], "false")
                self.assertIn("waits for a green ci", done.stdout)

    def test_a_ci_that_does_not_end_inside_the_wait_does_not_let_the_argos_review(self) -> None:
        """#183/AC-1"""
        self.runs([ci_run(7, "in_progress", None, "2026-11-29T10:00:10Z")])
        done = self.run_step(WAIT_SECONDS="0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual(self.outputs()["review"], "false")

    def test_the_run_s_conclusion_decides_even_without_its_jobs(self) -> None:
        """#183/AC-1: the jobs call failing does not turn a red run into a review."""
        (self.fixtures / "jobs-error").write_text("")
        self.runs([ci_run(7, "completed", "failure", "2026-11-29T10:00:10Z")])
        done = self.run_step()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual(self.outputs()["review"], "false")

    def test_a_green_ci_lets_the_argos_review_with_its_jobs(self) -> None:
        """#183/AC-3"""
        (self.fixtures / "jobs.json").write_text(json.dumps({"jobs": [JOBS[0]]}))
        self.runs([ci_run(7, "completed", "success", "2026-11-29T10:00:10Z")])
        done = self.run_step()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual(self.outputs()["review"], "true")
        self.assertEqual(self.checks(), [{"name": "lint", "conclusion": "success", "url": JOBS[0]["html_url"]}])

    def test_without_a_ci_to_read_the_argos_reviews_as_before(self) -> None:
        """#183/AC-4: no actions: read, no such workflow, or no run of the head: no `review=false`."""
        for error in ("gh: Resource not accessible by integration (HTTP 403)", "gh: Not Found (HTTP 404)"):
            with self.subTest(error=error):
                (self.fixtures / "error").write_text(error)
                done = self.run_step()
                self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
                self.assertNotIn("review", self.outputs())
        (self.fixtures / "error").unlink()
        self.runs([])
        done = self.run_step(START_SECONDS="0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertNotIn("review", self.outputs())

    def test_running_the_argos_again_after_the_ci_was_re_run_green_reviews(self) -> None:
        """#183/AC-5: a re-run keeps the run's id and creation time, and the step reads its new conclusion."""
        self.runs([ci_run(7, "completed", "failure", "2026-11-29T10:00:10Z")])
        first = self.run_step()
        self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
        self.assertEqual(self.outputs()["review"], "false")
        (self.fixtures / "count").unlink()
        self.runs([ci_run(7, "completed", "success", "2026-11-29T10:00:10Z")])
        again = self.run_step()
        self.assertEqual(again.returncode, 0, again.stderr + again.stdout)
        self.assertEqual(self.outputs()["review"], "true")


def job(name: str) -> str:
    """The text of one job of argos.yml, up to the next job."""
    at = TEXT[TEXT.index(f"\n  {name}:\n") + 1 :]
    end = re.search(r"\n  [a-z-]+:\n", at)
    return at if end is None else at[: end.start() + 1]


def step_block(marker: str) -> str:
    """The whole step whose header contains the marker, up to the next step or the end of its job."""
    at = TEXT[TEXT.index(marker) :]
    ends = [m.start() for m in re.finditer(r"\n      - name:|\n\n  [#a-z]", at[1:])]
    return at if not ends else at[: ends[0] + 1]


def step_condition(marker: str) -> str:
    """The `if:` of a step, on one line, whether it is written inline or folded."""
    [line] = [l.strip() for l in step_block(marker).splitlines() if l.strip().startswith("if:")]
    return condition(marker) if line == "if: >-" else line.removeprefix("if:").strip()


GATE = "steps.ci.outputs.review != 'false'"


class TheReviewWaitsForAGreenCi(unittest.TestCase):
    """#183/AC-1 to AC-4: what argos.yml does with the `ci` step's answer."""

    def test_the_model_step_runs_only_when_the_ci_lets_it(self) -> None:
        """#183/AC-1"""
        self.assertEqual(step_condition("- name: o Argos lê o PR"), GATE)

    def test_no_opinion_is_published_or_edited_without_the_model_step(self) -> None:
        """#183/AC-1: the publish step reads the model step's outcome, which is skipped."""
        cond = step_condition("- name: o parecer, no PR")
        self.assertFalse(evaluate(cond, {"ci": "success", "argos": "skipped"}))
        self.assertTrue(evaluate(cond, {"ci": "success", "argos": "success"}))
        self.assertIn("steps.argos.outputs.verdict == 'approve'", step_condition("- name: os follow-ups"))
        self.assertIn("steps.argos.outcome == 'success'", step_condition("- name: Turns auto-merge off"))

    def test_the_review_job_does_not_end_red_while_it_waits(self) -> None:
        """#183/AC-1: in block mode an empty blocking count is not a failure."""
        self.assertIn("steps.argos.outcome == 'success'", step_condition("- name: o check\n"))

    def test_the_review_job_tells_the_verdict_that_it_waits(self) -> None:
        """#183/AC-2"""
        self.assertIn("      waits-for-ci: ${{ steps.ci.outputs.review == 'false' }}\n", job("review"))
        self.assertIn("          WAITS_FOR_CI: ${{ needs.review.outputs.waits-for-ci }}\n", job("verdict"))

    def test_the_merge_reads_a_verdict_and_an_approve_a_waiting_review_never_gives(self) -> None:
        """#183/AC-2: the merge refuses a pending verdict, and the skipped model gives no approve."""
        merge = job("merge")
        self.assertIn("needs.verdict.outputs.pending != 'true'", merge)
        self.assertIn("needs.review.outputs.verdict == 'approve'", merge)
        self.assertIn("      verdict: ${{ steps.argos.outputs.verdict }}\n", job("review"))

    def test_a_caller_that_passes_its_checks_or_no_ci_workflow_is_reviewed_as_before(self) -> None:
        """#183/AC-4: the `ci` step does not run, so its answer is empty and is not `false`."""
        ci = step_condition("- name: o ci do head, antes da review")
        self.assertEqual(ci, "inputs.checks == '' && inputs.ci-workflow != '' && steps.inherit.outputs.inherited != 'true'")
        self.assertIn("!contains(fromJSON('[\"failure\", \"cancelled\"]'), inputs.pipeline-result)", job("review"))

    def test_the_header_says_a_red_ci_is_not_reviewed(self) -> None:
        """#183/AC-1"""
        header = TEXT[: TEXT.index("\non:")]
        self.assertNotIn("reaches the Argos as a red check", header)
        self.assertIn("reviews only a ci that ended `success`", header)


class TheVerdictWaitsForAGreenCi(unittest.TestCase):
    """#183/AC-2 and AC-3: argos/verdict is pending while the review waits for the ci."""

    def test_the_verdict_is_pending_and_says_why(self) -> None:
        """#183/AC-2"""
        verdict = argos_verdict.decide(pr(waits_for_ci=True))
        self.assertEqual((verdict.pending, verdict.passed), (True, False))
        self.assertIn("waits for a green `ci`", verdict.reason)

    def test_an_older_opinion_does_not_release_the_head(self) -> None:
        """#183/AC-2: an approve of this head, of a commit it only merges the base into, or an admin's lift."""
        for waiting in (
            pr(waits_for_ci=True, review=APPROVED),
            pr(waits_for_ci=True, same_diff=True),
            pr(waits_for_ci=True, review=None, hold_event=unlabeled()),
        ):
            verdict = argos_verdict.decide(waiting)
            self.assertEqual((verdict.pending, verdict.passed), (True, False))

    def test_with_a_green_ci_the_verdict_is_as_before(self) -> None:
        """#183/AC-3"""
        self.assertTrue(argos_verdict.decide(pr()).passed)
        self.assertFalse(argos_verdict.decide(pr()).pending)

    def test_the_script_reads_the_wait_from_its_environment(self) -> None:
        """#183/AC-2: and an absent or other value is no wait (#183/AC-4)."""
        env = {
            "REPO": "o/r",
            "PR": "7",
            "BASE": "0" * 40,
            "HEAD": VERDICT_HEAD,
            "ARGOS_RESULT": "success",
            "SECOND_RESULT": "skipped",
        }
        for value, pending in (("true", True), ("false", False), (None, False)):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "out"
                more = {"GITHUB_OUTPUT": str(out)} | ({} if value is None else {"WAITS_FOR_CI": value})
                seen: list[argos_verdict.Run] = []

                def load(repo: str, number: str, run: argos_verdict.Run) -> argos_verdict.PullRequest:
                    seen.append(run)
                    return pr(waits_for_ci=run.waits_for_ci)

                with mock.patch.dict(os.environ, env | more, clear=True), mock.patch("argos_verdict.load", load):
                    self.assertEqual(argos_verdict.main(), 0)
                self.assertEqual(seen[0].waits_for_ci, pending)
                self.assertEqual("pending=true" in (out.read_text() if out.exists() else ""), pending)


if __name__ == "__main__":
    unittest.main()
