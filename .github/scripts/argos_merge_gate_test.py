"""No bot merges a pull request the Argos, or a person, has not released (#116, #168, #173).

Runs argos_merge_gate.py, the merge job of .github/workflows/argos.yml and the herald's step of
.github/workflows/argos-auto-merge.yml, read as text, against the fake `gh` of argos-merge-gate-fake/.
Standard library only; needs bash and jq on the PATH.

    python3 -m unittest discover -s .github/scripts -p argos_merge_gate_test.py -v
"""

from __future__ import annotations

import copy
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import argos_merge_gate
import argos_verdict
from argos_permissions_test import jobs, permissions
from test_argos_release import TEXT, step

# Any: JSON in the shape of the GitHub API's answers, built here for the fake gh.
Json = dict[str, Any]

HERE = Path(__file__).resolve().parent
GATE = HERE / "argos_merge_gate.py"
CASES = HERE / "argos-verdict-cases"
# <name>.expected is the answer of argos-verdict.jq. The gate says more on these: the Decisor did not answer auto_merge, or
# only a session approved.
STRICTER = {
    "ac3-ci-approve-on-head": "wait", "ac3-session-approve-full-sha": "wait", "ac3-session-approve-on-head": "wait",
    "ac4-session-approve-old-head": "wait",
}
HERALD = (HERE.parent / "workflows" / "argos-auto-merge.yml").read_text(encoding="utf-8")
HERALD_STEP = "- name: liga o auto-merge nos PRs abertos"
MERGE_STEP = "- name: Merges only what the gate allows"
REVIEW_STEP = "- name: o Argos lê o PR"
PUBLISH_STEP = "- name: o parecer, no PR"
AUTO_OFF_STEP = "- name: Turns auto-merge off when the Argos does not release the pull request"

HEAD = "f6e6c0a9d383516c16f809da82e892e23eb7f736"
OLD = "1234567" + "0" * 33
APP = "argos-by-ahrena[bot]"
AUTO_MERGE = "auto_merge: risco=low, auto_merge=0.97, regressão=0.05"
# The text names auto_merge too, as the real one does: only the word before the colon is the decision.
HOLD_FOR_HUMAN = "hold_for_human: risco=medium, auto_merge=0.16, regressão=0.30"
# Every answer of the Decisor that is not auto_merge, and what is no answer.
RISKS = (HOLD_FOR_HUMAN, "hold_for_human: sem decisor")
NO_DECISION = ("—", None, "", "auto_merge_later: x")


def ci(verdict: str = "approve", decision: str | None = AUTO_MERGE, blocking: int = 0, commit: str = HEAD) -> Json:
    """The CI Argos's comment, in the shape the runtime publishes."""
    decisor = "" if decision is None else f"  ·  **Decisor:** `{decision}`"
    body = (
        f"<!-- ahrena-review -->\n## Ahrena · Code Review\n\n**Verdict:** `{verdict}`{decisor}\n\n"
        f"🔴 **{blocking}** bloqueantes · 🟡 **2** warnings\n\n<sub>commit {commit} · modo comment</sub>\n"
    )
    at = "2026-12-21T10:12:00Z"
    return {"user": {"login": APP}, "node_id": "N", "body": body, "created_at": at, "updated_at": at}


def reading(base: str, comment: Json) -> Json:
    """The comment of a version that also names the base of the diff it read. (#173)"""
    return {**comment, "body": comment["body"].replace(" · modo comment</sub>", f" · modo comment · base {base}</sub>")}


def rebased(at: str, kind: str = "BaseRefChangedEvent") -> Json:
    """The pull request changed its base, or the base was rewritten. (#173)"""
    return {"__typename": kind, "createdAt": at}


def deleted(actor: str | None, wrote: str | None, at: str = "2026-12-21T10:30:00Z") -> Json:
    """The account `actor` deleted a comment that `wrote` left. GitHub gives a deleted account as null. (#173)"""
    logins = {"actor": actor, "deletedCommentAuthor": wrote}
    return {"__typename": "CommentDeletedEvent", "createdAt": at, **{k: v and {"login": v} for k, v in logins.items()}}


def session(verdict: str, commit: str = HEAD[:7], at: str = "2026-12-21T10:07:27Z", login: str = "writer") -> Json:
    body = f"<!-- ahrena-review:5:{commit} verdict={verdict} -->\n\nopinion\n"
    return {"user": {"login": login}, "node_id": "S", "body": body, "created_at": at, "updated_at": at}


def second(verdict: str = "approve", commit: str = HEAD, login: str = APP) -> Json:
    """The comment of the second review (#173)."""
    body = f"<!-- argos-second-review commit={commit} base={'b' * 40} verdict={verdict} -->\n## Ahrena · Segunda revisão\n"
    at = "2026-12-21T10:25:00Z"
    return {"user": {"login": login}, "node_id": "N2", "body": body, "created_at": at, "updated_at": at}


def run(number: int = 1, status: str = "completed", **jobs: str | None) -> Json:
    """An Argos run of the head. None is a job that the version the caller pins does not have."""
    ended = {"argos": "success", "second": "skipped", "verdict": "success", **jobs}
    names = {"argos / argos": ended["argos"], "argos / second-review": ended["second"], "argos / verdict": ended["verdict"]}
    return {
        "id": number, "event": "pull_request", "status": status, "conclusion": "success" if status == "completed" else None,
        "run_started_at": f"2026-12-21T10:{number:02d}:00Z",
        "jobs": [{"name": n, "conclusion": c, "status": "completed"} for n, c in names.items() if c is not None],
    }


REUSABLE = "barte-ai-services/.github/.github/workflows/argos.yml"
PIN = "45876f6" + "0" * 33


def calls(*refs: str) -> str:
    """A caller's argos.yml, with one job for each ref of the reusable."""
    jobs = "".join(f"  argos{n}:\n    uses: {REUSABLE}@{ref} # v1\n" for n, ref in enumerate(refs))
    return f"name: argos\non: pull_request\njobs:\n{jobs}"


def referenced(*shas: str) -> Json:
    """What a run says about the reusables it ran."""
    return {"referenced_workflows": [{"path": f"{REUSABLE}@{sha}", "sha": sha} for sha in shas]}


# A caller pinned to a version from before the second review, and the run of that version. (#173)
OLD_PIN: Json = {
    "caller": calls(PIN), "reusable": {PIN: "on: workflow_call\njobs:\n  argos:\n    name: argos\n    # label argos:second-review\n"},
    "runs": [{**run(second=None), **referenced(PIN)}],
}


def empty(number: int, conclusion: str) -> Json:
    """A run that ended before any job was created."""
    return {**run(number, argos=None, verdict=None, second=None), "conclusion": conclusion}


# Any: each change replaces one JSON value of the fake state, of any shape.
def state(**changes: Any) -> Json:
    """A pull request every bot may merge, with the changes a test makes to it."""
    pull = {
        "state": "open", "draft": False, "labels": [], "user": {"login": "writer"},
        "head": {"sha": HEAD, "repo": {"full_name": "o/r"}},
        "base": {"ref": "main", "repo": {"full_name": "o/r", "default_branch": "main"}},
    }
    pull.update(changes.pop("pull", {}))
    base: Json = {
        "pull": pull, "comments": [ci()], "permissions": {"writer": "write"}, "runs": [run()], "auto": False,
        "caller": calls("main"),
    }
    base.update(changes)
    return base


# Who may have turned auto-merge on: a person, a bot, and an answer that does not say.
ENABLERS = ("User", "Bot", True)


def bump(author: str = "dependabot[bot]", committer: str = "web-flow", verified: bool = True, sha: str = HEAD) -> Json:
    """A commit as Dependabot pushes it: GitHub commits and signs it."""
    return {"sha": sha, "author": {"login": author}, "committer": {"login": committer}, "commit": {"verification": {"verified": verified}}}


# Any: each field replaces one JSON value of the pull request, of any shape.
def dependabot(*commits: Json, **pull: Any) -> Json:
    """A Dependabot pull request: the Argos never reviews it."""
    return state(comments=[], runs=[], commits=list(commits), pull={"user": {"login": "dependabot[bot]"}, **pull})


def held() -> Json:
    return {"labels": [{"name": "argos:hold"}]}


def recorded() -> Json:
    return {"labels": [{"name": "argos:second-review"}]}


def based_on(branch: str) -> Json:
    return {"base": {"ref": branch, "repo": {"full_name": "o/r", "default_branch": "main"}}}


NOT_ONLY_DEPENDABOT = {
    "held": dependabot(bump(), **held()), "stacked": dependabot(bump(), **based_on("feat/parent")),
    "a writer's commit": dependabot(bump(sha=OLD), bump(author="writer", committer="writer")),
    "a writer's commit under Dependabot's name, signed": dependabot(bump(sha=OLD), bump(committer="writer")),
    "unsigned": dependabot(bump(verified=False)), "no account": dependabot({**bump(), "author": None}),
    "no commit": dependabot(), "the list is of another head": dependabot(bump(sha=OLD)),
    "more commits than the API lists": dependabot(*[bump()] * 250),
    "commits not readable": {**dependabot(bump()), "deny": ["pulls/5/commits"]},
}


