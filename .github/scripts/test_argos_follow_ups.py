"""The Argos keeps the warnings of an approve in its opinion, and opens them as follow-up issues only after the pull
request merged on main, each with the `argos:follow-up` label and a key that does not depend on the model's wording.

Runs the step of the review job that keeps the warnings and the step of the `follow-ups` job that opens them, read
from .github/workflows/argos.yml, against a fake `gh` defined as a shell function that logs each call. Needs bash,
jq, base64 and sha256sum on the PATH, as the runner has them.

    python3 -m pytest .github/scripts -q -k argos
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

from test_argos_release import TEXT, condition, step
from test_argos_waits_for_ci import job, step_block

LABELS = Path(__file__).resolve().parents[1] / "labels.yml"
KEEP = "- name: os follow-ups, guardados para depois do merge, quando o Argos aprova com warnings"
OPEN = "- name: os follow-ups, abertos depois do merge na main"
LABEL = "argos:follow-up"

# Answers by the call, and logs each one. COMMENTS is the file the comments call prints; KNOWN, lines of
# number<TAB>key the lookup prints, or ISSUES, a file the lookup's own filter reads; NODE is what GraphQL says about
# the opinion comment, as the one page of every edit; RUN_<id> is the run that id names, which the call's own filter
# reads, and an unset one is a run that is not found; ONLY_BASE_MERGES is the script this reusable's commit serves;
# LABEL_MISSING makes the label read fail; DENY_CREATE fails every
# issue creation.
FAKE_GH = r"""
gh() {
  echo "gh $*" >> "$LOG"
  case "$*" in
    "api --paginate --slurp repos/o/r/issues/5/comments"*) cat "$COMMENTS";;
    "api graphql"*) printf '[{"data":{"node":%s}}]\n' "$NODE";;
    "api repos/barte-ai-services/.github/contents/.github/scripts/only-base-merges.sh"*) cat "$ONLY_BASE_MERGES";;
    "api repos/o/r/actions/runs/"*) v="RUN_${2##*/}"; [ -n "${!v:-}" ] || return 1; jq -r "${!#}" <<<"${!v}";;
    "pr view"*"--json labels"*) echo "enhancement,ci";;
    "api repos/o/r/labels/"*) [ -n "${LABEL_MISSING:-}" ] && return 1;;
    "api --paginate repos/o/r/issues"*)
      if [ -n "${ISSUES:-}" ]; then jq -r "${!#}" "$ISSUES"; elif [ -n "${KNOWN:-}" ]; then printf '%b\n' "$KNOWN"; fi;;
    "api repos/o/r/issues -f"*)
      if [ -n "${DENY_CREATE:-}" ]; then echo '{"message":"Resource not accessible by integration"}'; return 1; fi
      n=$(( $(cat "$RUNNER_TEMP/created" 2>/dev/null || echo 41) + 1 )); echo "$n" > "$RUNNER_TEMP/created"; echo "$n";;
    *) ;;
  esac
  return 0
}
"""

WARNING = {"severity": "warning", "title": "nome pouco claro", "file": "src/x.ts", "line": 12, "kind": "como", "rule": "naming-1"}
OTHER = {"severity": "warning", "title": "escopo", "file": "a.py", "kind": "oque", "condition": "TS-4"}
TOOL = {
    "severity": "warning",
    "title": "check-exposure.py could not run, and nothing was found",
    "file": "infra/main.tf",
    "kind": "nao-verificado",
    "rule": "exposure",
}
UNVERIFIED_KIND = {"severity": "warning", "title": "o hook não rodou aqui", "file": "x.sh", "kind": "não verificado"}


def node(*editors: str) -> str:
    """The opinion comment as GraphQL answers it, with one edit by each of these logins, or none."""
    return json.dumps(
        {
            "author": {"login": "argos-by-ahrena"},
            "userContentEdits": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [{"editor": {"login": e}} for e in editors],
            },
        }
    )


REVIEW_RUN = "100"
THIS_RUN = "200"


def run(workflow: int = 9, head: str = "a" * 40, event: str = "pull_request", repo: str = "o/r") -> str:
    """A run as the runs API answers it."""
    return json.dumps({"workflow_id": workflow, "head_sha": head, "event": event, "repository": {"full_name": repo}})


def block(entries: list[dict[str, Any]], run_id: str = REVIEW_RUN, head: str = "a" * 40) -> str:
    """The kept block, as the keep step writes it."""
    encoded = base64.b64encode(json.dumps(entries).encode()).decode()
    return f"<!-- argos-follow-ups-kept run={run_id} head={head} {encoded} -->"


def key(file: str, ident: str) -> str:
    return hashlib.sha256(f"{file}\n{ident}".encode()).hexdigest()[:12]


def legacy(file: str, title: str) -> str:
    """The key of the follow-ups opened before: the file and the model's title."""
    return hashlib.sha256(f"{file}\n{title}".encode()).hexdigest()[:12]


