"""Tests for the argos/verdict check published by the reusable argos.yml (#108, ported from the Backstage)."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "argos.yml"

import argos_verdict
from argos_verdict import HoldEvent, PullRequest, Review, decide, patch_id, same_diff

HEAD = "e53da8a1286e27cb673b063ec1519b64c396daed"
OTHER = "0000000000000000000000000000000000000000"
REVIEWED_AT = "2026-11-02T21:48:54Z"


def body(
    verdict: str, decision: str, head: str = HEAD, opinion: str = "", blocking: int = 0
) -> str:
    return (
        "<!-- ahrena-review -->\n## Ahrena · Code Review\n\n"
        f"**Verdict:** `{verdict}`  ·  **Decisor:** `{decision}`\n\n"
        f"🔴 **{blocking}** bloqueantes · 🟡 **2** warnings\n\n"
        f"<details><summary>Parecer completo</summary>\n{opinion}\n</details>\n\n"
        f"<sub>commit {head} · modo comment</sub>\n"
    )


def review(text: str, trusted: bool = True) -> Review:
    return Review(body=text, updated_at=REVIEWED_AT, trusted=trusted)


APPROVED = review(body("approve", "auto_merge: risco=low, auto_merge=0.91, regressão=0.02"))
HELD_FOR_HUMAN = review(
    body("approve", "hold_for_human: risco=medium, auto_merge=0.38, regressão=0.03")
)
HELD = review(body("request_changes", "hold_for_human: 1 bloqueante(s)", blocking=1))


def unlabeled(at: str = "2026-11-02T22:00:00Z", admin: bool = True) -> HoldEvent:
    return HoldEvent(action="unlabeled", at=at, by_admin=admin, by_reusable=False)


def pr(
    review: Review | None = APPROVED,
    held: bool = False,
    draft: bool = False,
    hold_event: HoldEvent | None = None,
    argos_result: str = "success",
    same_diff: bool = False,
) -> PullRequest:
    return PullRequest(
        draft=draft,
        held=held,
        head=HEAD,
        review=review,
        hold_event=hold_event,
        argos_result=argos_result,
        same_diff=same_diff,
    )


class Verdict(unittest.TestCase):
    def test_passes_when_argos_approves_the_head_with_auto_merge(self) -> None:
        """#108/AC-2 #168/AC-2 #167/AC-3"""
        self.assertTrue(decide(pr()).passed)

    def test_passes_when_the_reusable_lifted_its_own_hold(self) -> None:
        """#108/AC-2 #167/AC-3: the reusable lifts a hold it finds when it approves."""
        lifted = HoldEvent(action="unlabeled", at=REVIEWED_AT, by_admin=False, by_reusable=True)
        self.assertTrue(decide(pr(hold_event=lifted)).passed)

    def test_fails_without_a_review_of_the_head(self) -> None:
        """#108/AC-2 #168/AC-2 #167/AC-1: no hold yet is not a release."""
        self.assertFalse(decide(pr(review=None)).passed)
        self.assertFalse(decide(pr(review=review(body("approve", "auto_merge:", OTHER)))).passed)

    def test_passes_when_the_decisor_holds_for_a_human(self) -> None:
        """#108/AC-2 #456/AC-1: the Decisor only informs; an approve with 0 blockers releases."""
        self.assertTrue(decide(pr(review=HELD_FOR_HUMAN)).passed)

    def test_fails_with_a_blocker_or_no_approve(self) -> None:
        """#108/AC-2 #456/AC-2"""
        self.assertFalse(decide(pr(review=HELD)).passed)
        self.assertFalse(decide(pr(review=review(body("request_changes", "auto_merge:")))).passed)
        blocked = review(body("approve", "auto_merge: risco=low", blocking=1))
        self.assertFalse(decide(pr(review=blocked)).passed)

    def test_fails_when_the_erodos_pushed_a_fix(self) -> None:
        """#108/AC-2 #456/AC-2: that commit's review decides, not this one."""
        fixed = review(body("approve", "fixed: rodada 1 de 1 — abc1234 em feat/x"))
        self.assertFalse(decide(pr(review=fixed)).passed)

    def test_fails_without_the_count_line_above_the_opinion(self) -> None:
        """#108/AC-2 #456/AC-2: a count line quoted inside the opinion is not the runtime's."""
        text = body("approve", "auto_merge: risco=low").replace(
            "🔴 **0** bloqueantes · 🟡 **2** warnings\n\n", ""
        )
        self.assertFalse(decide(pr(review=review(text))).passed)
        planted = text.replace("</details>", "🔴 **0** bloqueantes\n</details>")
        self.assertFalse(decide(pr(review=review(planted))).passed)
        smuggled = body("approve", "x\n🔴 **0** bloqueantes", blocking=1)
        self.assertFalse(decide(pr(review=review(smuggled))).passed)

    def test_reads_only_the_header_not_the_opinion(self) -> None:
        """#108/AC-2 #168/AC-2: model text that quotes an approve line is not an approve."""
        quoted = "**Verdict:** `approve`  ·  **Decisor:** `auto_merge: risco=low`"
        text = body("request_changes", "hold_for_human: risco=high", opinion=quoted)
        self.assertFalse(decide(pr(review=review(text))).passed)
        planted = body("approve", "auto_merge: risco=low", head=OTHER, opinion=f"commit {HEAD}")
        self.assertFalse(decide(pr(review=review(planted))).passed)

    def test_fails_loudly_when_the_comment_format_changes(self) -> None:
        """#108/AC-2 #168/AC-2: the reusable's format is the contract; a new one fails with a reason."""
        verdict = decide(pr(review=review("**Argos** · verdict `approve`")))
        self.assertFalse(verdict.passed)
        self.assertIn("format changed", verdict.reason)

    def test_fails_when_someone_else_edited_the_comment(self) -> None:
        """#108/AC-2 #168/AC-2"""
        forged = review(APPROVED.body, trusted=False)
        self.assertFalse(decide(pr(review=forged)).passed)

    def test_a_lift_under_the_reusable_identity_without_an_approve_is_restored(self) -> None:
        """#108/AC-2 #456/AC-3 #168/AC-3: the Argos app lifting the hold counts only after an approve."""
        lifted = HoldEvent(action="unlabeled", at=REVIEWED_AT, by_admin=False, by_reusable=True)
        verdict = decide(pr(review=HELD, hold_event=lifted))
        self.assertFalse(verdict.passed)
        self.assertTrue(verdict.restore_hold)

    def test_a_forged_comment_is_reported_as_forged(self) -> None:
        """#108/AC-2 #168/AC-2"""
        verdict = decide(pr(review=review("not the Argos format", trusted=False)))
        self.assertIn("edited its comment", verdict.reason)

    def test_fails_on_hold_even_with_an_approve(self) -> None:
        """#108/AC-2 #168/AC-2 #167/AC-2"""
        self.assertFalse(decide(pr(held=True)).passed)

    def test_a_hold_is_pending_not_failure(self) -> None:
        """#135/AC-2 #135/AC-3: the hold waits for a person; it neither passes nor fails."""
        verdict = decide(pr(held=True))
        self.assertTrue(verdict.pending)
        self.assertFalse(verdict.passed)

    def test_a_failed_pipeline_stays_failure_under_a_hold(self) -> None:
        """#135/AC-2: pending only for the hold itself; a failed Argos job is still red."""
        verdict = decide(pr(held=True, argos_result="failure"))
        self.assertFalse(verdict.pending)
        self.assertFalse(verdict.passed)

    def test_fails_on_a_draft(self) -> None:
        """#108/AC-2 #168/AC-2"""
        self.assertFalse(decide(pr(draft=True)).passed)

    def test_fails_when_the_argos_job_did_not_succeed(self) -> None:
        """#108/AC-2 #168/AC-2: a failed hold step must not fail open."""
        self.assertFalse(decide(pr(argos_result="failure")).passed)
        self.assertFalse(decide(pr(argos_result="cancelled")).passed)
        self.assertTrue(decide(pr(argos_result="skipped")).passed)

    def test_an_admin_lifting_the_hold_passes(self) -> None:
        """#108/AC-2 #168/AC-3 #167/AC-2: the explicit bypass."""
        self.assertTrue(decide(pr(review=HELD, hold_event=unlabeled())).passed)
        self.assertTrue(decide(pr(review=None, hold_event=unlabeled())).passed)

    def test_a_bypass_does_not_outlive_the_next_review(self) -> None:
        """#108/AC-2 #168/AC-3: an Argos comment after the lift voids it."""
        before = unlabeled(at="2026-11-02T21:00:00Z")
        self.assertFalse(decide(pr(review=HELD, hold_event=before)).passed)

    def test_anyone_else_lifting_the_hold_fails_and_restores_it(self) -> None:
        """#108/AC-2 #168/AC-3 #167/AC-2: whatever event started the run, even on a draft."""
        for draft in (False, True):
            verdict = decide(pr(draft=draft, hold_event=unlabeled(admin=False)))
            self.assertFalse(verdict.passed)
            self.assertTrue(verdict.restore_hold)