# What a review said about a Dependabot head, for its own commits no longer to be enough.
DEPENDABOT_REFUSED = {
    "a session asked for changes": [session("request-changes")], "the CI Argos asked for changes": [ci("request_changes", blocking=1)],
    "the CI Argos only commented": [ci("comment")], "the session after a CI approve": [ci(), session("request-changes")],
}


# Any: the values the contexts of the expression hold. (#173)
def condition(job: str, values: dict[str, Any], cancelled: bool = False) -> bool:
    """The `if:` of a job of argos.yml, evaluated. Only the operators these conditions use; an unknown name fails."""
    text = "\n".join(jobs()[job])
    block = re.search(r"^    if: >-\n((?:      .*\n)+)", text, re.MULTILINE)
    assert block is not None
    expression = re.sub(r"(?:needs|inputs)\.[\w.-]+", lambda m: f"values[{m.group(0)!r}]", " ".join(block.group(1).split()))
    expression = re.sub(r"!(?!=)", " not ", expression.replace("&&", " and ").replace("||", " or "))
    names = {"values": values, "startsWith": lambda text, start: str(text).startswith(start), "cancelled": lambda: cancelled}
    # The expression is this repository's own workflow file, with no builtins in reach (#173).
    return bool(eval(expression, {"__builtins__": {}}, names))


class Forge(unittest.TestCase):
    """Runs a script with the fake gh first on the PATH."""

    git_env: dict[str, str] = {}

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.log = self.root / "log"

    def execute(self, command: list[str], given: Json, **env: str) -> subprocess.CompletedProcess[str]:
        (self.root / "state.json").write_text(json.dumps(given))
        self.log.write_text("")
        base = {
            "PATH": f"{HERE / 'argos-merge-gate-fake'}:{os.environ['PATH']}",
            "FAKE_GH_STATE": str(self.root / "state.json"), "FAKE_GH_LOG": str(self.log),
            "RUNNER_TEMP": str(self.root), "GITHUB_STEP_SUMMARY": str(self.root / "summary"),
            "GITHUB_WORKSPACE": str(HERE.parents[1]), "GH_TOKEN": "job",
            "REPO": "o/r", "PR": "5", "HEAD": HEAD,
        }
        return subprocess.run(command, env={**base, **env}, capture_output=True, text=True)

    def writes(self) -> list[str]:
        """The calls that change something."""
        return [c for c in self.log.read_text().splitlines() if re.search(r"^gh (pr (merge|edit|update-branch)|label)|-label|/labels| -X ", c)]

    def fetch_from(self, origin: Path) -> None:
        """What git fetches from the repository comes from this directory."""
        config = self.root / "gitconfig"
        config.write_text(f'[url "{origin}"]\n  insteadOf = https://github.com/o/r\n[user]\n  name = t\n  email = t@example.com\n')
        self.git_env = {"GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1"}

    def updated_twice(self, resolved: bool = False) -> tuple[Json, str, str]:
        """A real history: A approved, then M1 and M2, two updates of the branch. The state, A and M1.

        With `resolved`, M2 also changes a file by hand: it is no longer only a merge of the base.
        """
        origin = self.root / "origin"
        self.fetch_from(origin)

        def git(*args: str) -> str:
            done = subprocess.run(["git", "-C", str(origin), *args], env={**os.environ, **self.git_env}, capture_output=True, text=True, check=True)
            return done.stdout.strip()

        def commit(name: str) -> str:
            (origin / name).write_text(name)
            git("add", name)
            git("commit", "-qm", name)
            return git("rev-parse", "HEAD")

        origin.mkdir()
        git("init", "-q", "-b", "main")
        commit("base")
        git("checkout", "-qb", "feat")
        approved, merges = commit("change"), []
        for name in ("one", "two"):
            git("checkout", "-q", "main")
            base = commit(name)
            git("checkout", "-q", "feat")
            git("merge", "-q", "--no-ff", "-m", "update", "main")
            if resolved and name == "two":
                (origin / "change").write_text("by hand")
                git("commit", "-qa", "--amend", "-m", "update")
            merges.append(git("rev-parse", "HEAD"))
        # The remote's HEAD is the default branch.
        git("checkout", "-q", "main")
        given = state(pull={"head": {"sha": merges[1], "repo": {"full_name": "o/r"}}}, comments=[ci(commit=approved)], listed_head=merges[1])
        given["graph"] = {merges[1]: {"sha": merges[1], "parents": [{"sha": merges[0]}, {"sha": base}]}}
        return given, approved, merges[0]

    def updated_around(self, near: bool) -> tuple[Json, str, str]:
        """A changes line 15 of a file. M1 brings line 18 of the base, or line 1, and M2 another file. The state, A and M1."""
        origin = self.root / "origin"
        self.fetch_from(origin)

        def git(*args: str) -> str:
            command = ["git", "-C", str(origin), *args]
            return subprocess.run(command, env={**os.environ, **self.git_env}, capture_output=True, text=True, check=True).stdout.strip()

        def commit(name: str, changed: int) -> str:
            (origin / name).write_text("".join(f"line {n}{' changed' if n == changed else ''}\n" for n in range(1, 21)))
            git("add", name)
            git("commit", "-qm", "x")
            return git("rev-parse", "HEAD")

        origin.mkdir()
        git("init", "-q", "-b", "main")
        commit("file", 0)
        git("checkout", "-qb", "feat")
        approved, merges = commit("file", 15), []
        for name, changed in (("file", 18 if near else 1), ("other", 0)):
            git("checkout", "-q", "main")
            base = commit(name, changed)
            git("checkout", "-q", "feat")
            git("merge", "-q", "--no-ff", "-m", "update", "main")
            merges.append(git("rev-parse", "HEAD"))
        git("checkout", "-q", "main")
        given = state(pull={"head": {"sha": merges[1], "repo": {"full_name": "o/r"}}}, listed_head=merges[1])
        given["graph"] = {merges[1]: {"sha": merges[1], "parents": [{"sha": merges[0]}, {"sha": base}]}}
        return given, approved, merges[0]

    def imported(self, *merges: str) -> tuple[Json, str]:
        """A real history made in one go: A changes a file, and each merge adds the base to what came before it.

        A merge is `update` (the base is the second parent), `reversed` (it is the first), or `reversed by hand` (and a
        file differs from what git makes). The state, with the CI Argos's approve on the last merge, and A.
        """
        origin = self.root / "origin"
        self.fetch_from(origin)

        def commit(ref: str, mark: int, parents: list[int], **files: str) -> str:
            lines = [f"commit refs/heads/{ref}", f"mark :{mark}", "committer t <t@example.com> 0 +0000", "data 1", "c"]
            lines += [f"{word} :{parent}" for word, parent in zip(("from", "merge"), parents)]
            for name, text in files.items():
                lines += [f"M 100644 inline {name}", f"data {len(text)}", text]
            return "\n".join(lines) + "\n\n"

        stream = commit("main", 1, [], base="base") + commit("feat", 2, [1], change="change") + commit("main", 3, [1], one="one")
        last = 2
        for mark, kind in enumerate(merges, start=4):
            change = "by hand" if kind == "reversed by hand" else "change"
            stream += commit("head", mark, [last, 3] if kind == "update" else [3, last], change=change, one="one")
            last = mark

        def git(*args: str, given: str = "") -> str:
            command = ["git", "-C", str(origin), *args]
            return subprocess.run(command, input=given, env={**os.environ, **self.git_env}, capture_output=True, text=True, check=True).stdout.strip()

        origin.mkdir()
        git("init", "-q", "-b", "main")
        git("fast-import", "--quiet", given=stream)
        head = git("rev-parse", "refs/heads/head")
        given = state(pull={"head": {"sha": head, "repo": {"full_name": "o/r"}}}, comments=[ci(commit=head)], listed_head=head, parents=2)
        return given, git("rev-parse", "refs/heads/feat")


