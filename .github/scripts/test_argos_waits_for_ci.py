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
from argos_verdict_test import APPROVED, body, pr, unlabeled
from argos_verdict_test import HEAD as VERDICT_HEAD
from test_argos_hardening import TEXT, step_script
from test_argos_release import condition

HEAD = "b" * 40
JOBS = [
    {"name": "lint", "conclusion": "success", "html_url": "https://github.com/o/r/actions/runs/7/job/1"},
    {"name": "test", "conclusion": "failure", "html_url": "https://github.com/o/r/actions/runs/7/job/2"},
]

# Answers `gh api <path> --jq <filter>` from the fixture the path names, the way gh applies --jq. The runs fixture
# is a sequence: each call reads the next file, and the last one repeats. A file `error` makes every call of the
# Actions API fail with its text on stderr, as gh does on an HTTP error. The pull request is a sequence of its
# own, `pull.<n>.json`, clean by default; a file `pull-error` makes its calls fail.
FAKE_GH = """#!/bin/bash
path="$2"; filter="${4:-.}"
echo "$path" >> "$FIXTURES/calls"
case "$path" in
  */actions/*) if [ -f "$FIXTURES/error" ]; then cat "$FIXTURES/error" >&2; exit 1; fi ;;
  */pulls/*) if [ -f "$FIXTURES/pull-error" ]; then cat "$FIXTURES/pull-error" >&2; exit 1; fi ;;
esac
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
  repos/*/pulls/*)
    n=$(cat "$FIXTURES/pull-count" 2>/dev/null || echo 0)
    file="$FIXTURES/pull.$n.json"
    if [ -f "$file" ]; then echo $((n + 1)) > "$FIXTURES/pull-count"; else file="$FIXTURES/pull.$((n - 1)).json"; fi
    ;;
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
        (self.fixtures / "pull.0.json").write_text(json.dumps({"number": 7, "mergeable": True}))
        self.output = root / "output"
        self.env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "FIXTURES": str(self.fixtures),
            "GITHUB_OUTPUT": str(self.output),
            "RUNNER_TEMP": str(root),
            "REPO": "o/r",
            "HEAD": HEAD,
            "PR": "7",
            "MERGEABLE_TRIES": "5",
            "MERGEABLE_SECONDS": "0",
            "CI_WORKFLOW": "ci.yml",
            "ACTION": "synchronize",
            "EVENT_AT": "2026-11-29T10:00:00Z",
            "CI_WAIT_MINUTES": "1",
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
        done = self.run_step(CI_WAIT_MINUTES="0")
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

    def test_an_inherited_opinion_waits_for_the_head_s_ci_and_then_releases_it(self) -> None:
        """#183/AC-3: the ci of the merge's push is still running when the job starts."""
        self.assertNotIn("steps.inherit", step_condition("- name: o ci do head, antes da review"))
        self.runs(
            [ci_run(7, "in_progress", None, "2026-11-29T10:00:10Z")],
            [ci_run(7, "completed", "success", "2026-11-29T10:00:10Z")],
        )
        done = self.run_step(POLL_SECONDS="0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertIn("run 7 of", done.stdout)
        waits = self.outputs()["review"] == "false"
        self.assertTrue(argos_verdict.decide(pr(same_diff=True, waits_for_ci=waits)).passed)


class TheStepInTheWorkflow(unittest.TestCase):
    """#62/AC-1, AC-3 and AC-4: what the file says about the step."""

    def test_the_step_runs_only_without_the_caller_s_checks(self) -> None:
        """#62/AC-1"""
        self.assertIn("        if: inputs.checks == '' && inputs.ci-workflow != ''\n", TEXT)

    def test_the_step_comes_before_the_argos(self) -> None:
        """#62/AC-1"""
        self.assertLess(TEXT.index("        id: ci\n"), TEXT.index("        id: argos\n"))

    def test_the_wait_fits_in_the_job_s_timeout(self) -> None:
        """#62/AC-3 #240: the job's timeout is the wait plus the review's 30 min and headroom, whatever the wait."""
        ci = step_block("- name: o ci do head, antes da review")
        self.assertIn("    timeout-minutes: ${{ fromJSON(needs.timing.outputs.review-timeout-minutes) }}\n", job("review"))
        self.assertIn("          CI_WAIT_MINUTES: ${{ inputs.ci-wait-minutes }}\n", ci)
        self.assertIn("          WAIT_SECONDS=$(( 10#$CI_WAIT_MINUTES * 60 ))\n", ci)
        self.assertIn('echo "review-timeout-minutes=$(( CI_WAIT_MINUTES + 35 ))"', step_script("timing"))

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
        done = self.run_step(CI_WAIT_MINUTES="0")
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

    def test_a_page_of_fork_runs_that_hides_this_repository_s_waits_for_a_green_ci(self) -> None:
        """#183/AC-1: 50 fork runs on the head, newer than this repository's, fill the one page read: fail closed."""
        forks = [ci_run(100 + n, "completed", "success", f"2026-11-29T10:01:{n:02d}Z", repo="fork/r") for n in range(50)]
        (self.fixtures / "runs.0.json").write_text(json.dumps({"total_count": 51, "workflow_runs": forks}))
        done = self.run_step(START_SECONDS="0")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual(self.outputs()["review"], "false")
        self.assertIn("waits for a green ci", done.stdout)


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
        self.assertEqual(ci, "inputs.checks == '' && inputs.ci-workflow != ''")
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


VERDICT_BASE = "0" * 40
REVIEWED = "c" * 40
ADMIN = "an-admin"


def comment(reviewed: str) -> dict[str, object]:
    """The CI Argos's opinion comment, approving `reviewed` with 0 blockers and auto_merge."""
    return {
        "user": {"login": argos_verdict.ARGOS},
        "node_id": "IC_1",
        "updated_at": "2026-12-27T10:00:00Z",
        "body": body("approve", "auto_merge: risco=low", reviewed),
    }


def unlabel_by_admin() -> dict[str, object]:
    return {
        "event": "unlabeled",
        "label": {"name": argos_verdict.HOLD},
        "actor": {"login": ADMIN},
        "created_at": "2026-12-27T10:05:00Z",
    }


class TheVerdictReadsTheHeadsCi(unittest.TestCase):
    """#183/AC-2: the verdict job reads the head's ci itself, so no earlier opinion turns argos/verdict green over a
    ci that is red or not finished, also where the review job did not read it: an inherited opinion, and a label
    event, on which the whole review job is skipped. #183/AC-3 and AC-4: green, or with no ci to read, as before."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.calls: list[tuple[str, ...]] = []
        self.ci: object = {"workflow_runs": []}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def gh(self, *args: str) -> object:
        """Answers the REST calls of argos_verdict.gh; the ci answer is `self.ci`, raised when it is an error."""
        self.calls.append(args)
        path = args[-1]
        if "/actions/workflows/" in path:
            if isinstance(self.ci, BaseException):
                raise self.ci
            return self.ci
        if re.fullmatch(r"repos/o/r/pulls/7", path):
            return {"draft": False, "labels": [], "base": {"ref": "main"}}
        if "/compare/" in path:
            return {"merge_base_commit": {"sha": VERDICT_BASE}}
        if path == f"repos/o/r/collaborators/{ADMIN}/permission":
            return {"permission": "admin"}
        raise AssertionError(f"unexpected gh call {args}")

    def decide(self, reviewed: str, timeline: list[dict[str, object]], **env: str) -> tuple[int, str]:
        """Runs main() as the decide step does, with everything but the head's ci answered by fakes."""
        reason = Path(self.tmp.name) / "reason"
        output = Path(self.tmp.name) / "output"
        output.write_text("")
        base_env = {
            "REPO": "o/r",
            "PR": "7",
            "BASE": VERDICT_BASE,
            "HEAD": VERDICT_HEAD,
            "SECOND_RESULT": "skipped",
            "CI_WORKFLOW": "ci.yml",
            "GITHUB_OUTPUT": str(output),
            "VERDICT_REASON_FILE": str(reason),
        }

        def pages(path: str) -> list[object]:
            if path.endswith("/comments"):
                return [comment(reviewed)]
            if path.endswith("/timeline"):
                return timeline
            raise AssertionError(f"unexpected pages call {path}")

        with mock.patch.dict(os.environ, base_env | env, clear=True), \
                mock.patch("argos_verdict.gh", self.gh), mock.patch("argos_verdict.pages", pages), \
                mock.patch("argos_verdict.events", return_value=[]), \
                mock.patch("argos_verdict.trusted", return_value=True), \
                mock.patch("argos_verdict.same_diff", return_value=reviewed != VERDICT_HEAD):
            code = argos_verdict.main()
        pending = "pending=true" in output.read_text()
        return (2 if pending else code), reason.read_text()

    def inherited(self) -> tuple[int, str]:
        """Path (a): the head only merges the base into the approved commit, so the review job skipped its ci step
        and its `waits-for-ci` is false."""
        return self.decide(REVIEWED, [], ARGOS_RESULT="success", WAITS_FOR_CI="false")

    def label_event(self) -> tuple[int, str]:
        """Path (b): an admin removed argos:hold, so the whole review job was skipped and wrote no output."""
        return self.decide(VERDICT_HEAD, [unlabel_by_admin()], ARGOS_RESULT="skipped", WAITS_FOR_CI="")

    def test_an_inherited_opinion_waits_for_a_red_or_unfinished_ci(self) -> None:
        """#183/AC-2: path (a)"""
        for status, conclusion in (("completed", "failure"), ("completed", "cancelled"), ("in_progress", None)):
            with self.subTest(status=status, conclusion=conclusion):
                self.ci = {"workflow_runs": [ci_run(9, status, conclusion, "2026-12-27T10:01:00Z")]}
                code, reason = self.inherited()
                self.assertEqual(code, 2, reason)
                self.assertIn("waits for a green `ci`", reason)

    def test_a_label_event_waits_for_a_red_or_unfinished_ci(self) -> None:
        """#183/AC-2: path (b)"""
        for status, conclusion in (("completed", "failure"), ("queued", None)):
            with self.subTest(status=status, conclusion=conclusion):
                self.ci = {"workflow_runs": [ci_run(9, status, conclusion, "2026-12-27T10:01:00Z")]}
                code, reason = self.label_event()
                self.assertEqual(code, 2, reason)
                self.assertIn("waits for a green `ci`", reason)

    def test_the_newest_run_of_this_repository_decides(self) -> None:
        """#183/AC-2 #183/AC-5: an older green run, or a fork's green run on the same head, does not release it."""
        self.ci = {"workflow_runs": [
            ci_run(8, "completed", "success", "2026-12-27T09:00:00Z"),
            ci_run(9, "completed", "failure", "2026-12-27T10:01:00Z"),
            ci_run(10, "completed", "success", "2026-12-27T10:02:00Z", repo="fork/r"),
        ]}
        self.assertEqual(self.inherited()[0], 2)
        self.ci = {"workflow_runs": [
            ci_run(9, "completed", "success", "2026-12-27T10:01:00Z"),
            ci_run(8, "completed", "failure", "2026-12-27T09:00:00Z"),
        ]}
        self.assertEqual(self.inherited()[0], 0)

    def test_with_a_green_ci_both_paths_release_as_before(self) -> None:
        """#183/AC-3"""
        self.ci = {"workflow_runs": [ci_run(9, "completed", "success", "2026-12-27T10:01:00Z")]}
        self.assertEqual(self.inherited()[0], 0)
        self.assertEqual(self.label_event()[0], 0)
        [ci_call] = [c for c in self.calls if "/actions/workflows/" in c[-1]][:1]
        self.assertEqual(
            ci_call[-1], f"repos/o/r/actions/workflows/ci.yml/runs?head_sha={VERDICT_HEAD}&event=pull_request&per_page=50"
        )

    def test_without_a_ci_to_read_both_paths_release_as_before(self) -> None:
        """#183/AC-4: no run of the head, no such workflow or no actions: read, or no ci-workflow."""
        failures = (
            subprocess.CalledProcessError(1, "gh", stderr="gh: Not Found (HTTP 404)"),
            subprocess.CalledProcessError(1, "gh", stderr="gh: Resource not accessible by integration (HTTP 403)"),
        )
        for answer in ({"workflow_runs": []}, *failures):
            with self.subTest(answer=answer):
                self.ci = answer
                self.assertEqual(self.inherited()[0], 0)
                self.assertEqual(self.label_event()[0], 0)
        self.ci = {"workflow_runs": [ci_run(9, "completed", "failure", "2026-12-27T10:01:00Z")]}
        self.calls.clear()
        self.assertEqual(self.decide(REVIEWED, [], ARGOS_RESULT="success", WAITS_FOR_CI="false", CI_WORKFLOW="")[0], 0)
        self.assertFalse([c for c in self.calls if "/actions/workflows/" in c[-1]])

    def test_a_page_of_fork_runs_that_hides_this_repository_s_waits(self) -> None:
        """#183/AC-2: 50 fork runs on the head, newer than this repository's, fill the one page read: fail closed.
        Every run on the page and none of this repository's is still no wait (#183/AC-4)."""
        forks = [ci_run(100 + n, "completed", "success", f"2026-12-27T10:02:{n:02d}Z", repo="fork/r") for n in range(50)]
        self.ci = {"total_count": 51, "workflow_runs": forks}
        self.assertEqual(self.inherited()[0], 2)
        self.assertEqual(self.label_event()[0], 2)
        self.ci = {"total_count": 50, "workflow_runs": forks}
        self.assertEqual(self.inherited()[0], 0)

    def test_another_failure_to_read_the_ci_fails_the_verdict(self) -> None:
        """#183/AC-2: a rate limit or a server error is not read as no ci, which would let an old opinion release."""
        for stderr in ("gh: API rate limit exceeded for installation (HTTP 403)", "gh: Server Error (HTTP 502)"):
            with self.subTest(stderr=stderr):
                self.ci = subprocess.CalledProcessError(1, "gh", stderr=stderr)
                with self.assertRaises(subprocess.CalledProcessError):
                    self.inherited()


class TheVerdictJobReadsTheCi(unittest.TestCase):
    """#183/AC-2 and AC-4: what argos.yml gives the verdict job to read the head's ci."""

    def test_the_decide_step_gets_the_ci_workflow_unless_the_caller_passes_its_checks(self) -> None:
        """#183/AC-4: the same condition as the review job's `ci` step, so `checks` and `ci-workflow: ''` read none."""
        decide = step_block("- name: Decides the verdict")
        self.assertIn("          CI_WORKFLOW: ${{ inputs.checks == '' && inputs.ci-workflow || '' }}\n", decide)

    def test_the_verdict_job_reads_actions_and_asks_nothing_the_caller_does_not_give(self) -> None:
        """#183/AC-2: `actions: read`, which every caller already grants for the review job."""
        verdict = job("verdict")
        self.assertIn("      actions: read\n", verdict)
        permissions = verdict[verdict.index("    permissions:\n") : verdict.index("    steps:\n")]
        granted = {line.strip() for line in permissions.splitlines() if re.fullmatch(r"      [a-z-]+: \w+", line)}
        self.assertEqual(granted, {"contents: read", "pull-requests: write", "checks: write", "actions: read"})
        template = (Path(__file__).resolve().parents[2] / "workflow-templates" / "argos.yml").read_text(encoding="utf-8")
        self.assertIn("\n  actions: read", template)
        self.assertIn("      actions: read\n", job("review"))


def inputs_block() -> str:
    """The `workflow_call.inputs` block of argos.yml, up to its secrets."""
    start = TEXT.index("\non:\n  workflow_call:\n    inputs:\n")
    return TEXT[start : TEXT.index("\n    secrets:\n", start) + 1]


def declared_input(name: str) -> dict[str, str]:
    """The keys of one `workflow_call` input, as written."""
    block = inputs_block()
    at = block[block.index(f"\n      {name}:\n") + 1 :]
    lines = at.splitlines()[1:]
    keys: dict[str, str] = {}
    for line in lines:
        match = re.fullmatch(r"        ([a-z]+): (.*)", line)
        if not match:
            break
        keys[match.group(1)] = match.group(2)
    return keys


# A `date` whose `+%s` starts at 1000000 and moves 600 s per call, so a 40-minute wait ends in a few polls without
# sleeping; any other use goes to the real date.
FAKE_DATE = """#!/bin/bash
if [ "$1" = "+%s" ]; then
  n=$(cat "$FIXTURES/date-count" 2>/dev/null || echo 0)
  echo $((n + 1)) > "$FIXTURES/date-count"
  echo $((1000000 + n * 600))
else
  exec /bin/date "$@"
fi
"""


class TheCiWaitIsAnInput(unittest.TestCase):
    """#241/AC-1 to AC-3: the caller sets the ci wait in minutes, and the review job's timeout follows it."""

    setUp = WaitsForTheCi.setUp
    tearDown = WaitsForTheCi.tearDown
    runs = WaitsForTheCi.runs
    outputs = WaitsForTheCi.outputs

    def wait_for_an_unfinished_ci(self, minutes: str) -> subprocess.CompletedProcess[str]:
        """Runs the `ci` step on a ci that never finishes, with the fake clock, and the wait given in minutes."""
        bin_dir = Path(self.tmp.name) / "bin"
        (bin_dir / "date").write_text(FAKE_DATE)
        (bin_dir / "date").chmod(0o755)
        self.runs([ci_run(7, "in_progress", None, "2026-11-29T10:00:10Z")])
        self.output.write_text("")
        return subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", step_script("ci")],
            check=False,
            env={**self.env, "CI_WAIT_MINUTES": minutes},
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_241_ac1_the_input_is_a_number_with_default_40(self) -> None:
        """#241/AC-1"""
        declared = declared_input("ci-wait-minutes")
        self.assertEqual(declared.get("type"), "number")
        self.assertEqual(declared.get("default"), "40")
        self.assertTrue(declared.get("description", "").isascii(), declared)

    def test_241_ac1_the_ci_step_reads_the_input_as_its_wait(self) -> None:
        """#241/AC-1: the minutes come by env, and no fixed wait in seconds is left."""
        ci = step_block("- name: o ci do head, antes da review")
        self.assertIn("          CI_WAIT_MINUTES: ${{ inputs.ci-wait-minutes }}\n", ci)
        self.assertNotIn("WAIT_SECONDS: '", ci)

    def test_241_ac1_the_wait_in_seconds_is_the_minutes_times_60(self) -> None:
        """#241/AC-1"""
        for minutes, seconds in (("70", 4200), ("1", 60)):
            with self.subTest(minutes=minutes):
                (self.fixtures / "date-count").unlink(missing_ok=True)
                (self.fixtures / "count").unlink(missing_ok=True)
                done = self.wait_for_an_unfinished_ci(minutes)
                self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
                self.assertIn(f"did not finish in {seconds} seconds", done.stdout)
                self.assertEqual(self.outputs()["review"], "false")

    def test_241_ac1_a_wait_that_is_not_whole_minutes_fails_the_step(self) -> None:
        """#241/AC-1: the value reaches bash arithmetic, so only digits are read."""
        for minutes in ("", "1.5", "a[$(id)]", "-1"):
            with self.subTest(minutes=minutes):
                done = self.wait_for_an_unfinished_ci(minutes)
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assertNotIn("uid=", done.stdout + done.stderr)

    def test_241_ac2_the_review_timeout_is_the_wait_plus_35(self) -> None:
        """#241/AC-2: 75 at the default."""
        for minutes, timeout in (("40", "75"), ("70", "105"), ("1", "36")):
            with self.subTest(minutes=minutes):
                done = self.timing(minutes)
                self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
                self.assertEqual(self.outputs(), {"review-timeout-minutes": timeout})

    def test_241_ac2_a_wait_that_is_not_a_positive_integer_fails_the_timing_job(self) -> None:
        """#241/AC-2: and writes no timeout."""
        for minutes in ("", "0", "-5", "1.5", "040", "abc", "a[$(id)]", "40 "):
            with self.subTest(minutes=minutes):
                done = self.timing(minutes)
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assertIn("::error::", done.stdout + done.stderr)
                self.assertEqual(self.output.read_text(), "")
                self.assertNotIn("uid=", done.stdout + done.stderr)

    def timing(self, minutes: str) -> subprocess.CompletedProcess[str]:
        self.output.write_text("")
        return subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", step_script("timing")],
            check=False,
            env={**self.env, "CI_WAIT_MINUTES": minutes},
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_241_ac2_the_review_job_takes_its_timeout_from_the_timing_job(self) -> None:
        """#241/AC-2"""
        timing = job("timing")
        self.assertIn("    permissions: {}\n", timing)
        self.assertIn("    timeout-minutes: 1\n", timing)
        self.assertIn("          CI_WAIT_MINUTES: ${{ inputs.ci-wait-minutes }}\n", timing)
        self.assertIn("      review-timeout-minutes: ${{ steps.timing.outputs.review-timeout-minutes }}\n", timing)
        self.assertNotIn("${{", step_script("timing"))
        review = job("review")
        self.assertIn("    needs: timing\n", review)
        self.assertIn("    timeout-minutes: ${{ fromJSON(needs.timing.outputs.review-timeout-minutes) }}\n", review)
        self.assertNotIn("    timeout-minutes: 75\n", review)

    def test_241_ac2_a_failed_timing_job_cannot_leave_the_verdict_green(self) -> None:
        """#241/AC-2: the review's condition has no status function, so it runs only after a timing success, and the
        verdict reads a failed or cancelled timing as a failed Argos instead of a skipped review."""
        review_if = job("review").split("    if: >-\n", 1)[1].split("    environment:", 1)[0]
        for status in ("always()", "failure()", "cancelled()", "success()"):
            self.assertNotIn(status, review_if)
        verdict = job("verdict")
        self.assertIn("    needs: [timing, review, second]\n", verdict)
        self.assertIn(
            "          ARGOS_RESULT: ${{ contains(fromJSON('[\"failure\", \"cancelled\"]'), inputs.pipeline-result)"
            " && inputs.pipeline-result || contains(fromJSON('[\"failure\", \"cancelled\"]'), needs.timing.result)"
            " && needs.timing.result || needs.review.result }}\n",
            verdict,
        )
        self.assertFalse(argos_verdict.decide(pr(argos_result="failure")).passed)

    def test_241_ac3_a_caller_that_passes_nothing_waits_40_minutes(self) -> None:
        """#241/AC-3: the default reaches the step as 40, which is 2400 seconds, as before."""
        default = declared_input("ci-wait-minutes")["default"]
        done = self.wait_for_an_unfinished_ci(default)
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertIn("did not finish in 2400 seconds", done.stdout)
        self.assertEqual(self.timing(default).returncode, 0)
        self.assertEqual(self.outputs(), {"review-timeout-minutes": "75"})


if __name__ == "__main__":
    unittest.main()