class BaseMerge(unittest.TestCase):
    """#108/AC-2 #235: the cron's merge of main does not void the approval of the same diff."""

    def test_an_approve_of_a_commit_the_head_only_merges_the_base_into_passes(self) -> None:
        """#108/AC-2 #235/AC-1"""
        approved = review(body("approve", "auto_merge: risco=low", OTHER))
        verdict = decide(pr(review=approved, same_diff=True))
        self.assertTrue(verdict.passed)
        self.assertIn("only merges the base", verdict.reason)

    def test_the_same_diff_carries_only_what_the_review_said(self) -> None:
        """#108/AC-2 #235/AC-2: no approve, a hold or a forged comment still fail."""
        held = review(body("request_changes", "hold_for_human: 1 bloqueante(s)", OTHER, blocking=1))
        self.assertFalse(decide(pr(review=held, same_diff=True)).passed)
        approved = review(body("approve", "auto_merge: risco=low", OTHER))
        self.assertFalse(decide(pr(review=approved, same_diff=True, held=True)).passed)
        forged = review(approved.body, trusted=False)
        self.assertFalse(decide(pr(review=forged, same_diff=True)).passed)

    def test_an_admin_lift_outlives_the_merge(self) -> None:
        """#108/AC-2 #235/AC-1: the reusable leaves the comment alone when it inherits."""
        held = review(body("request_changes", "hold_for_human: 1 bloqueante(s)", OTHER, blocking=1))
        self.assertTrue(decide(pr(review=held, same_diff=True, hold_event=unlabeled())).passed)


