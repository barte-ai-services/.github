"""The alert of a red ontology bump pull request (barte-ai-services/.github#130, parent #128; ADR-0060 of the platform-ontology).

Offline: the forge is a fake injected into the script. The selection rule of the herald (argos_merge_gate.py) is run for real.

    python3 -m unittest discover -s .github/scripts -p ontology_bump_alert_test.py -v
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from typing import Any
from unittest import mock

# Test doubles carry whatever JSON the forge would return, so the shape is only known where a test reads it (#130).
Value = Any
Json = dict[str, Value]

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))

import argos_merge_gate  # noqa: E402  (after the path insert)
import argos_verdict  # noqa: E402
import ontology_bump_alert as ab  # noqa: E402  (after the path insert)
import ontology_bump_forge as bf  # noqa: E402

WORKFLOW_PATH = REPO / ".github" / "workflows" / "ontology-bump-alert.yml"
WORKFLOW = WORKFLOW_PATH.read_text(encoding="utf-8") if WORKFLOW_PATH.exists() else ""
PIN_BUMP = (REPO / ".github" / "workflows" / "ontology-pin-bump.yml").read_text(encoding="utf-8")
SCRIPTS_TEST = (REPO / ".github" / "workflows" / "scripts-test.yml").read_text(encoding="utf-8")
DOC = (REPO / "docs" / "ontology-pin-bump.md").read_text(encoding="utf-8")
CASES = HERE / "argos-verdict-cases"

REPOSITORY = "barte-ai-services/brain"
HEAD = "a" * 40
NEXT_HEAD = "b" * 40
READ_TOKEN = "read-token-secret"
APP_TOKEN = "app-token-secret"
DISPATCH_TOKEN = "dispatch-token-secret"
SLUG = "argos-by-ahrena"
BOT = f"{SLUG}[bot]"
RUN_URL = "https://github.com/barte-ai-services/brain/actions/runs/1/job/2"
PR_URL = "https://github.com/barte-ai-services/brain/pull/7"


class FakeResponse:
    def __init__(self, body: Value) -> None:
        self.body = json.dumps(body).encode() if body is not None else b""

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


class FakeGitHub:
    """api.github.com for one token: `routes` maps "METHOD /path" to the answer, or to an HTTP status."""

    def __init__(self, token: str, routes: Json | None = None) -> None:
        self.token, self.routes = token, routes or {}
        self.calls: list[tuple[str, str, Value]] = []

    # reason: a fake of urllib's opener, called with a Request and a timeout (#130)
    def __call__(self, request: Value, *, timeout: float) -> FakeResponse:
        assert timeout > 0
        parts = re.match(r"https://api\.github\.com([^?]*)(?:\?(.*))?$", request.full_url)
        assert parts, request.full_url
        method, path, query = request.get_method(), parts.group(1), parts.group(2) or ""
        assert request.get_header("Authorization") == f"Bearer {self.token}"
        assert self.token not in request.full_url
        body = json.loads(request.data) if request.data else None
        self.calls.append((method, path, body))
        answer = self.routes.get(f"{method} {path}")
        if answer is None and f"{method} {path}" not in self.routes:
            raise urllib.error.HTTPError(request.full_url, 404, "not found", {}, None)  # type: ignore[arg-type]
        if isinstance(answer, int):
            raise urllib.error.HTTPError(request.full_url, answer, "refused", {}, None)  # type: ignore[arg-type]
        page = re.search(r"(?:^|&)page=(\d+)", query)
        if page and page.group(1) != "1":
            return FakeResponse({key: [] for key in answer} if isinstance(answer, dict) else [])
        return FakeResponse(answer)

    def writes(self) -> list[tuple[str, str, Value]]:
        return [call for call in self.calls if call[0] != "GET"]

    def paths(self) -> list[str]:
        return [call[1] for call in self.calls]


def run(name: str, conclusion: str | None = "success", status: str = "completed") -> Json:
    return {"name": name, "status": status, "conclusion": conclusion, "html_url": f"https://github.com/barte-ai-services/brain/actions/runs/1/job/{name}"}


def pr(head: str = HEAD, state: str = "open", merged: bool = False, labels: list[str] | None = None) -> Json:
    return {
        "number": 7,
        "state": state,
        "merged_at": "2026-12-10T15:00:00Z" if merged else None,
        "title": "ci: bump platform-ontology to 0.72.0",
        "html_url": PR_URL,
        "head": {"sha": head},
        "base": {"ref": "main"},
        "labels": [{"name": name} for name in (labels or [])],
    }


def comment_of(state: str, head: str = HEAD, login: str = BOT, ident: int = 99) -> Json:
    return {"id": ident, "user": {"login": login}, "body": f"<!-- ontology-bump-alert state={state} head={head} -->\ntext"}


RULES: list[Json] = [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "ci"}, {"context": "argos/verdict"}]}}, {"type": "deletion"}]
ALL_GREEN = [run("ci"), run("argos/verdict"), run("lint")]
CI_RED = [run("ci", "failure"), run("argos/verdict"), run("lint")]


def forges(pull: Json | None, runs: list[Json], comments: list[Json] | None = None, rules: Value = RULES) -> tuple[bf.Forge, bf.Forge, FakeGitHub, FakeGitHub]:
    sha = pull["head"]["sha"] if pull else HEAD
    repo = f"/repos/{REPOSITORY}"
    read = FakeGitHub(READ_TOKEN, {f"GET {repo}/commits/{sha}/check-runs": {"check_runs": runs}, f"GET {repo}/commits/{sha}/status": {"statuses": []}, f"GET {repo}/rules/branches/main": rules})
    app = FakeGitHub(APP_TOKEN, {f"GET {repo}/pulls": [pull] if pull else [], f"GET {repo}/issues/7/comments": comments or []})
    return bf.Forge(READ_TOKEN, read), bf.Forge(APP_TOKEN, app), read, app


def plan_of(pull: Json | None, runs: list[Json], comments: list[Json] | None = None, rules: Value = RULES) -> ab.Plan:
    read, app, _, _ = forges(pull, runs, comments, rules)
    return ab.build_plan(read, app, REPOSITORY, SLUG)


class RequiredChecks(unittest.TestCase):
    def test_the_required_contexts_come_from_the_ruleset(self) -> None:
        self.assertEqual(ab.required_contexts(RULES), frozenset({"ci", "argos/verdict"}))
        self.assertEqual(ab.required_contexts([{"type": "deletion"}]), frozenset())
        self.assertEqual(ab.required_contexts([]), frozenset())

    def test_a_failed_run_or_status_is_red_a_running_one_is_pending_and_a_skipped_one_is_ok(self) -> None:
        checks = ab.checks_of(
            [run("a", "failure"), run("b", "timed_out"), run("c", None, "in_progress"), run("d", "skipped"), run("e", "cancelled"), run("f", "neutral")],
            [{"context": "s1", "state": "error", "target_url": RUN_URL}, {"context": "s2", "state": "pending", "target_url": RUN_URL}, {"context": "s3", "state": "success", "target_url": RUN_URL}],
        )
        self.assertEqual({c.name: c.state for c in checks}, {"a": "red", "b": "red", "c": "pending", "d": "ok", "e": "other", "f": "ok", "s1": "red", "s2": "pending", "s3": "ok"})


class Judge(unittest.TestCase):
    def test_a_required_check_that_failed_makes_it_red_and_names_the_link(self) -> None:
        # #130/AC-2
        judgment = ab.judge(ab.checks_of(CI_RED, []), frozenset({"ci", "argos/verdict"}))
        self.assertEqual(judgment.state, "red")
        self.assertEqual([(c.name, c.url) for c in judgment.failed], [("ci", "https://github.com/barte-ai-services/brain/actions/runs/1/job/ci")])

    def test_a_failed_check_that_is_not_required_does_not_make_it_red(self) -> None:
        judgment = ab.judge(ab.checks_of([run("ci"), run("argos/verdict"), run("optional", "failure")], []), frozenset({"ci", "argos/verdict"}))
        self.assertEqual(judgment.state, "green")

    def test_all_required_checks_ok_is_green(self) -> None:
        self.assertEqual(ab.judge(ab.checks_of(ALL_GREEN, []), frozenset({"ci", "argos/verdict"})).state, "green")

    def test_a_required_check_that_has_not_reported_is_pending_not_green(self) -> None:
        self.assertEqual(ab.judge(ab.checks_of([run("ci")], []), frozenset({"ci", "argos/verdict"})).state, "pending")

    def test_a_running_or_cancelled_required_check_is_pending(self) -> None:
        for check in (run("ci", None, "queued"), run("ci", "cancelled")):
            with self.subTest(check=check):
                self.assertEqual(ab.judge(ab.checks_of([check, run("argos/verdict")], []), frozenset({"ci", "argos/verdict"})).state, "pending")

    def test_a_red_check_wins_over_a_pending_one(self) -> None:
        self.assertEqual(ab.judge(ab.checks_of([run("ci", "failure"), run("argos/verdict", None, "queued")], []), frozenset({"ci", "argos/verdict"})).state, "red")

    def test_with_no_required_checks_known_every_check_counts(self) -> None:
        self.assertEqual(ab.judge(ab.checks_of([run("x", "failure"), run("y")], []), frozenset()).state, "red")
        self.assertEqual(ab.judge(ab.checks_of([run("y")], []), frozenset()).state, "green")
        self.assertEqual(ab.judge([], frozenset()).state, "pending")


class Texts(unittest.TestCase):
    def test_a_check_name_cannot_inject_markdown_html_or_a_line(self) -> None:
        text = ab.sanitize("ci `x`\n<!-- hi --> [a](b) | c")
        for bad in ("`", "\n", "<", ">", "[", "]", "|"):
            self.assertEqual(bad in text, False)
        self.assertEqual(len(ab.sanitize("x" * 500)) <= 80, True)

    def test_only_a_github_link_is_kept(self) -> None:
        self.assertEqual(ab.safe_url(RUN_URL), RUN_URL)
        self.assertEqual(ab.safe_url("https://evil.example/x"), "")
        self.assertEqual(ab.safe_url("https://github.com/x y"), "")
        self.assertEqual(ab.safe_url(None), "")

    def test_a_check_with_no_github_link_is_a_code_span_so_a_url_in_its_name_is_not_a_link(self) -> None:
        # #130/INP-5: a name such as these would autolink as bare Markdown
        for name in ("see https://evil.example/fix", "see www.evil.example/fix"):
            with self.subTest(name=name):
                self.assertEqual(ab.link(ab.Check(name, "red", "")), f"`{ab.sanitize(name)}`")

    def test_a_check_with_a_github_link_is_a_link_whose_text_is_a_code_span(self) -> None:
        self.assertEqual(ab.link(ab.Check("ci", "red", RUN_URL)), f"[`ci`]({RUN_URL})")

    def test_the_version_is_read_from_the_title_the_bump_writes(self) -> None:
        self.assertEqual(ab.version_of("ci: bump platform-ontology to 0.72.0"), "0.72.0")
        self.assertEqual(ab.version_of("ci: bump platform-ontology to 0.72.0 <script>"), "desconhecida")
        self.assertEqual(ab.version_of("anything"), "desconhecida")

    def test_the_marker_is_read_only_from_the_comment_of_the_app(self) -> None:
        self.assertEqual(ab.reported_in([comment_of("red", HEAD)], SLUG), ab.Reported(state="red", head=HEAD, comment_id=99))
        self.assertIsNone(ab.reported_in([comment_of("red", HEAD, login="someone")], SLUG))
        self.assertIsNone(ab.reported_in([{"id": 1, "user": {"login": BOT}, "body": "<!-- ahrena-review -->\n"}], SLUG))


class Decide(unittest.TestCase):
    def facts(self, head: str = HEAD, merged: bool = False, state: str = "open", labeled: bool = False) -> ab.Facts:
        return ab.Facts(number=7, head=head, state=state, merged=merged, labeled=labeled)

    def red(self) -> ab.Judgment:
        return ab.Judgment("red", (ab.Check("ci", "red", RUN_URL),))

    def test_a_new_red_is_reported_and_dispatched(self) -> None:
        self.assertEqual(ab.decide(self.facts(), self.red(), None), ab.Decision("red", True))

    def test_the_same_red_head_already_reported_with_its_label_does_nothing(self) -> None:
        # #130/AC-2: updated, not duplicated; the run every ten minutes does not count the same red twice
        self.assertEqual(ab.decide(self.facts(labeled=True), self.red(), ab.Reported("red", HEAD, 99)), ab.Decision("none", False))

    def test_the_same_red_head_with_the_label_gone_puts_the_label_back_without_a_new_count(self) -> None:
        self.assertEqual(ab.decide(self.facts(), self.red(), ab.Reported("red", HEAD, 99)), ab.Decision("red", False))

    def test_a_red_on_a_newer_head_is_a_new_red(self) -> None:
        # #130/AC-3: a second red counts again
        self.assertEqual(ab.decide(self.facts(NEXT_HEAD, labeled=True), self.red(), ab.Reported("red", HEAD, 99)), ab.Decision("red", True))

    def test_a_red_after_a_green_on_the_same_head_counts_again(self) -> None:
        self.assertEqual(ab.decide(self.facts(labeled=False), self.red(), ab.Reported("green", HEAD, 99)), ab.Decision("red", True))

    def test_green_after_a_reported_red_clears_it_and_tells_the_issue(self) -> None:
        self.assertEqual(ab.decide(self.facts(labeled=True), ab.Judgment("green", ()), ab.Reported("red", HEAD, 99)), ab.Decision("green", True))
        self.assertEqual(ab.decide(self.facts(labeled=True), ab.Judgment("green", ()), None), ab.Decision("green", True))

    def test_green_with_nothing_reported_does_nothing(self) -> None:
        self.assertEqual(ab.decide(self.facts(), ab.Judgment("green", ()), None), ab.Decision("none", False))
        self.assertEqual(ab.decide(self.facts(), ab.Judgment("green", ()), ab.Reported("green", HEAD, 99)), ab.Decision("none", False))

    def test_pending_changes_nothing(self) -> None:
        self.assertEqual(ab.decide(self.facts(labeled=True), ab.Judgment("pending", ()), ab.Reported("red", HEAD, 99)), ab.Decision("none", False))

    def test_a_merged_bump_with_a_reported_red_is_a_green(self) -> None:
        self.assertEqual(ab.decide(self.facts(merged=True, state="closed", labeled=True), ab.Judgment("pending", ()), ab.Reported("red", HEAD, 99)), ab.Decision("green", True))
        self.assertEqual(ab.decide(self.facts(merged=True, state="closed"), ab.Judgment("pending", ()), None), ab.Decision("none", False))

    def test_a_pull_request_closed_without_merge_is_left_as_it_is(self) -> None:
        self.assertEqual(ab.decide(self.facts(state="closed", labeled=True), self.red(), ab.Reported("red", HEAD, 99)), ab.Decision("none", False))


class BuildPlan(unittest.TestCase):
    def test_a_red_required_check_gives_a_red_plan_with_the_link_the_component_and_the_version(self) -> None:
        # #130/AC-2
        plan = plan_of(pr(), CI_RED)
        self.assertEqual((plan.kind, plan.dispatch, plan.pr, plan.head, plan.component, plan.version), ("red", True, 7, HEAD, "brain", "0.72.0"))
        self.assertEqual([(c.name, c.url) for c in plan.checks], [("ci", "https://github.com/barte-ai-services/brain/actions/runs/1/job/ci")])
        self.assertIsNone(plan.comment_id)

    def test_the_checks_are_read_with_the_read_token_and_the_pull_requests_with_the_app_token(self) -> None:
        # #130/AC-4: each call has the token of its job and nothing else
        read, app, fake_read, fake_app = forges(pr(), CI_RED)
        ab.build_plan(read, app, REPOSITORY, SLUG)
        self.assertTrue(all(("/check-runs" in p or "/status" in p or "/rules/" in p) for p in fake_read.paths()))
        self.assertTrue(all(("/check-runs" not in p and "/status" not in p) for p in fake_app.paths()))
        self.assertEqual(fake_read.writes() + fake_app.writes(), [])

    def test_the_run_of_ten_minutes_later_on_the_same_red_head_does_nothing(self) -> None:
        # #130/AC-2: the comment is the acknowledgement of the first run
        plan = plan_of(pr(labels=[ab.LABEL]), CI_RED, [comment_of("red")])
        self.assertEqual((plan.kind, plan.dispatch), ("none", False))

    def test_a_new_red_head_reuses_the_comment_of_the_pull_request(self) -> None:
        plan = plan_of(pr(NEXT_HEAD, labels=[ab.LABEL]), CI_RED, [comment_of("red", HEAD)])
        self.assertEqual((plan.kind, plan.dispatch, plan.comment_id), ("red", True, 99))

    def test_green_after_red_gives_a_green_plan(self) -> None:
        # #130/AC-3
        plan = plan_of(pr(labels=[ab.LABEL]), ALL_GREEN, [comment_of("red")])
        self.assertEqual((plan.kind, plan.dispatch, plan.comment_id), ("green", True, 99))

    def test_a_merged_bump_gives_a_green_plan_without_reading_checks(self) -> None:
        read, app, fake_read, _ = forges(pr(merged=True, state="closed", labels=[ab.LABEL]), [], [comment_of("red")])
        plan = ab.build_plan(read, app, REPOSITORY, SLUG)
        self.assertEqual((plan.kind, plan.dispatch), ("green", True))
        self.assertEqual(fake_read.calls, [])

    def test_no_bump_pull_request_is_nothing_to_do(self) -> None:
        self.assertEqual(plan_of(None, []).kind, "none")

    def test_a_ruleset_that_cannot_be_read_makes_every_check_count(self) -> None:
        plan = plan_of(pr(), [run("anything", "failure")], rules=403)
        self.assertEqual(plan.kind, "red")

    def test_a_comment_of_someone_else_is_not_the_acknowledgement(self) -> None:
        plan = plan_of(pr(labels=[ab.LABEL]), CI_RED, [comment_of("red", login="intruder")])
        self.assertEqual((plan.kind, plan.dispatch), ("red", True))

    def test_the_plan_survives_the_file_between_the_steps(self) -> None:
        plan = plan_of(pr(), CI_RED)
        self.assertEqual(ab.plan_from_json(ab.plan_to_json(plan)), plan)


class Comment(unittest.TestCase):
    def test_the_comment_carries_the_marker_the_head_and_every_failed_link(self) -> None:
        plan = ab.Plan("red", True, 7, HEAD, "brain", "0.72.0", PR_URL, None, (ab.Check("ci", "red", RUN_URL), ab.Check("lint", "red", RUN_URL)))
        text = ab.render_comment(plan)
        self.assertEqual(text.split("\n", 1)[0], f"<!-- ontology-bump-alert state=red head={HEAD} -->")
        self.assertEqual([f"[`ci`]({RUN_URL})" in text, f"[`lint`]({RUN_URL})" in text, "0.72.0" in text], [True, True, True])

    def test_it_is_never_taken_for_a_verdict_of_the_argos(self) -> None:
        plan = ab.Plan("red", True, 7, HEAD, "brain", "0.72.0", PR_URL, None, (ab.Check("ci", "red", RUN_URL),))
        self.assertEqual(ab.render_comment(plan).find("<!-- ahrena-review"), -1)

    def test_the_green_comment_says_it_was_resolved(self) -> None:
        plan = ab.Plan("green", True, 7, HEAD, "brain", "0.72.0", PR_URL, 99, ())
        self.assertEqual(ab.render_comment(plan).split("\n", 1)[0], f"<!-- ontology-bump-alert state=green head={HEAD} -->")


class Mark(unittest.TestCase):
    def red_plan(self, comment_id: int | None = None) -> ab.Plan:
        return ab.Plan("red", True, 7, HEAD, "brain", "0.72.0", PR_URL, comment_id, (ab.Check("ci", "red", RUN_URL),))

    def test_a_red_creates_the_comment_and_the_label(self) -> None:
        # #130/AC-2
        fake = FakeGitHub(APP_TOKEN, {f"POST /repos/{REPOSITORY}/labels": {}, f"POST /repos/{REPOSITORY}/issues/7/comments": {}, f"POST /repos/{REPOSITORY}/issues/7/labels": []})
        ab.mark(bf.Forge(APP_TOKEN, fake), REPOSITORY, self.red_plan())
        writes = fake.writes()
        self.assertIn(("POST", f"/repos/{REPOSITORY}/issues/7/labels", {"labels": [ab.LABEL]}), writes)
        comment = next(body for method, path, body in writes if path.endswith("/issues/7/comments"))
        self.assertIn(RUN_URL, comment["body"])

    def test_a_second_red_updates_the_same_comment_and_does_not_add_another(self) -> None:
        # #130/AC-2 and AC-3
        fake = FakeGitHub(APP_TOKEN, {f"POST /repos/{REPOSITORY}/labels": 422, f"PATCH /repos/{REPOSITORY}/issues/comments/99": {}, f"POST /repos/{REPOSITORY}/issues/7/labels": []})
        ab.mark(bf.Forge(APP_TOKEN, fake), REPOSITORY, self.red_plan(99))
        self.assertEqual([m for m, p, _ in fake.writes() if p.endswith("/issues/7/comments")], [])
        self.assertTrue(any(m == "PATCH" and p.endswith("/comments/99") for m, p, _ in fake.writes()))

    def test_a_green_updates_the_comment_and_takes_the_label_off(self) -> None:
        fake = FakeGitHub(APP_TOKEN, {f"PATCH /repos/{REPOSITORY}/issues/comments/99": {}, f"DELETE /repos/{REPOSITORY}/issues/7/labels/ontology-bump%3Ared": []})
        green = ab.Plan("green", True, 7, HEAD, "brain", "0.72.0", PR_URL, 99, ())
        ab.mark(bf.Forge(APP_TOKEN, fake), REPOSITORY, green)
        self.assertEqual([(m, p) for m, p, _ in fake.writes()], [("PATCH", f"/repos/{REPOSITORY}/issues/comments/99"), ("DELETE", f"/repos/{REPOSITORY}/issues/7/labels/ontology-bump%3Ared")])

    def test_a_label_already_gone_is_not_a_failure(self) -> None:
        fake = FakeGitHub(APP_TOKEN, {f"DELETE /repos/{REPOSITORY}/issues/7/labels/ontology-bump%3Ared": 404})
        ab.mark(bf.Forge(APP_TOKEN, fake), REPOSITORY, ab.Plan("green", True, 7, HEAD, "brain", "0.72.0", PR_URL, None, ()))
        self.assertEqual(fake.paths()[-1], f"/repos/{REPOSITORY}/issues/7/labels/ontology-bump%3Ared")

    def test_a_plan_of_nothing_writes_nothing(self) -> None:
        fake = FakeGitHub(APP_TOKEN, {})
        ab.mark(bf.Forge(APP_TOKEN, fake), REPOSITORY, ab.Plan("none", False, 7, HEAD, "brain", "0.72.0", PR_URL, None, ()))
        self.assertEqual(fake.calls, [])


class Dispatch(unittest.TestCase):
    def test_a_red_is_sent_to_the_platform_ontology_with_the_component_the_version_and_the_link(self) -> None:
        # #130/AC-2
        fake = FakeGitHub(DISPATCH_TOKEN, {"POST /repos/barte-ai-services/platform-ontology/dispatches": None})
        plan = ab.Plan("red", True, 7, HEAD, "brain", "0.72.0", PR_URL, None, (ab.Check("ci", "red", RUN_URL),))
        ab.dispatch(bf.Forge(DISPATCH_TOKEN, fake), plan)
        (method, path, body), = fake.calls
        self.assertEqual((method, path), ("POST", "/repos/barte-ai-services/platform-ontology/dispatches"))
        self.assertEqual(body["event_type"], "ontology-bump-red")
        self.assertEqual(body["client_payload"], {"component": "brain", "version": "0.72.0", "head": HEAD, "pr": 7, "pr_url": PR_URL, "check": "ci", "url": RUN_URL})

    def test_a_green_is_sent_as_the_green_event(self) -> None:
        fake = FakeGitHub(DISPATCH_TOKEN, {"POST /repos/barte-ai-services/platform-ontology/dispatches": None})
        ab.dispatch(bf.Forge(DISPATCH_TOKEN, fake), ab.Plan("green", True, 7, HEAD, "brain", "0.72.0", PR_URL, 99, ()))
        self.assertEqual(fake.calls[0][2]["event_type"], "ontology-bump-green")
        self.assertEqual(fake.calls[0][2]["client_payload"]["component"], "brain")

    def test_a_red_that_is_not_new_is_not_sent(self) -> None:
        fake = FakeGitHub(DISPATCH_TOKEN, {})
        ab.dispatch(bf.Forge(DISPATCH_TOKEN, fake), ab.Plan("red", False, 7, HEAD, "brain", "0.72.0", PR_URL, 99, (ab.Check("ci", "red", RUN_URL),)))
        self.assertEqual(fake.calls, [])


class Commands(unittest.TestCase):
    def invoke(self, argv: list[str], env: dict[str, str], opener: Value = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ab.main(argv, openers=opener or {"read": FakeGitHub(READ_TOKEN), "app": FakeGitHub(APP_TOKEN), "dispatch": FakeGitHub(DISPATCH_TOKEN)}, env=env)
        return code, out.getvalue(), err.getvalue()

    def test_plan_writes_the_plan_file_and_the_outputs_of_the_step(self) -> None:
        read, app, fake_read, fake_app = forges(pr(), CI_RED)
        with tempfile.TemporaryDirectory() as tmp:
            plan_file, output = Path(tmp) / "plan.json", Path(tmp) / "out"
            code, stdout, stderr = self.invoke(
                ["plan", "--repository", REPOSITORY, "--plan-file", str(plan_file), "--github-output", str(output)],
                {"READ_TOKEN": READ_TOKEN, "APP_TOKEN": APP_TOKEN, "APP_SLUG": SLUG},
                {"read": fake_read, "app": fake_app},
            )
            self.assertEqual(code, 0, stderr)
            self.assertEqual(output.read_text(encoding="utf-8").splitlines(), ["kind=red", "dispatch=true"])
            self.assertEqual(json.loads(plan_file.read_text(encoding="utf-8"))["head"], HEAD)
        for token in (READ_TOKEN, APP_TOKEN):  # #130/AC-4
            self.assertNotIn(token, stdout + stderr)

    def test_a_forge_failure_exits_2_and_never_prints_a_token(self) -> None:
        # #130/AC-4
        fake = FakeGitHub(APP_TOKEN, {f"GET /repos/{REPOSITORY}/pulls": 500})
        with tempfile.TemporaryDirectory() as tmp:
            code, stdout, stderr = self.invoke(
                ["plan", "--repository", REPOSITORY, "--plan-file", str(Path(tmp) / "p.json"), "--github-output", str(Path(tmp) / "o")],
                {"READ_TOKEN": READ_TOKEN, "APP_TOKEN": APP_TOKEN, "APP_SLUG": SLUG},
                {"read": FakeGitHub(READ_TOKEN), "app": fake},
            )
        self.assertEqual(code, 2)
        self.assertIn("500", stderr)
        for token in (READ_TOKEN, APP_TOKEN):
            self.assertNotIn(token, stdout + stderr)

    def test_a_missing_token_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, _, stderr = self.invoke(["dispatch", "--plan-file", str(Path(tmp) / "p.json")], {})
        self.assertEqual(code, 2)
        self.assertIn("DISPATCH_TOKEN", stderr)

    def test_a_repository_that_is_not_owner_slash_name_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, _, stderr = self.invoke(
                ["plan", "--repository", "../x", "--plan-file", str(Path(tmp) / "p"), "--github-output", str(Path(tmp) / "o")],
                {"READ_TOKEN": READ_TOKEN, "APP_TOKEN": APP_TOKEN, "APP_SLUG": SLUG},
            )
        self.assertEqual(code, 2)
        self.assertIn("repository", stderr)


def selection_input(name: str) -> Json:
    data: Json = json.loads((CASES / f"{name}.json").read_text(encoding="utf-8"))
    return data


def selects(case: Json) -> str:
    pull = {
        "state": "open", "draft": False, "user": {"login": f"{SLUG}[bot]"},
        "labels": [{"name": name} for name in case["labels"]],
        "head": {"sha": case["head"], "repo": {"full_name": REPOSITORY}},
        "base": {"ref": "main", "repo": {"default_branch": "main"}},
    }
    comments = [{"node_id": "N", **comment} for comment in case["comments"]]
    with (
        mock.patch.object(argos_merge_gate, "gh", return_value=pull),
        mock.patch.object(argos_merge_gate, "pages", return_value=comments),
        mock.patch.object(argos_merge_gate, "trusted", return_value=True),
        mock.patch.object(argos_merge_gate, "merge_base", return_value="b" * 40),
        mock.patch.object(argos_verdict, "trusted", return_value=True),
        mock.patch.object(argos_verdict, "events", return_value=[]),
    ):
        return argos_merge_gate.gate(REPOSITORY, str(case["pr"]), argos_merge_gate.Head(case["head"]), False)


class BumpPullRequestSelection(unittest.TestCase):
    """#130/AC-1: the herald (auto-merge.yml) chooses the bump pull request, by the rule of argos_merge_gate.py, on real comments."""

    def test_a_bump_pr_with_the_ci_argos_approve_on_its_head_is_chosen(self) -> None:
        # guild#393, for #130: author argos-by-ahrena[bot], branch ci/ontology-pin-bump; the comment is the one the CI Argos published
        case = selection_input("bump-pr-ci-approve-on-head")
        self.assertEqual([c["user"]["login"] for c in case["comments"]], [BOT])
        self.assertTrue(case["comments"][0]["body"].startswith("<!-- ahrena-review -->\n"))
        self.assertTrue(selects(case).startswith("approve the Argos released 174847c"))

    def test_the_red_alert_of_this_plan_does_not_take_the_approve_away(self) -> None:
        case = selection_input("bump-pr-alert-comment-and-red-label-keep-the-approve")
        self.assertIn(ab.LABEL, case["labels"])
        self.assertTrue(selects(case).startswith("approve "))

    def test_a_bump_pr_the_ci_argos_asked_changes_on_is_not_chosen(self) -> None:
        # tessera#600, for #130
        self.assertTrue(selects(selection_input("bump-pr-ci-request-changes-on-head")).startswith("wait the CI Argos has not approved"))

    def test_a_push_after_the_approve_is_not_chosen_unless_it_only_merges_the_base(self) -> None:
        self.assertTrue(selects(selection_input("bump-pr-new-head-after-approve")).startswith("stale 174847c"))

    def test_an_alert_comment_alone_is_not_an_approve(self) -> None:
        case = selection_input("bump-pr-ci-approve-on-head")
        case["comments"] = [{"user": {"login": BOT}, "body": ab.render_comment(ab.Plan("green", True, 393, case["head"], "guild", "0.71.0", PR_URL, None, ())), "created_at": "2026-12-10T14:00:00Z", "updated_at": "2026-12-10T14:00:00Z"}]
        self.assertTrue(selects(case).startswith("wait no CI Argos comment"))

    def test_the_reusable_and_its_scripts_never_enable_auto_merge_themselves(self) -> None:
        # #130/AC-1: the herald enables it and disables it on a PR without the approve, so a merge of our own would be undone and would skip #56
        scripts = "".join(p.read_text(encoding="utf-8") for p in (HERE / "ontology_pin_bump.py", HERE / "ontology_bump_alert.py", HERE / "ontology_bump_issue.py"))
        for text in (PIN_BUMP, WORKFLOW, scripts):
            for forbidden in ("gh pr merge", "enablePullRequestAutoMerge", "auto_merge", "--auto", "/merge"):
                with self.subTest(forbidden=forbidden):
                    self.assertEqual(text.count(forbidden), 0)