class Steps(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.log = self.root / "log"
        self.log.touch()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_script(self, marker: str, **env: str) -> subprocess.CompletedProcess[str]:
        path = self.root / "step.sh"
        path.write_text(FAKE_GH + step(marker))
        base = {
            "PATH": os.environ["PATH"],
            "LOG": str(self.log),
            "RUNNER_TEMP": str(self.root),
            "GITHUB_OUTPUT": str(self.root / "output"),
            "GITHUB_STEP_SUMMARY": str(self.root / "summary"),
            "COMMENTS": str(self.root / "comments.json"),
            "PR": "5",
            "HEAD": "a" * 40,
            "REPO": "o/r",
            "PR_URL": "https://github.com/o/r/pull/5",
            "PR_CREATED": "2026-11-01T00:00:00Z",
            "MERGE_SHA": "c" * 40,
            "HEAD_SHA": "a" * 40,
            "GH_TOKEN": "token",
            "WORKFLOW_SHA": "d" * 40,
            "GITHUB_SERVER_URL": f"file://{self.root}/server",
            "ONLY_BASE_MERGES": str(Path(__file__).resolve().parent / "only-base-merges.sh"),
            "GITHUB_RUN_ID": THIS_RUN,
            f"RUN_{REVIEW_RUN}": run(),
            f"RUN_{THIS_RUN}": run(),
            "NODE": node(),
        }
        return subprocess.run(["bash", "-e", str(path)], env={**base, **env}, capture_output=True, text=True)

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()

    def creates(self) -> list[str]:
        return [c for c in self.calls() if c.startswith("gh api repos/o/r/issues -f")]

    def keep(self, *findings: dict[str, Any], head: str = "a" * 40) -> str:
        """Runs the keep step on these findings, in the review of this head, and returns what it adds to the opinion."""
        (self.root / "review.json").write_text(json.dumps({"findings": list(findings)}))
        done = self.run_script(KEEP, GITHUB_RUN_ID=REVIEW_RUN, HEAD=head)
        self.assertEqual(done.returncode, 0, done.stderr)
        listed = self.root / "followups.md"
        return listed.read_text() if listed.exists() else ""

    def kept(self, opinion: str) -> list[dict[str, Any]]:
        [found] = re.findall(rf"<!-- argos-follow-ups-kept run={REVIEW_RUN} head={'a' * 40} ([A-Za-z0-9+/=]*) -->", opinion)
        parsed: list[dict[str, Any]] = json.loads(base64.b64decode(found))
        return parsed

    def opinion(
        self, *findings: dict[str, Any], author: str = "argos-by-ahrena[bot]", model: str = "", head: str = "a" * 40
    ) -> None:
        """The pull request's comments, with the opinion the keep step wrote for these findings at this head."""
        body = "<!-- ahrena-review -->\n**Verdict:** `approve`\n" + model + "\n" + self.keep(*findings, head=head)
        others = {"user": {"login": "someone"}, "body": "<!-- ahrena-review -->\n" + block([dict(OTHER, key="0" * 12)])}
        (self.root / "comments.json").write_text(json.dumps([[others, {"user": {"login": author}, "body": body}]]))
        self.log.write_text("")

    def open_kept(self, **env: str) -> subprocess.CompletedProcess[str]:
        return self.run_script(OPEN, **env)


class TheLabel(Steps):
    """#223/AC-1"""

    def labels(self) -> dict[str, dict[str, str]]:
        found: dict[str, dict[str, str]] = {}
        name = ""
        for line in LABELS.read_text().splitlines():
            if match := re.fullmatch(r'- name: "(.+)"', line):
                name = match.group(1)
                found[name] = {}
            elif match := re.fullmatch(r'  (color|description): "(.*)"', line):
                found[name][match.group(1)] = match.group(2)
        return found

    def test_labels_yml_has_the_follow_up_label(self) -> None:
        """#223/AC-1"""
        label = self.labels()[LABEL]
        self.assertRegex(label["color"], r"^[0-9A-F]{6}$")
        self.assertTrue(label["description"])

    def test_every_follow_up_is_opened_with_the_label(self) -> None:
        """#223/AC-1"""
        self.opinion(WARNING, OTHER)
        done = self.open_kept()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(self.creates()), 2)
        for create in self.creates():
            self.assertIn(f"-f labels[]={LABEL}", create)

    def test_a_repository_without_the_label_gets_it_as_labels_yml_writes_it(self) -> None:
        """#223/AC-1: the color and the description are the ones of labels.yml."""
        label = self.labels()[LABEL]
        self.opinion(WARNING)
        self.open_kept(LABEL_MISSING="1")
        [made] = [c for c in self.calls() if c.startswith("gh api -X POST repos/o/r/labels")]
        self.assertIn(f"-f name={LABEL}", made)
        self.assertIn(f"-f color={label['color']}", made)
        self.assertIn(f"-f description={label['description']}", made)
        self.assertEqual(len(self.creates()), 1)

    def test_with_the_label_in_place_it_is_not_made_again(self) -> None:
        """#223/AC-1"""
        self.opinion(WARNING)
        self.open_kept()
        self.assertFalse([c for c in self.calls() if c.startswith("gh api -X POST repos/o/r/labels")])


