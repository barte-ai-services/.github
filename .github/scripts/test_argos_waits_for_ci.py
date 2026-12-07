"""The Argos reviews a finished ci and takes its jobs to the Decisor (barte-ai-services/.github#62).

Runs the `ci` step of .github/workflows/argos.yml with bash and jq against a fake `gh` that answers the Actions
API from fixtures, and reads what the file says about the step.

    python3 -m unittest discover -s .github/scripts -v
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_argos_hardening import TEXT, step_script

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

    def checks(self) -> list[dict[str, str]]:
        lines = self.output.read_text().splitlines()
        self.assertEqual(len(lines), 1, lines)
        key, value = lines[0].split("=", 1)
        self.assertEqual(key, "checks")
        parsed: list[dict[str, str]] = json.loads(value)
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


if __name__ == "__main__":
    unittest.main()