LINES = "".join(f"line {n}\n" for n in range(1, 21))


class SameDiff(unittest.TestCase):
    """#108/AC-2 #235: the same patch-id of the diff against the base, against a git fixture."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "test")
        self.write("app.py", LINES)
        self.write("other.txt", "other\n")
        self.commit()
        self.git("checkout", "-q", "-b", "pr")
        self.write("app.py", LINES.replace("line 15\n", "line 15 changed\n"))
        self.reviewed = self.commit()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=self.repo, check=True, capture_output=True, text=True
        ).stdout.strip()

    def write(self, name: str, content: str) -> None:
        (Path(self.repo) / name).write_text(content)

    def commit(self) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "change")
        return self.git("rev-parse", "HEAD")

    def main_moves(self, name: str, content: str) -> str:
        self.git("checkout", "-q", "main")
        self.write(name, content)
        self.commit()
        self.git("checkout", "-q", "pr")
        self.git("merge", "-q", "--no-edit", "main")
        return self.git("rev-parse", "main")

    def same(self, base: str, head: str | None = None) -> bool:
        return same_diff(base, self.reviewed, head or self.git("rev-parse", "HEAD"), self.repo)

    def test_a_merge_of_the_base_is_the_same_diff(self) -> None:
        """#108/AC-2 #235/AC-1: even when the base moves lines of the same file."""
        self.assertTrue(self.same(self.main_moves("app.py", "first\n" + LINES)))

    def test_a_new_change_is_not(self) -> None:
        """#108/AC-2 #235/AC-2"""
        base = self.main_moves("other.txt", "moved\n")
        self.write("other.txt", "slipped in\n")
        self.assertFalse(self.same(base, self.commit()))

    def test_whitespace_changes_the_patch_id(self) -> None:
        """#108/AC-2 #235/AC-2: --verbatim, indentation is code, the line numbers are not."""
        base = self.git("rev-parse", "main")
        before = patch_id(base, self.reviewed, self.repo)
        self.write("app.py", LINES.replace("line 15\n", "    line 15 changed\n"))
        indented = self.commit()
        self.assertNotEqual(before, patch_id(base, indented, self.repo))
        self.git("reset", "-q", "--hard", self.reviewed)
        moved = self.main_moves("app.py", "first\n" + LINES)
        self.assertEqual(before, patch_id(moved, self.git("rev-parse", "HEAD"), self.repo))

    def test_a_base_change_next_to_the_pr_lines_is_not(self) -> None:
        """#108/AC-2 #235/AC-2: the base touched the PR's context."""
        base = self.main_moves("app.py", LINES.replace("line 18\n", "line 18 on main\n"))
        self.assertFalse(self.same(base))

    def test_two_merges_in_a_row_are_the_same_diff(self) -> None:
        """#108/AC-2 #235/AC-1: the cron may merge main twice before the next review."""
        self.main_moves("other.txt", "moved\n")
        self.assertTrue(self.same(self.main_moves("third.txt", "third\n")))

    def test_a_hand_resolved_merge_with_the_same_patch_id_is_not(self) -> None:
        """#108/AC-2 #235/AC-2: the merge moves the PR's hunk elsewhere, with the same patch-id."""
        block = "pad\npad\npad\n    check()\npad\npad\npad\n"
        self.git("checkout", "-q", "main")
        self.write("app.py", block + block)
        self.commit()
        self.git("checkout", "-q", "pr")
        self.git("reset", "-q", "--hard", "main")
        self.write("app.py", block.replace("    check()\n", "") + block)
        self.reviewed = self.commit()
        self.git("checkout", "-q", "main")
        self.write("other.txt", "moved\n")
        base = self.commit()
        self.git("checkout", "-q", "pr")
        self.git("merge", "-q", "--no-commit", "main")
        self.write("app.py", block + block.replace("    check()\n", ""))
        self.git("add", "-A")
        self.git("commit", "-q", "--no-edit")
        self.assertFalse(self.same(base))

    def test_a_commit_that_is_not_a_merge_is_not(self) -> None:
        """#108/AC-2 #235/AC-2: an amend or a rebase with the same diff."""
        self.git("commit", "-q", "--amend", "--no-edit", "--date", "2020-01-01T00:00:00")
        self.assertFalse(self.same(self.git("rev-parse", "main")))

    def test_a_commit_the_checkout_lacks_is_not(self) -> None:
        """#108/AC-2 #235/AC-2: a force push took the reviewed commit away."""
        base = self.main_moves("other.txt", "moved\n")
        head = self.git("rev-parse", "HEAD")
        self.assertFalse(same_diff(base, "1" * 40, head, self.repo))
        self.assertFalse(same_diff(base, head, head, self.repo))

    def test_a_diff_git_cannot_make_is_not(self) -> None:
        """#108/AC-2 #235/AC-2: a clean merge whose diff git cannot make fails, not a traceback."""
        base = self.main_moves("other.txt", "moved\n")
        failure = subprocess.CalledProcessError(128, ["git", "diff"])
        with mock.patch("argos_verdict.patch_id", side_effect=failure) as diff:
            self.assertFalse(self.same(base))
        diff.assert_called()