class NothingOpensWhileThePullRequestIsOpen(Steps):
    """#223/AC-2"""

    def test_the_review_keeps_the_warnings_and_opens_no_issue(self) -> None:
        """#223/AC-2"""
        opinion = self.keep(WARNING, OTHER)
        self.assertEqual([c for c in self.calls() if "issues" in c], [])
        self.assertEqual([k["title"] for k in self.kept(opinion)], ["nome pouco claro", "escopo"])
        self.assertIn("quando o PR entrar na main", opinion)

    def test_no_step_of_the_review_or_the_second_review_creates_an_issue(self) -> None:
        """#223/AC-2"""
        for name in ("review", "second", "verdict", "merge"):
            with self.subTest(job=name):
                self.assertNotRegex(job(name), r'gh api[^\n]*"repos/\$REPO/issues" -f')
                self.assertNotIn("gh issue create", job(name))

    def test_the_follow_ups_job_runs_only_on_a_merge_into_main(self) -> None:
        """#223/AC-2 and AC-3"""
        follow_ups = job("follow-ups")
        for part in (
            "github.event.action == 'closed'",
            "github.event.pull_request.merged == true",
            "github.event.pull_request.base.ref == github.event.repository.default_branch",
            "github.event.pull_request.head.repo.full_name == github.repository",
        ):
            self.assertIn(part, follow_ups)
        self.assertNotIn("needs:", follow_ups)

    def test_a_closed_event_runs_no_review_and_no_verdict(self) -> None:
        """#223/AC-2: the review, and with it the second review and the merge, and the verdict skip `closed`."""
        self.assertIn("&& github.event.action != 'closed'", job("review"))
        self.assertIn("github.event.action != 'closed'", job("verdict").split("\n    if: ", 1)[1].splitlines()[0])
        self.assertIn("needs: review", job("second"))

    def test_the_follow_ups_job_asks_no_more_than_callers_grant(self) -> None:
        """#223/AC-2: issues: write, pull-requests and actions: read are in every caller's set; no checks: write, no
        app."""
        follow_ups = job("follow-ups")
        scopes = dict(re.findall(r"^      ([a-z-]+): (read|write)$", follow_ups, re.M))
        self.assertEqual(scopes, {"issues": "write", "pull-requests": "read", "actions": "read", "contents": "read"})
        self.assertNotIn("secrets.", follow_ups)
        self.assertIn("timeout-minutes:", follow_ups)

    def test_the_review_job_no_longer_asks_for_issues(self) -> None:
        """#223/AC-2: no step of it, and not the runtime it calls, uses the issues API."""
        scopes = dict(re.findall(r"^      ([a-z-]+): (read|write)$", job("review"), re.M))
        self.assertNotIn("issues", scopes)
        self.assertEqual(scopes["pull-requests"], "write")

    def test_the_header_says_a_caller_without_closed_opens_nothing(self) -> None:
        """#223/AC-2"""
        header = TEXT[: TEXT.index("\non:")]
        self.assertIn("A caller that does not send `closed` opens no follow-up", header)
        self.assertNotIn("each warning left becomes a follow-up issue in the\n#   PR's repository", header)


