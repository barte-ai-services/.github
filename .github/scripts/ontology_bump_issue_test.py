"""The issue per component of a red ontology bump, in the platform-ontology (barte-ai-services/.github#130; ADR-0060).

Offline: the forge is a fake injected into the script.

    python3 -m unittest discover -s .github/scripts -p ontology_bump_issue_test.py -v
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import unittest
from pathlib import Path
from typing import Any

# Test doubles carry whatever JSON the forge would return, so the shape is only known where a test reads it. (#130)
Value = Any
Json = dict[str, Value]

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))

import ontology_bump_alert as ab  # noqa: E402  (after the path insert)
import ontology_bump_forge as bf  # noqa: E402
import ontology_bump_issue as bi  # noqa: E402
from ontology_bump_alert import LABEL  # noqa: E402
from ontology_bump_alert_test import FakeGitHub  # noqa: E402

WORKFLOW_PATH = REPO / ".github" / "workflows" / "ontology-bump-issue.yml"
WORKFLOW = WORKFLOW_PATH.read_text(encoding="utf-8") if WORKFLOW_PATH.exists() else ""
SCRIPTS_TEST = (REPO / ".github" / "workflows" / "scripts-test.yml").read_text(encoding="utf-8")
TOKEN = "issue-token-secret"
TARGET = "barte-ai-services/platform-ontology"
ISSUES = f"/repos/{TARGET}/issues"
HEAD = "a" * 40
NEXT_HEAD = "b" * 40
URL = "https://github.com/barte-ai-services/brain/actions/runs/1/job/2"
PR_URL = "https://github.com/barte-ai-services/brain/pull/7"


def payload(component: str = "brain", head: str = HEAD, version: str = "0.72.0", **extra: Value) -> Json:
    return {"component": component, "version": version, "head": head, "pr": 7, "pr_url": PR_URL, "check": "ci", "url": URL, **extra}


def event(kind: str = "red", **fields: Value) -> bi.Event:
    return bi.parse_event(f"ontology-bump-{kind}", json.dumps(payload(**fields)))


def existing(component: str = "brain", count: int = 1, last: str = HEAD, state: str = "open") -> Json:
    marker = json.dumps({"component": component, "count": count, "last": last}, separators=(",", ":"))
    return {"number": 41, "state": state, "body": f"texto\n\n<!-- ontology-bump-issue {marker} -->", "title": "x", "labels": [{"name": LABEL}]}


def forge(issues: list[Json], extra: Json | None = None) -> tuple[bf.Forge, FakeGitHub]:
    routes: Json = {
        f"GET {ISSUES}": issues,
        f"POST {ISSUES}": {"number": 77},
        f"POST {ISSUES}/41/comments": {},
        f"POST {ISSUES}/77/comments": {},
        f"PATCH {ISSUES}/41": {},
        f"PATCH {ISSUES}/42": {},
        **(extra or {}),
    }
    fake = FakeGitHub(TOKEN, routes)
    return bf.Forge(TOKEN, fake), fake


def state_of(body: str) -> Json:
    match = re.search(r"<!-- ontology-bump-issue (\{.*?\}) -->", body)
    assert match, body
    parsed: Json = json.loads(match.group(1))
    return parsed


class ParseEvent(unittest.TestCase):
    def test_a_valid_payload_becomes_an_event(self) -> None:
        got = event()
        self.assertEqual((got.kind, got.component, got.version, got.head, got.url), ("red", "brain", "0.72.0", HEAD, URL))

    def test_a_payload_that_is_not_data_of_ours_is_refused(self) -> None:
        # the dispatch is data: whoever can write the repository can send it (#130)
        bad = [
            ("ontology-bump-red", "not json"),
            ("ontology-bump-red", json.dumps(payload(component="Bad Name"))),
            ("ontology-bump-red", json.dumps(payload(component="a-->b"))),
            ("ontology-bump-red", json.dumps(payload(head="zz"))),
            ("ontology-bump-red", json.dumps(payload(version="1;rm"))),
            ("ontology-bump-red", json.dumps(payload(pr_url="javascript:alert(1)"))),
            ("something-else", json.dumps(payload())),
        ]
        for event_type, text in bad:
            with self.subTest(event_type=event_type, text=text[:40]):
                with self.assertRaises(bi.EventError) as raised:
                    bi.parse_event(event_type, text)
                self.assertEqual(type(raised.exception), bi.EventError)

    def test_a_link_that_is_not_github_is_dropped_and_the_red_is_kept(self) -> None:
        # #130/REL-4: the red counts without the link
        self.assertEqual(event(url="https://evil.example/x").url, "")

    def test_a_red_with_no_pr_link_is_still_refused(self) -> None:
        with self.assertRaises(bi.EventError):
            event(pr_url="")

    def test_the_check_name_is_made_safe_for_markdown(self) -> None:
        got = event(check="ci`\n<!-- x --> [a](b)")
        for bad in ("`", "\n", "<", "[", "]"):
            self.assertEqual(bad in got.check, False)


class Red(unittest.TestCase):
    def test_a_failed_status_with_no_target_url_is_counted_from_the_alert_to_the_issue(self) -> None:
        # #130/REL-4: the alert sends url="" for it; the red must still file and count
        statuses = [{"context": "legacy-ci", "state": "failure", "target_url": None}]
        judgment = ab.judge(ab.checks_of([], statuses), frozenset())
        plan = ab.Plan("red", True, 7, HEAD, "brain", "0.72.0", PR_URL, None, judgment.failed)
        sender = FakeGitHub(TOKEN, {"POST /repos/barte-ai-services/platform-ontology/dispatches": None})
        ab.dispatch(bf.Forge(TOKEN, sender), plan)
        sent = sender.calls[0][2]
        self.assertEqual(sent["client_payload"]["url"], "")
        got = bi.parse_event(sent["event_type"], json.dumps(sent["client_payload"]))
        client, fake = forge([])
        self.assertEqual(bi.track_red(client, got), "#77: red 1 of brain")
        created = next(body for method, path, body in fake.calls if method == "POST" and path == ISSUES)
        comment = next(body for method, path, body in fake.calls if path == f"{ISSUES}/77/comments")
        for text in (created["body"], comment["body"]):
            self.assertIn("`legacy-ci`", text)
            self.assertNotIn("](", text.replace(f"({PR_URL})", ""))

    def test_the_first_red_of_a_component_creates_the_issue_with_the_component_the_version_and_the_link(self) -> None:
        # #130/AC-2
        client, fake = forge([])
        bi.track(client, event())
        method, path, body = next(call for call in fake.calls if call[0] == "POST" and call[1] == ISSUES)
        self.assertIn("brain", body["title"])
        self.assertIn(LABEL, body["labels"])
        self.assertEqual(body["type"], "Task")
        for text in ("brain", "0.72.0", URL, PR_URL):
            self.assertIn(text, body["body"])
        self.assertEqual(state_of(body["body"]), {"component": "brain", "count": 1, "last": HEAD})
        self.assertIn("Vermelhos contados:** 1", body["body"])
        self.assertTrue(any(path == f"{ISSUES}/77/comments" for _, path, _ in fake.calls))

    def test_a_second_red_of_the_component_updates_the_same_issue_and_counts_it(self) -> None:
        # #130/AC-3: one issue per component, each red counted
        client, fake = forge([existing(count=1, last=HEAD)])
        bi.track(client, event(head=NEXT_HEAD, version="0.73.0"))
        self.assertEqual([call for call in fake.calls if call[0] == "POST" and call[1] == ISSUES], [])
        patch = next(body for method, path, body in fake.calls if method == "PATCH" and path == f"{ISSUES}/41")
        self.assertEqual(state_of(patch["body"]), {"component": "brain", "count": 2, "last": NEXT_HEAD})
        self.assertIn("0.73.0", patch["body"])
        self.assertIn("Vermelhos contados:** 2", patch["body"])
        self.assertEqual(patch["state"], "open")
        self.assertTrue(any(path == f"{ISSUES}/41/comments" for _, path, _ in fake.calls))

    def test_the_same_red_head_sent_twice_is_counted_once(self) -> None:
        client, fake = forge([existing(count=3, last=HEAD)])
        bi.track(client, event(head=HEAD))
        self.assertEqual([call for call in fake.calls if call[0] != "GET"], [])

    def test_a_red_after_a_green_reopens_the_same_issue_and_keeps_counting(self) -> None:
        client, fake = forge([existing(count=2, last="", state="closed")])
        bi.track(client, event(head=HEAD))
        patch = next(body for method, path, body in fake.calls if method == "PATCH")
        self.assertEqual((patch["state"], state_of(patch["body"])["count"]), ("open", 3))
        self.assertEqual([call for call in fake.calls if call[0] == "POST" and call[1] == ISSUES], [])

    def test_the_issue_of_another_component_and_a_pull_request_are_not_the_issue(self) -> None:
        other = {**existing(component="loom"), "number": 42}
        pull = {**existing(), "number": 43, "pull_request": {"url": "x"}}
        client, fake = forge([other, pull])
        bi.track(client, event())
        self.assertTrue(any(method == "POST" and path == ISSUES for method, path, _ in fake.calls))

    def test_the_lookup_reads_by_label_in_every_state(self) -> None:
        client, fake = forge([])
        bi.track(client, event())
        self.assertTrue(fake.paths()[0] == ISSUES)


class Green(unittest.TestCase):
    def test_the_next_green_closes_the_issue_and_keeps_the_count(self) -> None:
        # #130/AC-3
        client, fake = forge([existing(count=4, last=HEAD)])
        bi.track(client, event("green"))
        patch = next(body for method, path, body in fake.calls if method == "PATCH")
        self.assertEqual((patch["state"], patch["state_reason"]), ("closed", "completed"))
        self.assertEqual(state_of(patch["body"]), {"component": "brain", "count": 4, "last": ""})
        self.assertIn("Vermelhos contados:** 4", patch["body"])
        self.assertTrue(any(path == f"{ISSUES}/41/comments" for _, path, _ in fake.calls))

    def test_the_closed_issue_keeps_the_link_of_the_last_red(self) -> None:
        client, fake = forge([{**existing(count=2), "body": existing(count=2)["body"].replace("texto", f"- **Último check vermelho:** [ci]({URL})\n")}])
        bi.track(client, event("green", version="0.73.0"))
        patch = next(body for method, path, body in fake.calls if method == "PATCH")
        self.assertIn(f"[ci]({URL})", patch["body"])
        self.assertIn("resolvido", patch["body"])
        self.assertNotIn("[]()", patch["body"])

    def test_a_green_with_no_open_issue_does_nothing(self) -> None:
        for issues in ([], [existing(state="closed")]):
            with self.subTest(issues=len(issues)):
                client, fake = forge(issues)
                bi.track(client, event("green"))
                self.assertEqual([call for call in fake.calls if call[0] != "GET"], [])


class Commands(unittest.TestCase):
    def invoke(self, env: dict[str, str], opener: Value = None) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = bi.main([], opener=opener, env=env)
        return code, out.getvalue() + err.getvalue()

    def env(self, **extra: str) -> dict[str, str]:
        return {"GH_TOKEN": TOKEN, "REPOSITORY": TARGET, "EVENT_TYPE": "ontology-bump-red", "PAYLOAD": json.dumps(payload()), **extra}

    def test_it_files_the_issue_and_prints_no_token(self) -> None:
        # #130/AC-4
        _, fake = forge([])
        code, output = self.invoke(self.env(), fake)
        self.assertEqual(code, 0, output)
        self.assertNotIn(TOKEN, output)
        for _, _, body in fake.calls:
            self.assertNotIn(TOKEN, json.dumps(body))

    def test_a_forge_failure_exits_2_without_the_token(self) -> None:
        # #130/AC-4
        fake = FakeGitHub(TOKEN, {f"GET {ISSUES}": 500})
        code, output = self.invoke(self.env(), fake)
        self.assertEqual(code, 2)
        self.assertIn("500", output)
        self.assertNotIn(TOKEN, output)

    def test_a_dispatch_that_is_not_ours_exits_2_and_writes_nothing(self) -> None:
        _, fake = forge([])
        code, output = self.invoke(self.env(PAYLOAD=json.dumps(payload(component="Bad Name"))), fake)
        self.assertEqual(code, 2)
        self.assertEqual(fake.calls, [])

    def test_it_files_issues_only_in_the_platform_ontology(self) -> None:
        _, fake = forge([])
        code, output = self.invoke(self.env(REPOSITORY="barte-ai-services/brain"), fake)
        self.assertEqual(code, 2)
        self.assertIn("platform-ontology", output)
        self.assertEqual(fake.calls, [])

    def test_a_missing_token_exits_2(self) -> None:
        env = self.env()
        del env["GH_TOKEN"]
        self.assertEqual(self.invoke(env)[0], 2)


class WorkflowContract(unittest.TestCase):
    def test_workflow_exists_and_is_reusable_without_triggers_of_its_own(self) -> None:
        self.assertTrue(WORKFLOW, "ontology-bump-issue.yml missing")
        self.assertRegex(WORKFLOW, r"(?m)^on:\n  workflow_call:")
        self.assertNotRegex(WORKFLOW, r"(?m)^  (schedule|push|pull_request|workflow_dispatch|repository_dispatch|workflow_run):")

    def test_the_job_has_the_permission_to_write_issues_and_nothing_else_to_write(self) -> None:
        blocks = re.findall(r"(?m)^( *)permissions:\n((?:\1  .+\n)+)", WORKFLOW)
        self.assertEqual(len(blocks), 2)
        for _, body in blocks:
            self.assertEqual(sorted(line.strip() for line in body.strip().splitlines()), ["contents: read", "issues: write"])
        self.assertNotRegex(WORKFLOW, r"(?m)^    secrets:")  # no secret and no key: the token is the workflow's own (#130)
        self.assertNotIn("create-github-app-token", WORKFLOW)

    def test_every_action_is_pinned_by_a_40_hex_sha_with_its_tag(self) -> None:
        for line in re.findall(r"(?m)^\s*-?\s*uses:\s*(\S.*)$", WORKFLOW):
            with self.subTest(uses=line):
                self.assertRegex(line, r"^[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+(\.\d+)*$")

    def test_the_event_and_the_token_reach_the_script_by_env_only(self) -> None:
        # #130/AC-4
        for needle in ("GH_TOKEN: ${{ github.token }}", "EVENT_TYPE: ${{ github.event.action }}", "PAYLOAD: ${{ toJSON(github.event.client_payload) }}", "REPOSITORY: ${{ github.repository }}"):
            with self.subTest(needle=needle):
                self.assertIn(needle, WORKFLOW)
        for match in re.finditer(r"(?ms)^\s+run:\s*[|>]?-?\s*\n?(.*?)(?=^\s+(?:- |[\w-]+:)|\Z)", WORKFLOW):
            self.assertNotIn("${{", match.group(1))

    def test_one_run_per_component_at_a_time_so_two_reds_do_not_open_two_issues(self) -> None:
        self.assertIn("group: ontology-bump-issue-${{ github.event.client_payload.component }}", WORKFLOW)
        self.assertIn("cancel-in-progress: false", WORKFLOW)

    def test_it_runs_the_script_of_this_repository_at_the_commit_the_caller_pinned(self) -> None:
        self.assertIn("job.workflow_sha", WORKFLOW)
        self.assertIn("persist-credentials: false", WORKFLOW)
        self.assertIn(".github/scripts/ontology_bump_issue.py", WORKFLOW)

    def test_scripts_test_runs_this_file(self) -> None:
        self.assertIn("ontology_bump_issue_test.py", SCRIPTS_TEST)


if __name__ == "__main__":
    unittest.main()