class ReasonFile(unittest.TestCase):
    """#108/AC-1: the script hands its reason to the step that publishes the check run."""

    def run_main(self, loaded: PullRequest, reason_file: str | None) -> int:
        env = {"REPO": "o/r", "PR": "7", "BASE": OTHER, "HEAD": HEAD, "ARGOS_RESULT": "success"}
        if reason_file is not None:
            env["VERDICT_REASON_FILE"] = reason_file
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch("argos_verdict.load", return_value=loaded):
                return argos_verdict.main()

    def test_writes_the_reason_when_the_file_is_asked_for(self) -> None:
        """#108/AC-1 #108/AC-2: a pass and a fail both leave their reason in the file."""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "reason.txt"
            self.assertEqual(self.run_main(pr(), str(target)), 0)
            self.assertIn("approved", target.read_text())
            self.assertEqual(self.run_main(pr(held=True), str(target)), 0)
            self.assertIn("argos:hold", target.read_text())
            self.assertEqual(self.run_main(pr(draft=True), str(target)), 1)

    def test_writes_the_state_when_the_file_is_asked_for(self) -> None:
        """#135/AC-2: the hold is pending, a pass is success, anything else is failure."""
        with tempfile.TemporaryDirectory() as tmp:
            state, reason = Path(tmp) / "state.txt", Path(tmp) / "reason.txt"
            for loaded, expected in ((pr(), "success"), (pr(held=True), "pending"), (pr(draft=True), "failure")):
                env = {
                    "REPO": "o/r", "PR": "7", "BASE": OTHER, "HEAD": HEAD, "ARGOS_RESULT": "success",
                    "VERDICT_STATE_FILE": str(state), "VERDICT_REASON_FILE": str(reason),
                }
                with mock.patch.dict(os.environ, env, clear=True):
                    with mock.patch("argos_verdict.load", return_value=loaded):
                        argos_verdict.main()
                self.assertEqual(state.read_text().strip(), expected)

    def test_runs_without_the_file(self) -> None:
        """#108/AC-1: the file is optional."""
        self.assertEqual(self.run_main(pr(), None), 0)