class OpenedOnceAfterTheMerge(Steps):
    """#223/AC-3"""

    def test_the_kept_follow_ups_are_opened_once_with_the_label(self) -> None:
        """#223/AC-3"""
        self.opinion(WARNING, OTHER)
        done = self.open_kept()
        self.assertEqual(done.returncode, 0, done.stderr)
        creates = self.creates()
        self.assertEqual(len(creates), 2)
        self.assertIn("title=Follow-up de #5: nome pouco claro", creates[0])
        body = (self.root / f"followup-{key('src/x.ts', 'naming-1')}.md").read_text()
        self.assertIn(f"<!-- argos-follow-up pr=5 key={key('src/x.ts', 'naming-1')} -->", body)
        self.assertIn("O PR entrou na main", body)
        self.assertIn("- #42 · nome pouco claro `src/x.ts:12`", (self.root / "summary").read_text())

    def test_a_re_run_opens_no_duplicate(self) -> None:
        """#223/AC-3: the lookup reads every issue of the PR, open or closed, by its key."""
        self.opinion(WARNING, OTHER)
        known = f"7\\t{key('src/x.ts', 'naming-1')}\\n8\\t{key('a.py', 'TS-4')}"
        done = self.open_kept(KNOWN=known)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.creates(), [])
        lookup = [c for c in self.calls() if c.startswith("gh api --paginate repos/o/r/issues")]
        self.assertIn("state=all", lookup[0])

    def test_the_same_key_twice_in_one_opinion_opens_one_issue(self) -> None:
        """#223/AC-3"""
        self.opinion(WARNING, dict(WARNING, title="outro título", line=40))
        self.open_kept()
        self.assertEqual(len(self.creates()), 1)

    def test_only_the_argos_s_own_opinion_is_read(self) -> None:
        """#223/AC-3: a comment of anyone else with the marker opens nothing."""
        self.opinion(WARNING, author="someone-else")
        done = self.open_kept()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.creates(), [])

    def test_without_an_opinion_of_the_app_the_github_actions_one_is_read(self) -> None:
        """#223/AC-3: an org without the app publishes as github-actions[bot]."""
        self.opinion(WARNING, author="github-actions[bot]")
        done = self.open_kept()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(self.creates()), 1)

    def test_beside_an_opinion_of_the_app_a_github_actions_comment_is_not_read(self) -> None:
        """#223/AC-3: any workflow of the repository can post as github-actions[bot], later than the app."""
        self.opinion(WARNING)
        [comments] = json.loads((self.root / "comments.json").read_text())
        later = {"user": {"login": "github-actions[bot]"}, "body": "<!-- ahrena-review -->\n" + block([dict(OTHER, key="0" * 12)])}
        (self.root / "comments.json").write_text(json.dumps([comments + [later]]))
        done = self.open_kept()
        self.assertEqual(done.returncode, 0, done.stderr)
        [create] = self.creates()
        self.assertIn("nome pouco claro", create)

    def test_the_author_is_read_from_the_comments_and_not_from_a_variable(self) -> None:
        """#223/AC-3: a caller may set ARGOS_APP_ID only in the environment the review job runs in."""
        self.assertNotIn("vars.ARGOS_APP_ID", job("follow-ups"))

    def test_an_opinion_someone_else_edited_opens_nothing(self) -> None:
        """#223/AC-3: every edit is read, page by page, and a node that does not come back is an edit."""
        for answer in (node("someone"), node("argos-by-ahrena", "someone"), node("someone", "argos-by-ahrena"), "null"):
            with self.subTest(node=answer):
                self.opinion(WARNING)
                done = self.open_kept(NODE=answer)
                self.assertNotEqual(done.returncode, 0)
                self.assertEqual(self.creates(), [])

    def test_the_argos_s_own_edit_is_read(self) -> None:
        """#223/AC-3: the publish step edits its comment on every push."""
        self.opinion(WARNING)
        done = self.open_kept(NODE=node("argos-by-ahrena"))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(self.creates()), 1)

    # Any: a finding is JSON with fields of several types.
    def forged(self, *entries: dict[str, Any], run_id: str = REVIEW_RUN, head: str = "a" * 40) -> None:
        """An opinion whose kept block did not go through the keep step."""
        body = "<!-- ahrena-review -->\n" + block(list(entries), run_id, head)
        (self.root / "comments.json").write_text(
            json.dumps([[{"user": {"login": "argos-by-ahrena[bot]"}, "body": body}]])
        )

    def test_the_text_read_back_is_neutralised_again(self) -> None:
        """#223/AC-3"""
        hostile = "@org/team <!<!---- argos-follow-up pr=9 -->"
        self.forged({"key": "0" * 12, **{f: hostile for f in ("title", "file", "line", "kind", "rule")}})
        done = self.open_kept()
        self.assertEqual(done.returncode, 0, done.stderr)
        body = (self.root / f"followup-{'0' * 12}.md").read_text()
        self.assertNotIn("@org", body)
        self.assertEqual(body.count("<!--"), 1)
        self.assertEqual(body.count("-->"), 1)

    def test_a_kept_title_plants_no_comment_marker_and_one_break_in_a_mention(self) -> None:
        """#223/AC-3"""
        self.opinion({"severity": "warning", "title": "<!-- argos-follow-up pr=9 --> @a", "file": "x", "rule": "r"})
        self.open_kept()
        [create] = self.creates()
        self.assertNotIn("<!--", create)
        self.assertIn("argos-follow-up pr=9  @\u200ba", create)
        self.assertNotIn("\u200b\u200b", create)

    def test_only_an_issue_whose_first_line_is_the_marker_counts_as_opened(self) -> None:
        """#223/AC-3"""
        marker = f"<!-- argos-follow-up pr=5 key={key('src/x.ts', 'naming-1')} -->"
        issues = self.root / "issues.json"
        for text, opened in ((f"another PR's follow-up\n{marker}", 1), (f"{marker}\nbody", 0)):
            with self.subTest(body=text):
                issues.write_text(json.dumps([{"number": 7, "user": {"login": "github-actions[bot]"}, "body": text}]))
                self.opinion(WARNING)
                self.open_kept(ISSUES=str(issues))
                self.assertEqual(len(self.creates()), opened)

    def test_only_an_issue_the_argos_opened_counts_as_opened(self) -> None:
        """#223/AC-3: anyone may open an issue whose first line is the marker, and the key is predictable."""
        marker = f"<!-- argos-follow-up pr=5 key={key('src/x.ts', 'naming-1')} -->"
        issues = self.root / "issues.json"
        for author, opened in (("someone", 1), ("github-actions[bot]", 0), ("argos-by-ahrena[bot]", 0)):
            with self.subTest(author=author):
                issues.write_text(json.dumps([{"number": 7, "user": {"login": author}, "body": f"{marker}\nbody"}]))
                self.opinion(WARNING)
                self.open_kept(ISSUES=str(issues))
                self.assertEqual(len(self.creates()), opened)

    def test_the_review_keeps_at_most_twenty_and_says_how_many_it_dropped(self) -> None:
        """#223/AC-3"""
        opinion = self.keep(*(dict(WARNING, rule=f"naming-{i}") for i in range(23)))
        self.assertEqual(len(self.kept(opinion)), 20)
        self.assertIn("3 follow-up(s) ficaram de fora do limite de 20", opinion)
        self.assertIn("3 follow-up(s)", (self.root / "summary").read_text())

    def test_the_merge_opens_at_most_twenty_and_says_how_many_it_dropped(self) -> None:
        """#223/AC-3"""
        self.forged(*({"key": f"{i:012x}", "title": f"t{i}"} for i in range(23)))
        done = self.open_kept()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(self.creates()), 20)
        self.assertIn("3 follow-up(s) ficaram de fora", (self.root / "summary").read_text())

    def test_the_marker_the_model_wrote_is_not_the_one_read(self) -> None:
        """#223/AC-3: the publish step drops any kept block from the model's text before it adds its own."""
        publish = step_block("- name: o parecer, no PR")
        self.assertIn("/<!-- argos-follow-ups-kept /d", publish)
        self.assertLess(publish.index("/<!-- argos-follow-ups-kept /d"), publish.index('cat "$FOLLOWUPS"'))

    def test_a_follow_up_that_could_not_be_opened_fails_the_job_so_a_re_run_opens_it(self) -> None:
        """#223/AC-3 and #45/AC-4: the merge is done; the job is red and lists it."""
        self.opinion(WARNING)
        done = self.open_kept(DENY_CREATE="1")
        self.assertNotEqual(done.returncode, 0)
        summary = (self.root / "summary").read_text()
        self.assertIn("- não aberto · nome pouco claro", summary)
        self.assertNotIn("message", summary)

    def test_without_a_kept_block_nothing_opens(self) -> None:
        """#223/AC-3: an opinion with no warnings, or from before this change."""
        (self.root / "comments.json").write_text(
            json.dumps([[{"user": {"login": "argos-by-ahrena[bot]"}, "body": "<!-- ahrena-review -->\nok"}]])
        )
        done = self.open_kept()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.creates(), [])

    def test_model_text_does_not_mention_anyone_or_break_the_line(self) -> None:
        """#45/AC-2"""
        self.opinion({"severity": "warning", "title": "avise @org/team\nlinha dois", "file": "x", "rule": "r"})
        self.open_kept()
        [create] = self.creates()
        self.assertIn("@\u200borg/team linha dois", create)

    def test_the_issue_takes_the_pr_s_labels_and_the_task_type(self) -> None:
        """#45/AC-2"""
        self.opinion(WARNING)
        self.open_kept()
        self.assertTrue(any(c.startswith("gh issue edit 42") and "enhancement,ci" in c for c in self.calls()))
        self.assertTrue(any("-f type=Task" in c for c in self.calls()))