class Gate(Forge):
    def gate(self, given: Json, **env: str) -> tuple[bool, str]:
        done = self.execute([sys.executable, "-I", str(GATE)], given, **env)
        self.assertEqual(len(done.stdout.splitlines()), 1, done.stdout + done.stderr)
        line = done.stdout.strip()
        self.assertEqual(done.returncode == 0, line.startswith("approve "), line)
        return done.returncode == 0, line

    def refused(self, given: Json, why: str, **env: str) -> None:
        allowed, line = self.gate(given, **env)
        self.assertFalse(allowed, line)
        self.assertIn(why, line)

    def allowed(self, given: Json, **env: str) -> None:
        allowed, line = self.gate(given, **env)
        self.assertTrue(allowed, line)

    def test_a_clean_approve_is_allowed(self) -> None:
        """#116/AC-1"""
        self.allowed(state())

    def test_a_later_ci_approve_does_not_hide_a_session_that_asked_for_changes(self) -> None:
        """#116/AC-2: infra#665, session at 10:07:27 and CI approve at 10:12:00 on f6e6c0a; each source is judged alone."""
        self.refused(state(comments=[session("request-changes"), ci()]), "request_changes")
        self.refused(state(comments=[session("request-changes"), ci(decision=HOLD_FOR_HUMAN)]), "request_changes")

    def test_a_session_that_only_commented_stands_too(self) -> None:
        """#116/AC-2"""
        self.refused(state(comments=[session("comment"), ci()]), "comment")

    def test_a_later_session_approve_clears_the_earlier_one(self) -> None:
        """#116/AC-2"""
        self.allowed(state(comments=[session("request-changes"), ci(), session("approve", at="2026-12-21T10:20:00Z")]))
        self.refused(state(comments=[session("approve"), ci(), session("request-changes", at="2026-12-21T10:20:00Z")]), "request_changes")

    def test_a_session_on_another_head_does_not_count(self) -> None:
        """#116/AC-2"""
        self.allowed(state(comments=[session("request-changes", commit=OLD[:7]), ci()]))

    def test_only_a_writer_speaks_for_a_session(self) -> None:
        """#116/AC-2"""
        self.allowed(state(comments=[session("request-changes", login="stranger"), ci()]))
        self.refused(state(comments=[session("request-changes"), ci(), session("approve", at="2026-12-21T10:20:00Z", login="stranger")]), "request_changes")

    def test_an_unreadable_session_marker_refuses(self) -> None:
        """#116/AC-2: a marker with no verdict, as some sessions write, and one with no readable commit."""
        for marker in (f"<!-- ahrena-review:5:{HEAD[:7]} -->", "<!-- ahrena-review:5:xyz verdict=approve -->"):
            with self.subTest(marker=marker):
                comment = session("approve", at="2026-12-21T10:20:00Z")
                comment["body"] = marker + "\n"
                self.refused(state(comments=[ci(), comment]), "unreadable")

    def test_without_auto_merge_only_a_second_approve_of_that_head_releases(self) -> None:
        """#173/AC-2 #173/AC-3 #173/AC-4 #173/AC-7: whatever the Decisor said, or did not, and with the old label or without it."""
        cases = itertools.product((*RISKS, *NO_DECISION), ({}, recorded()), ({}, {"REQUIRE_RUN": "true"}))
        for decision, pull, env in cases:
            with self.subTest(decision=decision, pull=pull, env=env):
                first = ci(decision=decision)
                self.assertAnswer("wait", state(comments=[first], pull=pull), "no second review approved", **env)
                self.assertAnswer("approve", state(comments=[first, second()], pull=pull), "second review", **env)
                self.assertAnswer("wait", state(comments=[first, second("request_changes")], pull=pull), "second review asked", **env)
                self.assertAnswer("wait", state(comments=[first, second(commit=OLD)], pull=pull), "no second review approved", **env)

    def test_the_newest_second_opinion_of_the_head_counts(self) -> None:
        """#173/AC-4"""
        first = ci(decision=HOLD_FOR_HUMAN)
        self.assertAnswer("wait", state(comments=[first, second(), second("request_changes")]), "asked for changes")
        self.assertAnswer("approve", state(comments=[first, second("request_changes"), second()]), "second review")

    def test_a_request_for_changes_about_the_head_refuses_with_auto_merge(self) -> None:
        """#173/AC-4: the newest opinion about the head's commits counts, whatever the Decisor said."""
        self.assertAnswer("wait", state(comments=[ci(), second("request_changes")]), "second review asked")
        carried = state(comments=[ci(commit=OLD), second("request_changes", commit=OLD)])
        self.assertAnswer("wait", carried, "second review asked", BASE_MERGE_OF=OLD, SAME_DIFF_AS=OLD)

    def test_with_auto_merge_an_opinion_about_another_commit_changes_nothing(self) -> None:
        """#173/AC-1"""
        self.assertAnswer("approve", state(comments=[ci(), second("request_changes", commit=OLD)]), "released")
        self.assertAnswer("approve", state(comments=[ci(), second("request_changes"), second()]), "released")

    def test_the_round_limit_is_read_before_auto_merge(self) -> None:
        """#173/AC-6: after three refused commits, a fourth waits for a person whatever the Decisor said."""
        refused = [second("request_changes", digit * 40) for digit in "123"]
        self.assertAnswer("wait", state(comments=[*refused, ci()]), "a person decides")
        self.assertAnswer("wait", state(comments=[*refused, ci(), second()]), "a person decides")
        self.allowed(state(comments=[*refused[:2], *refused[:2], ci()]))

    def test_only_the_argos_app_speaks_for_the_second_review(self) -> None:
        """#173/AC-2: another account, and a marker that is not the first line."""
        first = ci(decision=HOLD_FOR_HUMAN)
        quoted = second()
        quoted["body"] = "> " + quoted["body"]
        for name, given in {
            "writer": state(comments=[first, second(login="writer")]), "actions": state(comments=[first, second(login="github-actions[bot]")]),
            "quoted": state(comments=[first, quoted]),
            "deleted account": state(comments=[first, {**second(), "user": None}]),
        }.items():
            with self.subTest(name):
                self.assertAnswer("wait", given, "no second review approved")

    def test_with_auto_merge_no_second_review_is_asked_for(self) -> None:
        """#173/AC-1"""
        self.assertAnswer("approve", state(), "released", REQUIRE_RUN="true")

    def test_a_second_opinion_holds_under_a_head_that_only_merges_the_base(self) -> None:
        """#173/AC-3 #173/AC-4"""
        for verdict, word in (("approve", "approve"), ("request_changes", "wait")):
            given = state(comments=[ci(decision=HOLD_FOR_HUMAN, commit=OLD), second(verdict, commit=OLD)])
            self.assertAnswer("stale", given, OLD)
            self.assertAnswer(word, given, "second review", BASE_MERGE_OF=OLD, SAME_DIFF_AS=OLD)

    def test_the_review_counts_for_the_base_it_read(self) -> None:
        """#173/AC-3: the base moving on changes nothing while the merge base is the one the review read."""
        read, other = "b" * 40, "c" * 40
        given = state(comments=[reading(read, ci())])
        self.assertAnswer("approve", {**given, "events": [rebased("2026-12-21T10:30:00Z")]}, "released")
        self.assertAnswer("wait", {**given, "merge_base": other}, "another base")
        self.assertAnswer("wait", {**given, "deny": ["compare"]}, "could not read")
        carried = {"BASE_MERGE_OF": OLD, "SAME_DIFF_AS": OLD}
        given = state(comments=[reading(read, ci(commit=OLD))], merge_base={HEAD: other, OLD: read})
        self.assertAnswer("approve", given, "released", **carried)
        self.assertAnswer("wait", {**given, "merge_base": other}, "another base", **carried)

    def test_a_review_that_names_no_base_counts_until_the_base_changes(self) -> None:
        """#173/AC-3: a version from before the base was in the footer."""
        for kind in ("BaseRefChangedEvent", "AutomaticBaseChangeSucceededEvent", "BaseRefForcePushedEvent"):
            with self.subTest(kind):
                self.assertAnswer("approve", state(events=[rebased("2026-12-21T10:00:00Z", kind)]), "released")
                after = [rebased("2026-12-21T10:30:00Z", kind), rebased("2026-12-21T10:00:00Z", kind)]
                self.assertAnswer("wait", state(events=after), "another base")
        self.assertAnswer("wait", state(deny=["timelineItems"]), "could not read")

    def test_a_second_opinion_counts_for_the_base_it_read(self) -> None:
        """#173/AC-3 #173/AC-4: an approve of another diff releases nothing, and a request for changes stands."""
        other = "c" * 40
        first, asked = ci(decision=HOLD_FOR_HUMAN), second("request_changes")
        again = {**second(), "body": second()["body"].replace("b" * 40, other)}
        for comments, word, why in (
            ([first, second()], "wait", "no second review approved"), ([first, asked], "wait", "asked for changes"),
            ([ci(), asked], "wait", "asked for changes"), ([ci(), second()], "approve", "released"),
            ([first, asked, again], "approve", "second review"),
        ):
            with self.subTest(why=why, comments=len(comments)):
                self.assertAnswer(word, state(comments=comments, merge_base=other), why)

    def test_an_approve_is_carried_only_to_the_same_diff(self) -> None:
        """#173/AC-3: SAME_DIFF_AS names the commits whose diff is the head's."""
        given = state(comments=[ci(decision=HOLD_FOR_HUMAN), second(commit=OLD)])
        self.assertAnswer("wait", given, "no second review approved", BASE_MERGE_OF=OLD)
        self.assertAnswer("approve", given, "second review", BASE_MERGE_OF=OLD, SAME_DIFF_AS=OLD)
        self.assertAnswer("stale", state(comments=[ci(commit=OLD)]), OLD, BASE_MERGE_OF=OLD)

    def test_a_head_reviewed_by_a_version_without_the_job_keeps_its_rule(self) -> None:
        """#173/AC-7: the one exception. The exit code stays 1, so that only a caller that knows the word merges."""
        for decision in RISKS:
            with self.subTest(decision=decision):
                given = state(comments=[ci(decision=decision)], **OLD_PIN)
                self.assertAnswer("approve-with-risk", given, "hold_for_human", REQUIRE_RUN="true")
                self.assertAnswer("approve", {**given, "pull": state(pull=recorded())["pull"]}, "argos:second-review", REQUIRE_RUN="true")
                # Without the run, nothing tells the head apart. (#173)
                self.assertAnswer("wait", given, "no second review approved")
        for unread in NO_DECISION:
            for pull in ({}, recorded()):
                with self.subTest(decision=unread, pull=pull):
                    given = state(comments=[ci(decision=unread)], pull=pull, **OLD_PIN)
                    self.assertAnswer("wait", given, "no second review approved", REQUIRE_RUN="true")

    def test_the_version_is_the_one_the_default_branch_pins(self) -> None:
        """#173/AC-7: the run ran exactly that commit of the reusable, ended well, and that commit has no second review."""
        ran = OLD_PIN["runs"][0]
        given = state(comments=[ci(decision=HOLD_FOR_HUMAN)], **OLD_PIN)
        self.assertAnswer("approve-with-risk", given, "hold_for_human", REQUIRE_RUN="true")
        has_the_job, by_its_id = (OLD_PIN["reusable"][PIN] + job for job in ("  second:\n    name: second-review\n", "  second-review:\n"))
        refused: dict[str, Json] = {
            "the run ran another commit": {"runs": [{**ran, **referenced(OLD)}]},
            "the run ran two commits": {"runs": [{**ran, **referenced(PIN, OLD)}]},
            "the run ran no reusable": {"runs": [run(second=None)]},
            "a branch": {"caller": calls("main")}, "a tag": {"caller": calls("v1")}, "no call": {"caller": calls()},
            "two pins": {"caller": calls(PIN, OLD)}, "a pin and a branch": {"caller": calls(PIN, "main")},
            "the pinned commit has the job": {"reusable": {PIN: has_the_job}}, "by its id": {"reusable": {PIN: by_its_id}},
            "the pinned commit has no jobs": {"reusable": {PIN: "on: workflow_call\n"}},
            "cancelled": {"runs": [{**ran, "conclusion": "cancelled"}]}, "failed": {"runs": [{**ran, "conclusion": "failure"}]},
        }
        for name, change in refused.items():
            with self.subTest(name):
                self.assertAnswer("wait", {**given, **change}, "no second review approved", REQUIRE_RUN="true")
        unread: dict[str, Json] = {"no caller": {"caller": None}, "no reusable": {"reusable": {}}}
        for name, change in unread.items():
            with self.subTest(name):
                self.assertAnswer("wait", {**given, **change}, "could not read", REQUIRE_RUN="true")
        going = {**ran, "id": 2, "status": "in_progress", "conclusion": None}
        self.assertAnswer("running", {**given, "runs": [ran, going]}, "still running", REQUIRE_RUN="true")

    def test_a_pull_request_that_changes_its_own_reviewer_gets_no_exception(self) -> None:
        """#173/AC-7"""
        given = state(comments=[ci(decision=HOLD_FOR_HUMAN)], **OLD_PIN)
        self.assertAnswer("approve-with-risk", {**given, "files": ["src/a.py"]}, "hold_for_human", REQUIRE_RUN="true")
        for name, change in {
            "changed": {"files": ["a", ".github/workflows/argos.yml"]}, "too many": {"files": ["a"] * 3000},
        }.items():
            with self.subTest(name):
                self.assertAnswer("wait", {**given, **change}, "no second review approved", REQUIRE_RUN="true")
        self.assertAnswer("wait", {**given, "deny": ["pulls/5/files"]}, "could not read", REQUIRE_RUN="true")

    def test_the_decisor_does_not_hide_another_refusal(self) -> None:
        """#116/AC-2: with hold_for_human, whatever else refuses is the reason."""
        human = ci(decision=HOLD_FOR_HUMAN)
        others = {
            "session": state(comments=[session("request-changes"), human]), "hold": state(comments=[human], pull=held()),
            "moved": state(comments=[human], pull={"head": {"sha": OLD, "repo": {"full_name": "o/r"}}}),
            "stacked": state(comments=[human], pull=based_on("feat/parent")), "edited": state(comments=[human], editors=["writer"]),
            "blocking": state(comments=[ci(decision=HOLD_FOR_HUMAN, blocking=1)]), "fixed": state(comments=[ci(decision="fixed: rodada 1")]),
            "verdict": state(comments=[human], runs=[run(verdict="failure")]), "no run": state(comments=[human], runs=[]),
        }
        for name, given in others.items():
            with self.subTest(name):
                line = self.gate(given, REQUIRE_RUN="true")[1]
                self.assertTrue(line.startswith("wait ") and "Decisor" not in line, line)

    def test_a_run_still_going_after_an_approve_of_the_head_is_told_apart(self) -> None:
        """#116/AC-2: the herald always left a person's auto-merge on here. A failure already known is another refusal."""
        going = run(2, status="in_progress", argos=None, verdict=None)
        self.assertAnswer("running", state(runs=[going]), "still running", REQUIRE_RUN="true")
        self.assertAnswer("running", state(runs=[going], comments=[ci(decision=HOLD_FOR_HUMAN)]), "still running", REQUIRE_RUN="true")
        self.assertAnswer("running", state(runs=[run(1), going]), "still running", REQUIRE_RUN="true")
        skipped = run(3, argos="skipped", verdict=None)
        self.assertAnswer("running", state(runs=[going, skipped]), "still running", REQUIRE_RUN="true")
        for given in (state(runs=[run(1, verdict="failure"), going]), state(comments=[], runs=[going])):
            line = self.gate(given, REQUIRE_RUN="true")[1]
            self.assertTrue(line.startswith("wait "), line)

    def assertAnswer(self, word: str, given: Json, why: str, **env: str) -> None:
        line = self.gate(given, **env)[1]
        self.assertEqual(line.split()[0], word, line)
        self.assertIn(why, line)

    def test_the_ci_verdict_is_an_approve_of_the_head_with_no_blocker(self) -> None:
        """#116/AC-2"""
        self.refused(state(comments=[]), "no CI Argos comment")
        self.refused(state(comments=[session("approve")]), "no CI Argos comment")
        self.refused(state(comments=[ci("request_changes")]), "not approved")
        self.refused(state(comments=[ci(blocking=1)]), "not approved")
        self.refused(state(comments=[ci(), ci("comment")]), "not approved")

    def test_a_comment_edited_by_someone_else_refuses(self) -> None:
        """#116/AC-2"""
        self.allowed(state(editors=["argos-by-ahrena"]))
        self.refused(state(editors=["argos-by-ahrena", "writer"]), "edited")

    def test_what_the_argos_said_stays_as_it_wrote_it(self) -> None:
        """#173/AC-4: every comment of the app counts, and one that is gone counts too."""
        note = {**second(), "node_id": "N3", "body": "a note of the Argos"}
        given = [ci(), second("request_changes"), second(), note]
        self.assertAnswer("approve", state(comments=given, edited={"N2": "argos-by-ahrena"}), "released")
        for node in ("N2", "N3"):
            self.assertAnswer("wait", state(comments=given, edited={node: "writer"}), "edited or deleted")
        for actor, wrote, word in (
            ("writer", "argos-by-ahrena", "wait"), ("writer", None, "wait"), (None, "argos-by-ahrena", "wait"),
            ("argos-by-ahrena", "argos-by-ahrena", "approve"), ("writer", "writer", "approve"),
        ):
            with self.subTest(actor=actor, wrote=wrote):
                why = "edited or deleted" if word == "wait" else "released"
                self.assertAnswer(word, state(events=[deleted(actor, wrote)]), why)

    def test_a_comment_of_the_argos_that_is_gone_counts_for_dependabot_too(self) -> None:
        """#173/AC-4"""
        given = {**dependabot(bump()), "comments": []}
        self.assertAnswer("dependabot", given, "own")
        self.assertAnswer("wait", {**given, "events": [deleted("writer", "argos-by-ahrena")]}, "edited or deleted")

    def test_an_old_approve_is_stale_until_the_head_is_known_to_only_merge_the_base(self) -> None:
        given = state(comments=[ci(commit=OLD)])
        _, line = self.gate(given)
        self.assertTrue(line.startswith(f"stale {OLD} "), line)
        self.allowed(given, BASE_MERGE_OF=OLD, SAME_DIFF_AS=OLD)
        self.refused(given, "stale", BASE_MERGE_OF="9" * 40, SAME_DIFF_AS="9" * 40)
        self.refused(state(comments=[session("request-changes", commit=OLD[:7]), ci(commit=OLD)]), "request_changes", BASE_MERGE_OF=OLD)

    def test_a_session_on_any_commit_the_head_carries_over_counts(self) -> None:
        """#116/AC-2: A approved, M1 and M2 merge the base, and a session asked for changes on M1."""
        first = "abcdef0" + "1" * 33
        given = state(comments=[ci(commit=OLD), session("request-changes", commit=first[:7])])
        self.refused(given, "request_changes", BASE_MERGE_OF=f"{OLD} {HEAD} {first}")
        given["comments"].append(session("approve", at="2026-12-21T10:30:00Z"))
        self.allowed(given, BASE_MERGE_OF=f"{OLD} {HEAD} {first}", SAME_DIFF_AS=OLD)

    def test_dependabots_own_commits_are_left_to_its_workflow(self) -> None:
        """#116/AC-2: never an approve, and only while every commit is Dependabot's, signed by GitHub."""
        self.assertTrue(self.gate(dependabot(bump()))[1].startswith("dependabot "))
        for name, given in NOT_ONLY_DEPENDABOT.items():
            with self.subTest(name):
                self.assertTrue(self.gate(given)[1].startswith("wait "))

    def test_a_review_that_refuses_a_dependabot_head_counts(self) -> None:
        """#116/AC-2: what was said about another head, by no writer, or as an approve, leaves it to its workflow."""
        for name, comments in DEPENDABOT_REFUSED.items():
            with self.subTest(name):
                self.assertTrue(self.gate({**dependabot(bump()), "comments": comments})[1].startswith("wait "))
        for comments in (
            [session("request-changes", commit=OLD[:7])], [ci("request_changes", blocking=1, commit=OLD)],
            [session("request-changes", login="stranger")], [ci(), session("approve")],
        ):
            self.assertAnswer("dependabot", {**dependabot(bump()), "comments": comments}, "Dependabot")

    def test_the_hold_refuses(self) -> None:
        """#116/AC-3"""
        self.refused(state(pull=held()), "argos:hold")

    def test_the_live_state_refuses(self) -> None:
        self.refused(state(pull={"state": "closed"}), "not open")
        self.refused(state(pull={"draft": True}), "draft")
        self.refused(state(pull={"head": {"sha": OLD, "repo": {"full_name": "o/r"}}}), "head moved")
        self.refused(state(pull={"head": {"sha": HEAD, "repo": None}}), "fork")

    def test_a_base_other_than_the_default_branch_refuses(self) -> None:
        """#168/AC-1"""
        self.refused(state(pull=based_on("feat/parent")), "stacked layer")

    def test_what_cannot_be_read_refuses(self) -> None:
        for denied in ("pulls/5", "issues/5/comments", "graphql", "collaborators"):
            with self.subTest(denied=denied):
                self.refused(state(comments=[session("approve"), ci()], deny=[denied]), "could not read")

    def test_a_run_is_read_only_when_asked(self) -> None:
        self.allowed(state(runs=[run(status="in_progress")]))
        self.refused(state(runs=[run(status="in_progress")]), "still running", REQUIRE_RUN="true")

    def test_the_run_on_the_head_must_have_completed_well(self) -> None:
        """#116/AC-2: a caller with the verdict job, and one pinned to a version without it."""
        refused = {
            "no run": [], "review failed": [run(argos="failure")], "review cancelled": [run(argos="cancelled")],
            "only skipped reviews": [run(argos="skipped")], "verdict failed": [run(verdict="failure")],
            "verdict skipped": [run(verdict="skipped")],
            "old pin failed": [run(argos="failure", verdict=None)],
            "a newer label event failed the verdict": [run(1), run(2, argos="skipped", verdict="failure")],
            "a newer run is queued": [run(1), run(2, status="queued", argos=None, verdict=None)],
            "the newest run has no job": [run(1), run(2, argos=None, verdict=None, second=None)],
            "the newest run failed to start": [run(1), empty(2, "startup_failure")],
            "cancelled before any job, after a failed review": [run(1, argos="failure", verdict="failure"), empty(2, "cancelled")],
            "cancelled before any job, after a failed verdict": [run(1, verdict="failure"), empty(2, "cancelled")],
            "cancelled with a job": [run(1), {**run(2, argos="cancelled", verdict=None), "conclusion": "cancelled"}],
        }
        for name, runs in refused.items():
            with self.subTest(name):
                self.refused(state(runs=runs), "Argos", REQUIRE_RUN="true")
        allowed = {
            "one run": [run()], "old pin": [run(verdict=None, second=None)],
            "an older failure": [run(1, argos="failure", verdict="failure"), run(2)],
            "a later label event": [run(1, verdict="failure"), run(2, argos="skipped")],
            "an old pin with a later skipped run": [run(1, verdict=None), run(2, argos="skipped", verdict=None)],
            "cancelled before any job, after a good review": [run(1), empty(2, "cancelled"), empty(3, "cancelled")],
            "cancelled before any job, between a good review and a label event": [run(1), empty(2, "cancelled"), run(3, argos="skipped")],
        }
        for name, runs in allowed.items():
            with self.subTest(name):
                self.allowed(state(runs=runs), REQUIRE_RUN="true")

    def test_the_verdict_that_ended_last_decides(self) -> None:
        """#173/AC-3: a label event during the second review fails the verdict, and the review's own run ends after it."""
        reviewing, label = run(1), run(2, argos="skipped", verdict="failure")
        for job, at in ((reviewing["jobs"][2], "2026-12-21T10:30:00Z"), (label["jobs"][2], "2026-12-21T10:05:00Z")):
            job["completed_at"] = at
        self.allowed(state(runs=[reviewing, label]), REQUIRE_RUN="true")
        label["jobs"][2]["completed_at"] = "2026-12-21T10:40:00Z"
        self.refused(state(runs=[reviewing, label]), "verdict", REQUIRE_RUN="true")

    def test_a_head_whose_only_runs_were_cancelled_before_any_job_has_no_review(self) -> None:
        """#116/AC-2: and while a run is still going, it is waited for."""
        cancelled = [empty(1, "cancelled"), empty(2, "cancelled")]
        self.assertAnswer("wait", state(runs=cancelled), "no Argos review ran", REQUIRE_RUN="true")
        going = run(3, status="in_progress", argos=None, verdict=None)
        self.assertAnswer("running", state(runs=[*cancelled, going]), "still running", REQUIRE_RUN="true")

    def test_the_job_names_the_callers_use_are_known(self) -> None:
        """platform-ontology publishes argos/verdict from its own job, next to a skipped job named `argos`."""
        own = run()
        own["jobs"][2]["name"] = "argos/verdict"
        self.allowed(state(runs=[own]), REQUIRE_RUN="true")
        own["jobs"][2]["conclusion"] = "failure"
        self.refused(state(runs=[own]), "verdict", REQUIRE_RUN="true")

    def test_a_verdict_that_only_waits_releases_nothing(self) -> None:
        """#177/AC-4: the job is green on a draft or a hold, and its steps tell it from a pass."""
        for conclusion, allowed in (("success", False), ("failure", False), (None, False), ("skipped", True)):
            with self.subTest(conclusion):
                ran = run()
                ran["jobs"][2]["steps"] = [
                    {"name": "Decides the verdict", "conclusion": "success"},
                    {"name": argos_merge_gate.PENDING_STEP, "conclusion": conclusion},
                ]
                given = state(runs=[ran])
                if allowed:
                    self.allowed(given, REQUIRE_RUN="true")
                else:
                    self.refused(given, "verdict", REQUIRE_RUN="true")

    def test_the_step_that_waits_has_the_name_the_gate_reads(self) -> None:
        """#177/AC-4"""
        self.assertEqual(TEXT.count(f"      - name: {argos_merge_gate.PENDING_STEP}\n"), 1)

    def test_the_skipped_verdict_of_a_draft_releases_nothing(self) -> None:
        """#177/AC-1: the run after the draft decides."""
        draft = run(1, argos="skipped", verdict="skipped")
        self.refused(state(runs=[draft]), "verdict", REQUIRE_RUN="true")
        self.allowed(state(runs=[draft, run(2)]), REQUIRE_RUN="true")

    def test_the_real_comments_in_the_cases(self) -> None:
        """#56, #130: argos-verdict-cases/<name>.json, and the first word of the answer in <name>.expected."""
        inputs = sorted(CASES.glob("*.json"))
        self.assertGreater(len(inputs), 20)
        self.assertLessEqual(set(STRICTER), {path.stem for path in inputs})
        for path in inputs:
            with self.subTest(path.stem):
                case = json.loads(path.read_text())
                pull = {"labels": [{"name": n} for n in case["labels"]], "head": {"sha": case["head"], "repo": {"full_name": "o/r"}}}
                comments = [{"node_id": "N", **c} for c in case["comments"]]
                given = state(pull=pull, comments=comments, permissions={w: "write" for w in case["writers"]})
                _, line = self.gate(given, PR=str(case["pr"]), HEAD=case["head"])
                expected = STRICTER.get(path.stem) or path.with_suffix(".expected").read_text().strip()
                self.assertEqual(line.split()[0], expected, line)