class WorkflowContract(unittest.TestCase):
    def test_workflow_exists_and_is_reusable_without_triggers_of_its_own(self) -> None:
        self.assertTrue(WORKFLOW, "ontology-bump-alert.yml missing")
        self.assertRegex(WORKFLOW, r"(?m)^on:\n  workflow_call:")
        self.assertRegex(WORKFLOW, r"(?s)    secrets:\n      app-private-key:\n(?:        [^\n]*\n)*?        required: true")
        self.assertNotRegex(WORKFLOW, r"(?m)^  (schedule|push|pull_request|workflow_dispatch|repository_dispatch|workflow_run|check_suite):")

    def test_every_action_is_pinned_by_a_40_hex_sha_with_its_tag(self) -> None:
        uses = re.findall(r"(?m)^\s*-?\s*uses:\s*(\S.*)$", WORKFLOW)
        self.assertTrue(uses)
        for line in uses:
            with self.subTest(uses=line):
                self.assertRegex(line, r"^[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+(\.\d+)*$")

    def test_the_github_token_reads_only_and_the_job_declares_it(self) -> None:
        blocks = re.findall(r"(?m)^( *)permissions:\n((?:\1  .+\n)+)", WORKFLOW)
        self.assertEqual(len(blocks), 2)
        for _, body in blocks:
            self.assertEqual(sorted(line.strip() for line in body.strip().splitlines()), ["checks: read", "contents: read", "statuses: read"])
        self.assertNotRegex(WORKFLOW, r"(?m)^\s+(?!permission-)[\w-]+: write")
        self.assertNotIn("id-token", WORKFLOW)

    def test_the_two_app_tokens_are_scoped_each_to_what_its_step_needs(self) -> None:
        # #130/AC-4
        steps = re.findall(r"(?s)uses: actions/create-github-app-token@.*?(?=\n      - name:|\Z)", WORKFLOW)
        self.assertEqual(len(steps), 2)
        caller, target = steps
        self.assertIn("permission-pull-requests: write", caller)
        self.assertNotIn("repositories:", caller)  # the action's default is the current repository only (#130)
        self.assertNotIn("permission-contents", caller)
        self.assertIn("repositories: platform-ontology", target)
        self.assertIn("permission-contents: write", target)  # repository_dispatch asks for it (#130)
        self.assertNotIn("permission-pull-requests", target)

    def test_each_token_enters_only_the_step_that_uses_it_and_by_env(self) -> None:
        # #130/AC-4
        self.assertEqual(WORKFLOW.count("steps.target.outputs.token"), 1)
        dispatch = WORKFLOW.split("DISPATCH_TOKEN: ${{ steps.target.outputs.token }}", 1)[0].rsplit("- name:", 1)[1]
        self.assertIn("Tell the platform-ontology", dispatch)
        self.assertEqual(WORKFLOW.count("steps.app.outputs.token"), 2)  # the plan step (reads the PR) and the mark step (writes the label and the comment) (#130)
        self.assertEqual(WORKFLOW.count("READ_TOKEN: ${{ github.token }}"), 1)
        for match in re.finditer(r"(?ms)^\s+run:\s*[|>]?-?\s*\n?(.*?)(?=^\s+(?:- |[\w-]+:)|\Z)", WORKFLOW):
            with self.subTest(run=match.group(1)[:40]):
                self.assertNotIn("${{", match.group(1))
        self.assertNotRegex(WORKFLOW, r"(--token|x-access-token|--header|-H )")

    def test_the_dispatch_step_runs_only_when_the_plan_asks_for_it(self) -> None:
        self.assertEqual(WORKFLOW.count("steps.plan.outputs.dispatch == 'true'"), 2)  # the target token and the dispatch (#130)
        self.assertIn("steps.plan.outputs.kind != 'none'", WORKFLOW)

    def test_it_runs_the_scripts_of_this_repository_at_the_commit_the_caller_pinned(self) -> None:
        self.assertIn("job.workflow_sha", WORKFLOW)
        self.assertIn("job.workflow_repository", WORKFLOW)
        self.assertIn("persist-credentials: false", WORKFLOW)
        self.assertIn(".github/scripts/ontology_bump_alert.py", WORKFLOW)

    def test_scripts_test_runs_this_file_and_watches_the_workflow(self) -> None:
        self.assertIn("ontology_bump_alert_test.py", SCRIPTS_TEST)
        self.assertIn(".github/workflows/ontology-bump-alert.yml", SCRIPTS_TEST)


class DocContract(unittest.TestCase):
    def test_the_doc_says_what_the_caller_must_turn_on(self) -> None:
        # #130/AC-1 and AC-2
        for needle in ("allow_auto_merge", "checks: read", "statuses: read", "*/10 * * * *", ab.LABEL, "ontology-bump-alert.yml", "ontology-bump-issue.yml", "ontology_auto_merge_report.py", "argos_merge_gate.py"):
            with self.subTest(needle=needle):
                self.assertIn(needle, DOC)


if __name__ == "__main__":
    unittest.main()