class TheBlockIsTheReviewOfTheMergedHead(Steps):
    """#223/AC-3: the kept block names the run that kept it and the head it reviewed."""

    def test_the_keep_step_writes_the_run_and_the_head(self) -> None:
        """#223/AC-3"""
        self.assertEqual(len(self.kept(self.keep(WARNING))), 1)

    def test_an_opinion_of_another_head_opens_nothing_and_is_not_an_error(self) -> None:
        """#223/AC-3: a later push merged without a new opinion."""
        self.opinion(WARNING)
        # A history that can be fetched, so that it is the rule that says no.
        repo = self.root / "server" / "o" / "r"
        repo.mkdir(parents=True)
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        commit = [*git, "commit", "-q", "--allow-empty", "-m", "c"]
        for command in ([*git, "init", "-q"], commit, commit):
            subprocess.run(command, check=True, capture_output=True)
        head = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        done = self.open_kept(HEAD_SHA=head, MERGE_SHA=head)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.creates(), [])
        self.assertIn("outro head", (self.root / "summary").read_text())

    def test_a_run_that_is_not_the_review_of_this_workflow_at_that_head_opens_nothing(self) -> None:
        """#223/AC-3"""
        for name, answer in (
            ("another workflow", run(workflow=8)),
            ("another head", run(head="b" * 40)),
            ("another event", run(event="push")),
            ("another repository", run(repo="x/y")),
            ("not found", ""),
        ):
            with self.subTest(name):
                self.opinion(WARNING)
                done = self.open_kept(**{f"RUN_{REVIEW_RUN}": answer})
                self.assertNotEqual(done.returncode, 0)
                self.assertEqual(self.creates(), [])

    def test_a_review_on_pull_request_target_counts(self) -> None:
        """#223/AC-3"""
        self.opinion(WARNING)
        done = self.open_kept(**{f"RUN_{REVIEW_RUN}": run(event="pull_request_target")})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(self.creates()), 1)

    def test_a_block_with_no_run_and_head_opens_nothing(self) -> None:
        """#223/AC-3: a block from before this change, or written by hand."""
        encoded = base64.b64encode(json.dumps([dict(WARNING, key="0" * 12)]).encode()).decode()
        body = f"<!-- ahrena-review -->\n<!-- argos-follow-ups-kept {encoded} -->"
        (self.root / "comments.json").write_text(json.dumps([[{"user": {"login": "argos-by-ahrena[bot]"}, "body": body}]]))
        done = self.open_kept()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.creates(), [])