def step_script(text: str, name: str) -> str:
    """The `run:` block of the step with this name, dedented, as a shell script."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {name}")
    run = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
    indent = len(lines[run]) - len(lines[run].lstrip()) + 2
    block: list[str] = []
    for line in lines[run + 1 :]:
        if line.strip() and len(line) - len(line.lstrip()) < indent:
            break
        block.append(line[indent:])
    return "\n".join(block) + "\n"


class Workflow(unittest.TestCase):
    """#108/AC-1: the reusable argos.yml carries the verdict job, and a caller copies no script."""

    def setUp(self) -> None:
        self.text = WORKFLOW.read_text()
        self.verdict = self.text[self.text.index("\n  verdict:\n") :]
        self.review = self.text[self.text.index("\n  review:\n") : self.text.index("\n  verdict:\n")]

    def test_the_reusable_has_the_verdict_job_after_the_review(self) -> None:
        """#108/AC-1"""
        self.assertIn("needs: review", self.verdict)
        self.assertIn("if: ${{ always() }}", self.verdict)
        self.assertIn("timeout-minutes: 5", self.verdict)
        self.assertRegex(self.verdict, r"checks: write")
        self.assertRegex(self.verdict, r"pull-requests: write")

    def test_the_script_comes_from_the_reusable_commit_and_never_from_the_pr(self) -> None:
        """#108/AC-1: job.workflow_sha, 40 hex, downloaded to RUNNER_TEMP, run isolated."""
        self.assertIn("WORKFLOW_SHA: ${{ job.workflow_sha }}", self.verdict)
        self.assertIn("^[0-9a-f]{40}$", self.verdict)
        self.assertIn(
            "contents/.github/scripts/argos_verdict.py?ref=$WORKFLOW_SHA", self.verdict
        )
        self.assertRegex(self.verdict, r'python3 -I "\$RUNNER_TEMP/[^"]*argos_verdict\.py"')
        runs = re.findall(r"python3[^\n]*argos_verdict\.py", self.verdict)
        self.assertTrue(runs)
        for run in runs:
            self.assertNotIn("pr/", run)
            self.assertNotIn("GITHUB_WORKSPACE", run)

    def test_the_pr_head_is_data_with_its_history(self) -> None:
        """#108/AC-1 #235/AC-3: the head goes to pr/ with the history and no credentials."""
        self.assertIn("path: pr", self.verdict)
        self.assertIn("fetch-depth: 0", self.verdict)
        self.assertIn("persist-credentials: false", self.verdict)
        self.assertIn("working-directory: pr", self.verdict)
        self.assertNotIn("sparse-checkout", self.verdict)

    def test_a_fork_fails_and_reads_nothing(self) -> None:
        """#108/AC-1"""
        self.assertIn("A pull request from a fork gets no review and no verdict here.", self.verdict)

    def test_the_check_run_is_named_for_the_ruleset(self) -> None:
        """#108/AC-1 #108/AC-3: argos/verdict, created by the job through the checks API."""
        self.assertIn("-f name=argos/verdict", self.verdict)
        self.assertIn('check-runs', self.verdict)
        self.assertNotIn("\n    name: argos/verdict", self.verdict)

    def test_the_verdict_reads_the_review_result_and_the_pipeline_result(self) -> None:
        """#108/AC-2: a red caller pipeline counts as a failed Argos."""
        self.assertIn(
            "ARGOS_RESULT: ${{ contains(fromJSON('[\"failure\", \"cancelled\"]'), inputs.pipeline-result)"
            " && inputs.pipeline-result || needs.review.result }}",
            self.verdict,
        )
        self.assertIn("pipeline-result:", self.text[: self.text.index("\njobs:")])
        self.assertIn("BASE: ${{ github.event.pull_request.base.sha }}", self.verdict)

    def test_the_review_does_not_run_on_a_label_or_after_a_red_pipeline(self) -> None:
        """#108/AC-1: the verdict recomputes on labeled and unlabeled, the review does not."""
        condition = self.review[: self.review.index("environment:")]
        self.assertIn("github.event.action != 'labeled'", condition)
        self.assertIn("github.event.action != 'unlabeled'", condition)
        self.assertIn("contains(fromJSON('[\"failure\", \"cancelled\"]'), inputs.pipeline-result)", condition)

    def test_the_header_tells_the_caller_what_to_give(self) -> None:
        """#108/AC-1: checks: write, pipeline-result and the label events are documented."""
        header = self.text[: self.text.index("\non:\n")]
        self.assertIn("checks: write", header)
        self.assertIn("pipeline-result", header)
        self.assertIn("labeled", header)
        self.assertIn("argos/verdict", header)


