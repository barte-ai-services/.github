"""The review job runs the ahrena-agents image `latest` and says which image reviewed the pull request.

Reads the `review` job of .github/workflows/argos.yml, and runs its `image` step with bash against a fake `docker`
that answers the pull and the inspect from the environment.

    python3 -m pytest .github/scripts -q -k argos
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_argos_hardening import step_script
from test_argos_waits_for_ci import GATE, job, step_block, step_condition

LATEST = "ghcr.io/ahrenatechnology/ahrena-agents:latest"
DIGEST = "ghcr.io/ahrenatechnology/ahrena-agents@sha256:" + "c" * 64
IMAGE_STEP = "- name: a imagem do Argos"
ARGOS_STEP = "- name: o Argos lê o PR"

# Logs each call, fails the pull with PULL_STATUS, and prints DIGEST for the inspect, as docker does.
FAKE_DOCKER = """#!/bin/bash
echo "$*" >> "$CALLS"
case "$1" in
  pull) exit "${PULL_STATUS:-0}" ;;
  image) printf '%s\\n' "$DIGEST" ;;
  *) exit 64 ;;
esac
"""


def review_env() -> dict[str, str]:
    """The `env:` block of the review job, key by value."""
    block = job("review").split("\n    env:\n", 1)[1].split("\n    steps:\n", 1)[0]
    pairs = (line.strip().split(": ", 1) for line in block.splitlines() if line.strip() and not line.strip().startswith("#"))
    return {key: value for key, value in pairs}


class TheReviewRunsLatest(unittest.TestCase):
    """#227/AC-1: the review job names the tag `latest`, and no digest."""

    def test_the_review_job_runs_latest(self) -> None:
        """#227/AC-1"""
        self.assertEqual(review_env()["ARGOS_IMAGE"], LATEST)

    def test_the_review_job_pins_no_digest(self) -> None:
        """#227/AC-1"""
        self.assertNotRegex(job("review"), r"@sha256:[0-9a-f]{64}")


class TheReviewLogsTheDigest(unittest.TestCase):
    """#227/AC-2: the job pulls the image before its first use and writes the digest to the log and the summary."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        (bin_dir / "docker").write_text(FAKE_DOCKER)
        (bin_dir / "docker").chmod(0o755)
        self.calls = root / "calls"
        self.summary = root / "summary"
        self.summary.write_text("")
        self.env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "CALLS": str(self.calls),
            "GITHUB_STEP_SUMMARY": str(self.summary),
            "ARGOS_IMAGE": LATEST,
            "DIGEST": DIGEST,
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_step(self, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", step_script("image")],
            check=False,
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_the_digest_reaches_the_log_and_the_summary(self) -> None:
        """#227/AC-2"""
        done = self.run_step()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertIn(DIGEST, done.stdout)
        self.assertIn(DIGEST, self.summary.read_text())
        calls = self.calls.read_text().splitlines()
        self.assertTrue(calls[0].startswith("pull ") and calls[0].endswith(LATEST), calls)
        self.assertIn("{{index .RepoDigests 0}}", calls[1])

    def test_a_failed_pull_leaves_the_review_step_to_fail_as_before(self) -> None:
        """#227/AC-2: no digest is invented; the review step's own docker run reports the failure."""
        done = self.run_step(PULL_STATUS="1")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertIn("::warning::", done.stdout)
        self.assertNotIn("sha256:", self.summary.read_text())

    def test_an_answer_that_is_not_a_digest_of_the_image_is_not_written(self) -> None:
        """#227/AC-2"""
        for bad in ("ghcr.io/other/image@sha256:" + "c" * 64, DIGEST + "\n::error::boom", "ghcr.io/ahrenatechnology/ahrena-agents@sha256:x"):
            with self.subTest(bad=bad):
                self.summary.write_text("")
                done = self.run_step(DIGEST=bad)
                self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
                self.assertIn("::warning::", done.stdout)
                self.assertNotIn("::error::", done.stdout)
                self.assertNotIn("sha256:", self.summary.read_text())

    def test_the_pull_comes_right_before_the_argos_runs_the_image(self) -> None:
        """#227/AC-2: the first use of the image in the review job is the Argos step."""
        review = job("review")
        self.assertLess(review.index(IMAGE_STEP), review.index(ARGOS_STEP))
        between = review[review.index(IMAGE_STEP) : review.index(ARGOS_STEP)]
        self.assertEqual(between.count("\n      - name:"), 0, "no step between the pull and the Argos")
        self.assertEqual(review.count("docker pull "), 1)
        self.assertLess(review.index("docker pull "), review.index("docker run --rm"))

    def test_the_pull_runs_when_the_argos_runs_the_image(self) -> None:
        """#227/AC-2"""
        self.assertEqual(step_condition(IMAGE_STEP), f"{GATE} && steps.inherit.outputs.inherited != 'true'")

    def test_the_step_interpolates_nothing_into_its_script(self) -> None:
        """#227/AC-2: no text of the pull request or of CI is expanded into the script."""
        self.assertNotIn("${{", step_script("image"))
        self.assertNotRegex(step_block(IMAGE_STEP), r"\n\s+env:\n")


class TheSecondJobIsNotTouched(unittest.TestCase):
    """#227/AC-4: the `second` job keeps its own image reference, which another plan moves."""

    def test_the_second_job_keeps_its_digest(self) -> None:
        """#227/AC-4"""
        self.assertRegex(job("second"), re.escape("ARGOS_IMAGE: ghcr.io/ahrenatechnology/ahrena-agents@sha256:6b6a1ae9"))


if __name__ == "__main__":
    unittest.main()