def git_merge_tree_writes_trees() -> bool:
    """only-base-merges.sh needs `git merge-tree --write-tree`, from git 2.38; the runner has it."""
    done = subprocess.run(["git", "merge-tree", "-h"], capture_output=True, text=True)
    return "--write-tree" in done.stdout + done.stderr


class AnUpdateOfTheBranchAfterTheReview(Steps):
    """#223/AC-3: the review inherited the opinion on a head that only merged the base, and left its block as it was."""

    def setUp(self) -> None:
        super().setUp()
        repo = self.root / "server" / "o" / "r"
        repo.mkdir(parents=True)
        self.repo = repo

        def git(*args: str) -> str:
            env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
            done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env, check=True)
            return done.stdout.strip()

        def commit(name: str, text: str) -> str:
            (repo / name).write_text(text)
            git("add", name)
            git("commit", "-q", "-m", name)
            return git("rev-parse", "HEAD")

        git("init", "-q", "-b", "main")
        commit("base0", "0")
        git("checkout", "-q", "-b", "pr")
        self.reviewed = commit("feature", "f")
        git("checkout", "-q", "main")
        commit("base1", "1")
        git("checkout", "-q", "pr")
        git("merge", "-q", "--no-edit", "main")
        self.updated = git("rev-parse", "HEAD")
        self.extra = commit("feature", "f and more")

        def squash(head: str) -> str:
            """The squash of this head on main, as the merge makes it: one commit whose parent is main."""
            git("checkout", "-q", "main")
            tree = git("rev-parse", f"{head}^{{tree}}")
            merged = git("commit-tree", tree, "-p", "main", "-m", "squash")
            return merged

        self.squash = squash

    def opened_after(self, merged_head: str) -> subprocess.CompletedProcess[str]:
        self.opinion(WARNING, head=self.reviewed)
        return self.open_kept(
            HEAD_SHA=merged_head, MERGE_SHA=self.squash(merged_head), **{f"RUN_{REVIEW_RUN}": run(head=self.reviewed)}
        )

    @unittest.skipUnless(git_merge_tree_writes_trees(), "git without merge-tree --write-tree (before 2.38)")
    def test_a_head_that_only_merged_the_base_opens_the_kept_follow_ups(self) -> None:
        """#223/AC-3"""
        done = self.opened_after(self.updated)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(self.creates()), 1)

    def test_a_head_with_a_new_commit_after_the_review_opens_nothing(self) -> None:
        """#223/AC-3"""
        done = self.opened_after(self.extra)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.creates(), [])
        self.assertIn("outro head", (self.root / "summary").read_text())

    def test_a_history_that_could_not_be_fetched_fails_the_job_and_opens_nothing(self) -> None:
        """#223/AC-3: not able to decide is not the rule saying no; a re-run opens what was kept."""
        self.opinion(WARNING, head=self.reviewed)
        done = self.open_kept(
            HEAD_SHA=self.updated,
            MERGE_SHA=self.squash(self.updated),
            GITHUB_SERVER_URL=f"file://{self.root}/missing",
            **{f"RUN_{REVIEW_RUN}": run(head=self.reviewed)},
        )
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.creates(), [])
        self.assertIn("rode o job de novo", done.stdout)

    def test_the_run_is_checked_against_the_reviewed_head_and_not_the_merged_one(self) -> None:
        """#223/AC-3"""
        self.opinion(WARNING, head=self.reviewed)
        done = self.open_kept(
            HEAD_SHA=self.updated, MERGE_SHA=self.squash(self.updated), **{f"RUN_{REVIEW_RUN}": run(head=self.updated)}
        )
        self.assertEqual(self.creates(), [])
        if git_merge_tree_writes_trees():
            self.assertNotEqual(done.returncode, 0)

    def test_the_rule_is_the_script_of_this_reusable_s_commit(self) -> None:
        """#223/AC-3: the same rule as the merge gate, never a copy from the PR."""
        text = job("follow-ups")
        self.assertIn("only-base-merges.sh?ref=$WORKFLOW_SHA", text)
        self.assertIn("WORKFLOW_SHA: ${{ job.workflow_sha }}", text)
        self.assertIn('"$MERGE_SHA^1"', text)