class ReusableMerge(Forge):
    """The merge job of argos.yml."""

    def merge(self, given: Json, **env: str) -> list[str]:
        done = self.attempt(given, **env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return self.writes()

    def attempt(self, given: Json, **env: str) -> subprocess.CompletedProcess[str]:
        bin_dir = self.root / "argos-merge-gate-bin"
        bin_dir.mkdir(exist_ok=True)
        # Only what the job downloads: a script it forgets is missing here too.
        job = self.job()
        for path in HERE.glob("*.*"):
            if f" {path.name}" in job:
                (bin_dir / path.name).write_text(path.read_text())
        script = self.root / "step.sh"
        script.write_text(step(MERGE_STEP))
        return self.execute(["bash", "-e", str(script)], given, **{"APP_ID": "1", "APP_TOKEN": "app", **self.git_env, **env})

    def test_a_refusal_that_cannot_turn_auto_merge_off_fails_the_job(self) -> None:
        """#116/AC-1: who turned it on cannot be read, the forge refuses to turn it off, or the app gave no token."""
        for denied in (["pulls/5 --jq", "pr view"], ["--disable-auto"]):
            with self.subTest(denied=denied):
                done = self.attempt(state(pull=held(), auto="Bot", deny=denied))
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assertIn("::error::", done.stdout)
        done = self.attempt(state(pull=held(), auto="Bot"), APP_TOKEN="")
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn("::error::", done.stdout)

    def test_the_job_knows_whether_the_org_has_the_app(self) -> None:
        self.assertIn("          APP_ID: ${{ vars.ARGOS_APP_ID }}\n", self.job())

    def job(self) -> str:
        return "\n".join(jobs()["merge"])

    def test_a_clean_approve_merges_that_head_with_the_apps_token(self) -> None:
        """#116/AC-1"""
        self.assertEqual(self.merge(state()), [f"gh pr merge 5 -R o/r --squash --auto --match-head-commit {HEAD} [token=app]"])

    def test_infra_665_is_not_merged_and_keeps_its_label(self) -> None:
        """#116/AC-1 #116/AC-2 #116/AC-3"""
        self.assertEqual(self.merge(state(comments=[session("request-changes"), ci()])), [])
        self.assertEqual(self.merge(state(comments=[session("request-changes"), ci(decision=HOLD_FOR_HUMAN)])), [])
        self.assertEqual(self.merge(state(pull=held())), [])

    def test_a_moved_head_and_a_stacked_layer_are_not_merged(self) -> None:
        self.assertEqual(self.merge(state(pull={"head": {"sha": OLD, "repo": {"full_name": "o/r"}}})), [])
        self.assertEqual(self.merge(state(pull=based_on("feat/parent"))), [])

    def test_a_refusal_turns_off_an_auto_merge_already_on(self) -> None:
        """#116/AC-1: a head approved earlier may have turned it on."""
        for name, given in {
            "hold": state(pull=held()), "session": state(comments=[session("request-changes"), ci()]),
            "session and Decisor": state(comments=[session("request-changes"), ci(decision=HOLD_FOR_HUMAN)]),
            "moved": state(pull={"head": {"sha": OLD, "repo": {"full_name": "o/r"}}}), "stacked": state(pull=based_on("feat/parent")),
        }.items():
            for auto in ENABLERS:
                with self.subTest(name, auto=auto):
                    self.assertEqual(self.merge({**given, "auto": auto}), [self.DISABLE])

    DISABLE = "gh pr merge 5 -R o/r --disable-auto [token=app]"

    MERGE = f"gh pr merge 5 -R o/r --squash --auto --match-head-commit {HEAD} [token=app]"

    def test_without_auto_merge_only_the_second_review_merges(self) -> None:
        """#173/AC-3 #173/AC-4 #173/AC-7: no label goes on, and no auto-merge stays without its approve."""
        for decision in (*RISKS, None):
            with self.subTest(decision=decision):
                self.assertEqual(self.merge(state(comments=[ci(decision=decision), second()])), [self.MERGE])
        refused: tuple[list[Json], ...] = ([], [second("request_changes")])
        cases = itertools.product((*RISKS, None), refused, ({}, recorded()), (False, *ENABLERS))
        for decision, opinions, pull, auto in cases:
            with self.subTest(decision=decision, opinions=len(opinions), pull=pull, auto=auto):
                given = state(comments=[ci(decision=decision), *opinions], pull=pull, auto=auto)
                self.assertEqual(self.merge(given), [self.DISABLE] if auto else [])

    def test_a_session_on_a_commit_the_head_carries_over_counts_with_an_approve_of_the_head(self) -> None:
        """#116/AC-2: the head only merges the base, and the CI Argos reviewed it again."""
        given, approved, first = self.updated_twice()
        head = given["listed_head"]
        self.assertEqual(self.merge({**given, "comments": [ci(commit=head)]}, HEAD=head), [self.MERGE.replace(HEAD, head)])
        for commit in (approved, first):
            with self.subTest(commit=commit[:7]):
                comments = [session("request-changes", commit=commit[:7]), ci(commit=head)]
                self.assertEqual(self.merge({**given, "comments": comments, "auto": "User"}, HEAD=head), [self.DISABLE])

    def test_a_head_that_cannot_be_read_is_not_merged(self) -> None:
        """#116/AC-2: without its parents or its history, a session on an earlier commit may be missed."""
        self.assertEqual(self.merge(state(deny=["r/commits/"])), [])
        self.fetch_from(self.root / "missing")
        self.assertEqual(self.merge(state(parents=2)), [])

    def test_without_the_app_nothing_is_merged(self) -> None:
        self.assertEqual(self.merge(state(), APP_ID="", APP_TOKEN=""), [])

    def test_the_job_waits_for_a_successful_verdict(self) -> None:
        """#116/AC-2 #173/AC-1: a second review that did not run does not keep the job from starting, a failed verdict does."""
        self.assertIn("    needs: [review, verdict]\n", self.job())
        good = {
            "inputs.auto-merge": True, "needs.review.result": "success", "needs.verdict.result": "success",
            "needs.verdict.outputs.pending": "", "needs.review.outputs.inherited": "", "needs.review.outputs.verdict": "approve",
            "needs.review.outputs.blocking": "0", "needs.review.outputs.fixed": "false",
        }
        self.assertTrue(condition("merge", good))
        # Without a status function, the job would be skipped with the second review: success() reads every ancestor. (#173)
        self.assertRegex(self.job(), r"if: >-\n\s+!cancelled\(\)")
        self.assertFalse(condition("merge", good, cancelled=True))
        blocked: dict[str, list[object]] = {
            "inputs.auto-merge": [False], "needs.review.result": ["failure", "skipped", "cancelled"],
            "needs.verdict.result": ["failure", "skipped", "cancelled"], "needs.review.outputs.inherited": ["true"],
            "needs.review.outputs.verdict": ["request_changes", "comment", ""], "needs.review.outputs.blocking": ["1", ""],
            "needs.review.outputs.fixed": ["true"], "needs.verdict.outputs.pending": ["true"],
        }
        for name, values in blocked.items():
            for value in values:
                with self.subTest(name, value=value):
                    self.assertFalse(condition("merge", {**good, name: value}))

    def test_the_review_job_hands_over_what_the_conditions_read(self) -> None:
        review = "\n".join(jobs()["review"])
        names = (("inherited", "inherit"), ("verdict", "argos"), ("blocking", "argos"), ("fixed", "argos"), ("decision", "argos"))
        for name, source in names:
            self.assertIn(f"      {name}: ${{{{ steps.{source}.outputs.{name} }}}}\n", review)

    def test_only_the_merge_job_merges(self) -> None:
        """#116/AC-2"""
        for name, lines in jobs().items():
            code = "\n".join(line for line in lines if not line.strip().startswith("#"))
            self.assertEqual(len(re.findall(r"gh pr merge .*--auto\b", code)), 1 if name == "merge" else 0, name)

    def test_the_job_asks_for_nothing_an_old_caller_does_not_give(self) -> None:
        """A reusable that asks for more than its caller grants does not start."""
        self.assertEqual(permissions(jobs()["merge"]), {"contents": "read", "pull-requests": "read"})

    def test_the_gate_comes_from_the_commit_of_the_reusable(self) -> None:
        job = self.job()
        self.assertIn("job.workflow_sha", job)
        self.assertIn("^[0-9a-f]{40}$", job)
        self.assertNotIn("actions/checkout", job)
        # Both callers ask through the script that adds the commits the head carries over, and it runs the gate isolated.
        self.assertIn("argos-merge-decision.sh", HERALD)
        self.assertNotIn("argos_merge_gate.py\"", job + HERALD)
        self.assertIn('python3 -I "$here/argos_merge_gate.py"', (HERE / "argos-merge-decision.sh").read_text(encoding="utf-8"))
        self.assertIn("environment: ${{ inputs.environment || null }}", job)


class ReusableHold(unittest.TestCase):
    def test_the_reusable_never_adds_or_removes_the_hold(self) -> None:
        """#116/AC-3: argos:hold is a person's label. The verdict script still puts back one a non-admin removed."""
        for name, text in {"argos.yml": TEXT, "argos-auto-merge.yml": HERALD}.items():
            with self.subTest(name):
                code = "\n".join(line for line in text.splitlines() if not line.strip().startswith("#"))
                for call in ("argos:hold", "gh pr edit", "gh label", "--remove-label", "DELETE"):
                    self.assertNotIn(call, code)
                # The herald's label for a head that no second review could read; argos.yml adds none to
                # the PR. Its follow-ups job makes the follow-ups' own label in the repository, after the merge.
                labels = 1 if name == "argos-auto-merge.yml" else 0
                on_the_pr = code.split("\n  follow-ups:\n", 1)[0]
                self.assertEqual(on_the_pr.count("/labels"), labels)
                self.assertEqual(code.count("/labels\" -f 'labels[]=argos:second-review'"), labels)

    def test_the_reusable_no_longer_merges_with_a_label(self) -> None:
        """#173/AC-7: the interim rule is gone from the job that merges."""
        for gone in ("approve-with-risk", "unrecorded", "argos:second-review"):
            self.assertNotIn(gone, TEXT)

    def test_the_label_of_a_recorded_risk_is_declared(self) -> None:
        """#116/AC-1"""
        self.assertIn('- name: "argos:second-review"\n', (HERE.parent / "labels.yml").read_text(encoding="utf-8"))

    def test_the_decisor_does_not_turn_auto_merge_off_in_the_review_job(self) -> None:
        """#116/AC-1"""
        at = TEXT[TEXT.index(AUTO_OFF_STEP) :]
        self.assertNotIn("DECISION", at[: at.index("\n      - name:")])

    def test_a_non_approval_still_turns_auto_merge_off(self) -> None:
        self.assertIn("--disable-auto", step(AUTO_OFF_STEP))


class Truncated(Forge):
    """The review of a diff over the cap: its published body has to say what the job decided."""

    def published(self, comment: str) -> str:
        script = step(REVIEW_STEP)
        block = script[script.index("# hold-begin") : script.index("# hold-end")]
        (self.root / "review.json").write_text(json.dumps({"verdict": "approve", "findings": [], "comment": comment}))
        (self.root / "block.sh").write_text("write_outputs() { :; }\ndiff_truncated=true\n" + block)
        done = self.execute(["bash", "-e", str(self.root / "block.sh")], state())
        self.assertEqual(done.returncode, 0, done.stderr)
        body = json.loads((self.root / "review.json").read_text())["comment"]
        return f"{body}\n\n<sub>commit {HEAD} · modo comment</sub>\n"

    def test_an_approve_of_a_cut_diff_is_refused_by_the_gate_and_by_the_verdict(self) -> None:
        """#116/AC-2: the runtime's header said approve and auto_merge, and both scripts read only the body."""
        real = ci()["body"].split("\n\n<sub>commit")[0]
        for name, comment in {"with the marker": real, "without the marker": real.removeprefix("<!-- ahrena-review -->\n")}.items():
            with self.subTest(name):
                body = self.published(comment)
                self.assertIn("**Verdict:** `comment`", body)
                self.assertIn("**Decisor:** `hold_for_human", body)
                self.assertNotIn("`approve`", body)
                self.assertIn("🔴 **0** bloqueantes", body)
                done = self.execute([sys.executable, "-I", str(GATE)], state(comments=[{**ci(), "body": body}]))
                self.assertTrue(done.stdout.startswith("wait "), done.stdout)
                review = argos_verdict.Review(body, "2026-12-21T10:12:00Z", trusted=True)
                self.assertTrue(argos_verdict.readable(review))
                pull = argos_verdict.PullRequest(draft=False, held=False, head=HEAD, review=review, hold_event=None, argos_result="success")
                self.assertFalse(argos_verdict.decide(pull).passed)


class Publish(Forge):
    """The step that publishes the opinion."""

    def publish(self, **env: str) -> subprocess.CompletedProcess[str]:
        (self.root / "review.json").write_text(json.dumps({"comment": "<!-- ahrena-review -->\nopinion"}))
        script = self.root / "publish.sh"
        script.write_text(step(PUBLISH_STEP))
        given = {
            "AUTHOR": "github-actions[bot]", "MODE": "comment", "VERDICT": "request_changes", "FOLLOWUPS": "", "BASE": "main-tip", **env,
        }
        # The step's git answers the one question it may ask here. (#173)
        merge_base = 'git() { [ "$*" = "merge-base $BASE $HEAD" ] && echo ' + "b" * 40 + '; }; . "$1"'
        return self.execute(["bash", "-e", "-c", merge_base, "-", str(script)], state(comments=[]), **given)

    def test_the_footer_names_the_commit_and_the_base_of_the_diff(self) -> None:
        """#173/AC-3"""
        done = self.publish(APP_ID="1", APP_TOKEN="app")
        self.assertEqual(done.returncode, 0, done.stderr)
        body = (self.root / "comment.md").read_text(encoding="utf-8")
        self.assertEqual(argos_verdict.read(argos_verdict.Review(body, "", trusted=True)), (HEAD, "b" * 40))

    def test_an_app_without_a_token_publishes_nothing_and_fails(self) -> None:
        """#116/AC-2: under another author the app's older approve of the head would still be the one read."""
        done = self.publish(APP_ID="1", APP_TOKEN="")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("::error::", done.stdout)
        self.assertNotIn("comment", self.log.read_text())

    def test_with_the_token_or_without_the_app_the_opinion_goes_out(self) -> None:
        for name, env in {"token": {"APP_ID": "1", "APP_TOKEN": "app"}, "no app": {"APP_ID": "", "APP_TOKEN": ""}}.items():
            with self.subTest(name):
                done = self.publish(**env)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("gh pr comment 5 ", self.log.read_text())

    def test_the_step_is_told_about_the_app(self) -> None:
        at = TEXT[TEXT.index(PUBLISH_STEP) :]
        env = at[: at.index("        run: |")]
        self.assertIn("          APP_ID: ${{ vars.ARGOS_APP_ID }}\n", env)
        self.assertIn("          APP_TOKEN: ${{ steps.app.outputs.token }}\n", env)


class Herald(Forge):
    """The step of argos-auto-merge.yml."""

    def sweep(self, given: Json, author: str = "writer") -> tuple[list[str], str]:
        given = copy.deepcopy(given)
        pull = given["pull"]
        given["list"] = [{
            "number": 5, "isDraft": pull["draft"], "isCrossRepository": False, "author": {"login": author},
            "autoMergeRequest": {} if given["auto"] else None, "mergeStateStatus": given.get("merge_state", "BLOCKED"),
            "labels": pull["labels"], "headRefOid": given.get("listed_head", HEAD), "baseRefName": pull["base"]["ref"],
        }]
        at = HERALD[HERALD.index(HERALD_STEP) :]
        lines = at[at.index("        run: |\n") + len("        run: |\n") :].splitlines()
        script = self.root / "herald.sh"
        script.write_text("\n".join(line[10:] for line in lines) + "\n")
        done = self.execute(["bash", "-e", str(script)], given, OWNER="o", **self.git_env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return self.writes(), done.stdout

    MERGE = f"gh pr merge 5 -R o/r --auto --squash --match-head-commit {HEAD} [token=job]"
    DISABLE = "gh pr merge 5 -R o/r --disable-auto [token=job]"

    def assertRefused(self, given: Json, why: str) -> None:
        """Never enabled, and turned off when it was on, whoever turned it on."""
        writes, out = self.sweep(given)
        self.assertEqual(writes, [], out)
        self.assertIn(why, out)
        for auto in ENABLERS:
            with self.subTest(auto=auto):
                writes, out = self.sweep({**given, "auto": auto})
                self.assertEqual(writes, [self.DISABLE], out)

    def assertPersonsStays(self, given: Json, why: str) -> None:
        """Never enabled; left on when a person turned it on, and off otherwise."""
        self.assertEqual(self.sweep(given)[0], [])
        writes, out = self.sweep({**given, "auto": "User"})
        self.assertEqual(writes, [], out)
        self.assertIn(why, out)
        self.assertIn("ligado por uma pessoa", out)
        for auto in ("Bot", True):
            with self.subTest(auto=auto):
                writes, out = self.sweep({**given, "auto": auto})
                self.assertEqual(writes, [self.DISABLE], out)

    def test_a_clean_approve_on_the_default_branch_is_enabled(self) -> None:
        """#168/AC-3 #116/AC-1: with the verdict job, and for a caller pinned to a version without it."""
        self.assertEqual(self.sweep(state())[0], [self.MERGE])
        self.assertEqual(self.sweep(state(runs=[run(verdict=None, second=None)]))[0], [self.MERGE])

    def test_without_auto_merge_only_the_second_review_enables(self) -> None:
        """#173/AC-3 #173/AC-4 #173/AC-7: the same answer as the merge job's, and no label."""
        for decision in (*RISKS, None):
            with self.subTest(decision=decision):
                first = ci(decision=decision)
                self.assertEqual(self.sweep(state(comments=[first, second()]))[0], [self.MERGE])
                self.assertRefused(state(comments=[first]), "no second review approved")
                self.assertRefused(state(comments=[first], pull=recorded()), "no second review approved")
                self.assertRefused(state(comments=[first, second("request_changes")]), "asked for changes")

    def test_a_second_review_that_did_not_conclude_is_refused(self) -> None:
        """#173/AC-5: its job failed, so the verdict did."""
        runs = [run(second="failure", verdict="failure")]
        self.assertRefused(state(comments=[ci(decision=HOLD_FOR_HUMAN)], runs=runs), "verdict")

    def test_an_approve_already_enabled_is_left_alone_and_a_branch_behind_is_updated(self) -> None:
        self.assertEqual(self.sweep(state(auto=True))[0], [])
        self.assertEqual(self.sweep(state(auto=True, merge_state="BEHIND"))[0], ["gh pr update-branch 5 -R o/r [token=job]"])

    def test_a_run_still_in_progress_is_waited_for(self) -> None:
        """#116/AC-2: infra#673 was merged 7 s before its Argos run finished."""
        self.assertPersonsStays(state(runs=[run(status="in_progress", verdict=None)]), "still running")
        self.assertPersonsStays(state(runs=[run(status="in_progress", verdict=None)], comments=[ci(decision=HOLD_FOR_HUMAN)]), "still running")

    def test_a_push_without_a_verdict_yet_turns_auto_merge_off(self) -> None:
        """#56, #116/AC-2: whoever turned it on, as before: nothing was said about this head."""
        going = [run(status="in_progress", argos=None, verdict=None)]
        self.assertRefused(state(comments=[], runs=going), "no CI Argos comment")
        self.assertRefused(state(comments=[ci(commit=OLD)], runs=going), "approve")

    def test_a_failed_verdict_is_refused(self) -> None:
        """#116/AC-2"""
        self.assertRefused(state(runs=[run(verdict="failure")]), "verdict")

    def test_infra_665_is_refused(self) -> None:
        """#116/AC-2"""
        self.assertRefused(state(comments=[session("request-changes"), ci()]), "request_changes")

    LABEL = "gh api repos/o/r/issues/5/labels -f labels[]=argos:second-review [token=job]"

    def test_a_risk_the_decisor_saw_is_recorded_before_the_merge(self) -> None:
        """#116/AC-1 #173/AC-7: only under a version without the second review, also when auto-merge is already on."""
        for decision in RISKS:
            given = state(comments=[ci(decision=decision)], **OLD_PIN)
            with self.subTest(decision=decision):
                self.assertEqual(self.sweep(given)[0], [self.LABEL, self.MERGE])
                for auto in ENABLERS:
                    self.assertEqual(self.sweep({**given, "auto": auto})[0], [self.LABEL])
        self.assertEqual(self.sweep(state(comments=[ci(decision=HOLD_FOR_HUMAN)], pull=recorded(), **OLD_PIN))[0], [self.MERGE])
        self.assertEqual(self.sweep(state(pull=recorded()))[0], [self.MERGE])

    def test_a_risk_that_cannot_be_recorded_is_not_merged(self) -> None:
        """#116/AC-1: a bot's auto-merge is turned off, and the one a person turned on stays."""
        given = state(comments=[ci(decision=HOLD_FOR_HUMAN)], deny=["issues/5/labels"], merge_state="BEHIND", **OLD_PIN)
        for auto, then in ((False, []), ("User", []), ("Bot", [self.DISABLE]), (True, [self.DISABLE])):
            with self.subTest(auto=auto):
                writes, out = self.sweep({**given, "auto": auto})
                self.assertEqual(writes, [self.LABEL, *then], out)
                self.assertIn("::warning::", out)

    def test_an_unreadable_decision_is_refused(self) -> None:
        """#116/AC-1"""
        self.assertRefused(state(comments=[ci(decision=None)]), "Decisor")

    def test_a_hold_is_refused_whatever_the_decisor_said(self) -> None:
        """#116/AC-1 #116/AC-3: auto-merge on a held pull request used to stay on."""
        self.assertRefused(state(pull=held()), "argos:hold")
        self.assertRefused(state(pull=held(), comments=[ci(decision=HOLD_FOR_HUMAN)]), "argos:hold")
        self.assertRefused(state(comments=[session("request-changes"), ci(decision=HOLD_FOR_HUMAN)]), "request_changes")

    def test_a_stacked_layer_is_refused(self) -> None:
        """#168/AC-1 #168/AC-2 #168/AC-5"""
        self.assertRefused(state(pull=based_on("feat/parent")), "stacked layer")

    def test_a_head_that_moved_after_the_listing_is_refused(self) -> None:
        self.assertRefused(state(listed_head=OLD), "head moved")

    def test_dependabot_keeps_the_auto_merge_its_own_workflow_turned_on(self) -> None:
        """The Argos never reviews Dependabot: the herald neither enables nor disables."""
        for auto in (False, "Bot"):
            writes, out = self.sweep({**dependabot(bump()), "auto": auto}, author="app/dependabot")
            self.assertEqual(writes, [], out)

    def test_a_dependabot_head_a_review_refused_has_auto_merge_turned_off(self) -> None:
        """#116/AC-2"""
        for name, comments in DEPENDABOT_REFUSED.items():
            with self.subTest(name):
                writes, out = self.sweep({**dependabot(bump()), "comments": comments, "auto": "Bot"}, author="app/dependabot")
                self.assertEqual(writes, [self.DISABLE], out)

    def test_a_dependabot_pull_request_with_anything_else_in_it_has_auto_merge_turned_off(self) -> None:
        """#116/AC-2: a writer's commit on a Dependabot branch is reviewed by no one."""
        for name, given in NOT_ONLY_DEPENDABOT.items():
            with self.subTest(name):
                writes, out = self.sweep({**given, "auto": "Bot"}, author="app/dependabot")
                self.assertEqual(writes, [self.DISABLE], out)

    def test_a_session_on_an_update_between_the_approve_and_the_head_counts(self) -> None:
        """#116/AC-2: it was skipped when a second update of the branch came after it."""
        given, approved, first = self.updated_twice()
        self.assertEqual(self.sweep(given)[0], [self.MERGE.replace(HEAD, given["listed_head"])])
        for commit in (approved, first, given["listed_head"]):
            with self.subTest(commit=commit[:7]):
                self.assertRefused({**given, "comments": [ci(commit=approved), session("request-changes", commit=commit[:7])]}, "request_changes")

    def test_a_session_on_a_commit_the_head_carries_over_counts_with_an_approve_of_the_head(self) -> None:
        """#116/AC-2: the head only merges the base, and the CI Argos reviewed it again, or reviewed the update before it."""
        given, approved, first = self.updated_twice()
        head = given["listed_head"]
        self.assertEqual(self.sweep({**given, "comments": [ci(commit=head)]})[0], [self.MERGE.replace(HEAD, head)])
        for said, reviewed in ((approved, head), (first, head), (approved, first)):
            with self.subTest(said=said[:7], reviewed=reviewed[:7]):
                comments = [session("request-changes", commit=said[:7]), ci(commit=reviewed)]
                self.assertRefused({**given, "comments": comments}, "request_changes")

    def test_a_second_opinion_is_carried_to_a_head_with_the_same_diff_only(self) -> None:
        """#173/AC-3: a clean merge of the base that touched the lines around the change makes another diff."""
        for near, expected in ((False, True), (True, False)):
            with self.subTest(near=near):
                shutil.rmtree(self.root / "origin", ignore_errors=True)
                given, approved, first = self.updated_around(near)
                given["comments"] = [ci(commit=first, decision=HOLD_FOR_HUMAN), second(commit=approved)]
                merge = self.MERGE.replace(HEAD, given["listed_head"])
                self.assertEqual(self.sweep(given)[0], [merge] if expected else [])

    def test_a_merge_changed_by_hand_carries_nothing_over(self) -> None:
        """The approve of the head stands alone, and one of an earlier commit does not reach it."""
        given, approved, first = self.updated_twice(resolved=True)
        head = given["listed_head"]
        comments = [session("request-changes", commit=first[:7]), ci(commit=head)]
        self.assertEqual(self.sweep({**given, "comments": comments})[0], [self.MERGE.replace(HEAD, head)])
        self.assertRefused({**given, "comments": [ci(commit=approved)]}, "approve")

    def test_a_head_whose_first_parent_is_the_base_carries_over_the_second(self) -> None:
        """#116/AC-2: the branch was merged into the base's commit, and not the other way round."""
        for merges in (("reversed",), ("update", "reversed"), ("reversed", "update")):
            with self.subTest(merges=merges):
                shutil.rmtree(self.root / "origin", ignore_errors=True)
                given, said = self.imported(*merges)
                self.assertEqual(self.sweep(given)[0], [self.MERGE.replace(HEAD, given["listed_head"])])
                comments = [session("request-changes", commit=said[:7]), *given["comments"]]
                self.assertRefused({**given, "comments": comments}, "request_changes")

    def test_a_reversed_merge_changed_by_hand_carries_nothing_over(self) -> None:
        given, said = self.imported("reversed by hand")
        comments = [session("request-changes", commit=said[:7]), *given["comments"]]
        self.assertEqual(self.sweep({**given, "comments": comments})[0], [self.MERGE.replace(HEAD, given["listed_head"])])

    def test_a_head_that_carries_over_more_than_100_commits_is_refused(self) -> None:
        """#116/AC-2: the walk ends, and what it did not read is not taken for silence."""
        given, _ = self.imported(*["update"] * 100)
        self.assertEqual(self.sweep(given)[0], [self.MERGE.replace(HEAD, given["listed_head"])])
        shutil.rmtree(self.root / "origin")
        given, _ = self.imported(*["update"] * 101)
        writes, out = self.sweep({**given, "auto": "User"})
        self.assertEqual(writes, [self.DISABLE], out)
        self.assertIn("more than 100", out)

    def test_a_head_that_cannot_be_read_is_refused(self) -> None:
        """#116/AC-2: without its parents or its history, a session on an earlier commit may be missed."""
        self.assertRefused(state(deny=["r/commits/"]), "could not")
        self.fetch_from(self.root / "missing")
        self.assertRefused(state(parents=2), "could not")

    def test_an_inherited_approve_needs_a_head_that_only_merges_the_base(self) -> None:
        """An approve of an older commit, on a head that is no merge, is not carried over."""
        self.assertRefused(state(comments=[ci(commit=OLD)]), "approve")

    def test_the_header_no_longer_says_github_refuses_a_stacked_layer(self) -> None:
        """#168/AC-4"""
        self.assertNotIn("não aceita auto-merge no GitHub", HERALD)
        self.assertIn("stacked layer", HERALD)


if __name__ == "__main__":
    unittest.main()