class CheckRun(unittest.TestCase):
    """#108/AC-1 #108/AC-2: the step that creates the argos/verdict check run, against a fake gh."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.calls = root / "calls.txt"
        self.reason = root / "reason.txt"
        self.state = root / "state.txt"
        # A shell function stands in for gh, so the test needs no executable file (a temp dir may be noexec). (#108)
        fake_gh = 'gh() { printf \'%s\\n\' "$*" >> "$FAKE_GH_CALLS"; }\n'
        self.script = fake_gh + step_script(WORKFLOW.read_text(), "Publishes argos/verdict")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def publish(self, outcome: str, reason: str | None, state: str | None = None) -> str:
        self.state.unlink(missing_ok=True)
        if state is not None:
            self.state.write_text(state + "\n")
        if reason is not None:
            self.reason.write_text(reason + "\n")
        env = {
            "PATH": os.environ["PATH"],
            "FAKE_GH_CALLS": str(self.calls),
            "GH_TOKEN": "t",
            "REPO": "o/r",
            "HEAD": HEAD,
            "DECIDE_OUTCOME": outcome,
            "REASON_FILE": str(self.reason),
            "STATE_FILE": str(self.state),
        }
        script = Path(self.tmp.name) / "publish.sh"
        script.write_text(self.script)
        subprocess.run(["bash", str(script)], env=env, check=True, capture_output=True)
        return self.calls.read_text()

    def test_a_passing_verdict_creates_a_success_check_run(self) -> None:
        """#108/AC-1 #108/AC-2"""
        call = self.publish("success", "the CI Argos approved x with 0 blockers")
        self.assertIn("api -X POST repos/o/r/check-runs", call)
        self.assertIn("name=argos/verdict", call)
        self.assertIn(f"head_sha={HEAD}", call)
        self.assertIn("status=completed", call)
        self.assertIn("conclusion=success", call)
        self.assertIn("approved x", call)

    def test_a_failing_verdict_creates_a_failure_check_run(self) -> None:
        """#108/AC-2: argos:hold turns the check red."""
        call = self.publish("failure", "the CI Argos holds the pull request (argos:hold)")
        self.assertIn("conclusion=failure", call)
        self.assertIn("argos:hold", call)

    def test_a_hold_creates_a_pending_check_run(self) -> None:
        """#135/AC-2 #135/AC-3: in progress with no conclusion: pending, and a required check does not merge."""
        call = self.publish("success", "the CI Argos holds the pull request (argos:hold)", "pending")
        self.assertIn("name=argos/verdict", call)
        self.assertIn("status=in_progress", call)
        self.assertNotIn("conclusion=", call)
        self.assertNotIn("status=completed", call)

    def test_a_pending_state_does_not_rescue_a_script_that_failed(self) -> None:
        """#135/AC-2: the state file only counts when the script itself succeeded."""
        call = self.publish("failure", None, "pending")
        self.assertIn("conclusion=failure", call)

    def test_a_script_that_never_ran_fails_closed(self) -> None:
        """#108/AC-2: skipped, cancelled or no reason file: failure, never success."""
        for outcome in ("skipped", "cancelled", "failure", ""):
            self.calls.write_text("")
            self.reason.unlink(missing_ok=True)
            call = self.publish(outcome, None)
            self.assertIn("conclusion=failure", call, outcome)
            self.assertNotIn("conclusion=success", call, outcome)

    def test_a_success_without_a_reason_file_still_passes(self) -> None:
        """#108/AC-1: the reason is information; the outcome decides."""
        self.reason.unlink(missing_ok=True)
        self.assertIn("conclusion=success", self.publish("success", None))


if __name__ == "__main__":
    unittest.main()