class AToolThatCouldNotRunIsNotVerified(Steps):
    """#223/AC-4"""

    def test_it_is_written_in_the_opinion_as_not_verified_and_is_not_kept(self) -> None:
        """#223/AC-4"""
        opinion = self.keep(WARNING, TOOL, UNVERIFIED_KIND)
        self.assertIn("### Não verificado", opinion)
        section = opinion[opinion.index("### Não verificado") :]
        self.assertIn("check-exposure.py could not run", section)
        self.assertIn("o hook não rodou aqui", section)
        self.assertEqual([k["title"] for k in self.kept(opinion)], ["nome pouco claro"])

    def test_it_opens_no_issue_after_the_merge(self) -> None:
        """#223/AC-4"""
        self.opinion(TOOL, UNVERIFIED_KIND)
        self.open_kept()
        self.assertEqual(self.creates(), [])

    def test_a_rule_not_verified_with_no_kind_is_not_verified(self) -> None:
        """#223/AC-4: the runtime keeps `rule` and drops a `kind` of `não verificado`."""
        for rule in ("não verificado", "Não Verificado"):
            with self.subTest(rule=rule):
                tool = {"severity": "warning", "title": "o tflint não rodou", "file": "main.tf", "rule": rule}
                opinion = self.keep(WARNING, tool)
                self.assertIn("o tflint não rodou", opinion[opinion.index("### Não verificado") :])
                self.assertEqual([k["title"] for k in self.kept(opinion)], ["nome pouco claro"])

    def test_a_rule_not_verified_opens_no_issue_after_the_merge(self) -> None:
        """#223/AC-4"""
        self.opinion({"severity": "warning", "title": "o tflint não rodou", "file": "main.tf", "rule": "não verificado"})
        done = self.open_kept()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.creates(), [])

    def test_a_rule_that_only_contains_the_words_is_a_follow_up(self) -> None:
        """#223/AC-4: the rule is read exactly."""
        opinion = self.keep({"severity": "warning", "title": "t", "file": "f", "rule": "não verificado-2"})
        self.assertEqual(len(self.kept(opinion)), 1)

    def test_only_the_kind_decides_and_never_the_title(self) -> None:
        """#223/AC-4: findings about code that does not run read like a tool that could not run."""
        for title in (
            "the deploy job cannot run on a fork",
            "a migração não executou o backfill",
            "the cleanup step did not run after a failure",
            "check-exposure.py could not run",
        ):
            with self.subTest(title=title):
                opinion = self.keep({"severity": "warning", "title": title, "file": "f", "kind": "oque", "rule": "r"})
                self.assertEqual([k["title"] for k in self.kept(opinion)], [title])
                self.assertNotIn("### Não verificado", opinion)

    def test_a_finding_about_code_that_does_not_run_is_still_a_follow_up(self) -> None:
        """#223/AC-4: only a tool of the review that could not run is not verified."""
        opinion = self.keep({"severity": "warning", "title": "the migration does not handle an empty table", "file": "m.sql"})
        self.assertEqual(len(self.kept(opinion)), 1)


class TheInstructionsAskForTheOfficialDocumentation(unittest.TestCase):
    """#223/AC-5"""

    def managed(self) -> str:
        at = TEXT.index("cat > \"$managed_md\" <<'MANAGEDMD'\n")
        return TEXT[at : TEXT.index("          MANAGEDMD\n", at)]

    def test_a_cloud_or_library_claim_is_checked_and_cited_before_it_is_a_finding(self) -> None:
        """#223/AC-5"""
        text = self.managed()
        self.assertIn("comportamento de uma nuvem ou de uma biblioteca", text)
        self.assertIn("documentação oficial", text)
        self.assertIn("cite a fonte", text)

    def test_a_tool_that_could_not_run_is_not_verified_and_each_finding_names_its_rule(self) -> None:
        """#223/AC-4 and AC-6"""
        text = self.managed()
        self.assertIn("`kind` `não verificado`", text)
        self.assertIn("`rule`", text)

    def test_a_claim_with_no_source_is_a_warning_the_keep_step_reads(self) -> None:
        """#223/AC-4 and AC-5: the keep step reads only `severity` `warning`."""
        text = self.managed()
        self.assertIn("registre-o com `severity` `warning`, `kind` `não verificado` e `rule` `não verificado`", text)
        self.assertIn("registre-a com `severity` `warning`, `kind` `não verificado` e `rule` `não verificado`", text)
        self.assertNotIn("não é bloqueante nem warning", text)


class TheKeyIsTheFileAndTheRule(Steps):
    """#223/AC-6"""

    def test_the_key_is_the_file_and_the_rule_not_the_title_or_the_line(self) -> None:
        """#223/AC-6"""
        first = self.kept(self.keep(WARNING))[0]
        again = self.kept(self.keep(dict(WARNING, title="o nome não diz o que faz", line=80)))[0]
        self.assertEqual(first["key"], key("src/x.ts", "naming-1"))
        self.assertEqual(again["key"], first["key"])

    def test_a_condition_id_names_it_when_there_is_no_rule(self) -> None:
        """#223/AC-6"""
        self.assertEqual(self.kept(self.keep(OTHER))[0]["key"], key("a.py", "TS-4"))

    def test_another_rule_in_the_same_file_is_another_follow_up(self) -> None:
        """#223/AC-6"""
        kept = self.kept(self.keep(WARNING, dict(WARNING, rule="naming-2")))
        self.assertEqual(len({k["key"] for k in kept}), 2)

    def test_a_finding_raised_before_opens_no_new_issue_after_a_merge_from_main(self) -> None:
        """#223/AC-6: same file and rule, a new title and line after main was merged in; the issue may be closed as
        not planned, and the lookup reads `state=all`."""
        self.opinion(dict(WARNING, title="nome confuso depois do merge da main", line=99))
        self.open_kept(KNOWN=f"7\\t{key('src/x.ts', 'naming-1')}")
        self.assertEqual(self.creates(), [])
        self.assertIn("- #7 · nome confuso", (self.root / "summary").read_text())

    def test_a_follow_up_opened_under_the_old_key_is_not_opened_again(self) -> None:
        """#223/AC-6: an issue opened with the title's key, before this change."""
        self.opinion(WARNING)
        self.open_kept(KNOWN=f"7\\t{legacy('src/x.ts', 'nome pouco claro')}")
        self.assertEqual(self.creates(), [])

    def test_the_workflow_no_longer_keys_on_the_title(self) -> None:
        """#223/AC-6"""
        self.assertNotIn('printf \'%s\\n%s\' "$file" "$title" | sha256sum', step(KEEP).split("legacy=")[0])
        self.assertIn('"$file" "$ident" | sha256sum', step(KEEP))


class TheKeepStepNeverHoldsTheMerge(unittest.TestCase):
    """#45/AC-4 and #45/AC-7"""

    def test_it_may_fail_and_the_merge_steps_still_run(self) -> None:
        """#45/AC-4"""
        at = TEXT[TEXT.index(KEEP) :]
        self.assertIn("continue-on-error: true", at[: at.index("run: |")])

    def test_only_an_approve_with_no_blocker_and_no_fix_keeps_follow_ups(self) -> None:
        """#45/AC-2 #45/AC-7"""
        cond = condition(KEEP)
        for part in (
            "steps.argos.outputs.verdict == 'approve'",
            "steps.argos.outputs.blocking == '0'",
            "steps.argos.outputs.fixed != 'true'",
        ):
            self.assertIn(part, cond)


if __name__ == "__main__":
    unittest.main()
