#!/usr/bin/env python3
"""Whether a bot may merge a pull request (barte-ai-services/.github#116, #168).

One rule for the two bots that merge: the merge job of the reusable argos.yml (argos-by-ahrena) and
argos-auto-merge.yml (herald-barte). It allows a merge only when all of this holds for the current head:
- the pull request is open, not a draft, not from a fork, at the head the caller read, based on the
  repository's default branch, and without argos:hold;
- no one else edited or deleted a comment of the CI Argos, and its newest review approves that head with
  0 blockers, and is not a `fixed:` one;
- that review read the diff against the merge base the head has now (#173);
- the newest opinion of the second review on that head, if any, is an approve, and without one its Decisor
  answered `auto_merge` (#173). The second review is a job of argos.yml, and its opinion a comment of the same app.
  An approve counts for the base it read, and a request for changes for any;
- the newest marker the review sessions left on that head, if any, is an approve.
The two sources are read apart: a later CI approve does not hide a session that asked for changes, as
in infra#665; a later session approve on the same head does. Only a writer of the repository speaks
for a session. What is missing, unreadable or unknown refuses.

A Decisor that did not answer `auto_merge`, or that cannot be read, never waits for a person: the second review
decides. The one exception is a head reviewed by a version from before #173. The argos.yml of the default branch
names the version: it pins one commit of the reusable, the run that reviewed the head ran exactly that commit and
ended well, and the text of that commit has no job for the second review. A caller of a branch or a tag has no
exception. It needs REQUIRE_RUN, and such a head keeps the rule it was reviewed under: a decision that can be read
releases it once the caller adds argos:second-review, and the caller does not merge if it cannot. A pull request
that changes its own argos.yml does not get the exception. Remove the exception, `approve-with-risk` and the
label when no repository pins a version without the job.

Environment: GH_TOKEN, REPO, PR, HEAD, and optionally
- BASE_MERGE_OF: every commit the head carries over, separated by whitespace, once the caller proved that
  what follows them only merges the base (argos-merge-decision.sh). What asked for changes on any of them holds
  for the head;
- SAME_DIFF_AS: those of them whose diff against the base is the head's. Only an approve of these holds for the head;
- REQUIRE_RUN=true: the Argos run on the head must also have completed well. The Actions API answers
  this, because the herald's app reads neither check runs nor commit statuses.

It prints one line and exits 0 only on approve:
- `approve <why>`: a bot may merge;
- `approve-with-risk <why>`: the exception above, after the caller added argos:second-review. The
  exit code is 1, so that a caller that does not know this answer does not merge;
- `running <why>`: all that is missing is an Argos run on the head that has not ended. An auto-merge that a
  person turned on stays;
- `stale <sha> <why>`: the approve is of an earlier commit, for the caller to prove BASE_MERGE_OF;
- `dependabot <why>`: every commit is Dependabot's own, and no review refused it. The Argos does not ask for one, and
  dependabot-auto-merge.yml decides;
- `wait <why>`: anything else. No auto-merge stays on, whoever turned it on.
"""

from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

# `python3 -I` leaves this directory off sys.path, and argos_verdict.py is next to this file.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from argos_verdict import (  # noqa: E402
    ALTERED, ARGOS, HOLD, MARKER, MAX_ROUNDS, OTHER_BASE, PERSON_DECIDES, Opinion, Review, Spoken, approves, counted,
    decided, gh, merge_base, newest, pages, read_another_base, reviewed, rounds, spoken,
)

SESSION = "<!-- ahrena-review:"
SESSION_MARKER = re.compile(r"<!-- ahrena-review:(\d+):([0-9a-f]{7,40})?(?: verdict=([a-z_-]+) -->)?")
WRITERS = ("admin", "maintain", "write")
DEPENDABOT = "dependabot[bot]"
SECOND_REVIEW = "argos:second-review"
# The name argos.yml gives the second review's job, and the line that gives it. (#173)
SECOND_JOB = "second-review"
HAS_SECOND_JOB = re.compile(rf"^\s+(?:name:\s*)?['\"]?{SECOND_JOB}\b", re.MULTILINE)
# A repository calls the reusable from a workflow of the same path. (#173)
CALLER = ".github/workflows/argos.yml"
REUSABLE = "barte-ai-services/.github"
CALL = re.compile(rf"^\s*(?:-\s+)?uses:\s*['\"]?{re.escape(f'{REUSABLE}/{CALLER}')}@([^\s'\"#]+)", re.MULTILINE)
# The API lists at most this many files of a pull request. (#173)
FILES_LISTED = 3000
# The API lists at most this many commits of a pull request.
COMMITS_LISTED = 250
RUNNING = "an Argos run on the head is still running"
NO_REVIEW = "no Argos review ran on the head"
NO_VERDICT = "the Argos verdict job on the head did not succeed"
# The step of the verdict job that runs only for a draft or argos:hold. The job is green then, and released nothing. (#177)
PENDING_STEP = "Publishes argos/verdict as pending"
# Any: the GitHub API's JSON; each reader takes the fields it needs, and a missing one raises, which refuses.
Json = dict[str, Any]


@dataclass(frozen=True)
class Head:
    """The head, the commits it carries over, and those of them that have the head's diff. (#173)"""

    sha: str
    carried: tuple[str, ...] = ()
    same_diff: tuple[str, ...] = ()

    @property
    def commits(self) -> tuple[str, ...]:
        """What asked for changes on any of these holds for the head."""
        return (self.sha, *self.carried)

    @property
    def approvable(self) -> tuple[str, ...]:
        """An approve of any of these holds for the head."""
        return (self.sha, *(c for c in self.carried if c in self.same_diff))


def pull_refusal(pull: Json, repo: str, head: str) -> str | None:
    base, source = pull["base"], pull["head"]
    default = base["repo"]["default_branch"]
    if pull["state"] != "open":
        return "the pull request is not open"
    if pull["draft"]:
        return "the pull request is a draft"
    if source["repo"] is None or source["repo"]["full_name"] != repo:
        return "the pull request comes from a fork"
    if source["sha"] != head:
        return f"the head moved to {source['sha'][:7]}"
    if base["ref"] != default:
        return f"stacked layer: the base {base['ref']} is not the default branch {default}"
    if HOLD in [label["name"] for label in pull["labels"]]:
        return f"{HOLD}: a person holds it"
    return None


def author(comment: Json) -> str:
    # The account of a deleted user comes as null.
    login: str = (comment["user"] or {}).get("login", "")
    return login


def only_dependabot(commits: list[Json], head: str) -> bool:
    """Every commit is one that GitHub made and signed for Dependabot.

    The author is not enough, even on a signed commit: a writer can put Dependabot's e-mail there and sign
    with their own key. GitHub is then not the committer.
    """
    return (
        head in [commit["sha"] for commit in commits]
        and len(commits) < COMMITS_LISTED
        and all(
            (commit["author"] or {}).get("login") == DEPENDABOT
            and (commit["committer"] or {}).get("login") == "web-flow"
            and commit["commit"]["verification"]["verified"] is True
            for commit in commits
        )
    )


def writes(repo: str, login: str) -> bool:
    try:
        return gh(f"repos/{repo}/collaborators/{login}/permission")["permission"] in WRITERS
    except subprocess.CalledProcessError as error:
        if "HTTP 404" in error.stderr:
            return False
        raise


def session_refusal(comments: list[Json], repo: str, number: str, commits: tuple[str, ...]) -> str | None:
    for comment in sorted(comments, key=lambda c: c["updated_at"], reverse=True):
        if not comment["body"].startswith(SESSION):
            continue
        match = SESSION_MARKER.match(comment["body"])
        pr, sha, verdict = match.groups() if match else (number, None, None)
        # A marker whose commit cannot be read may be about this head.
        if pr != number or (sha and not any(c.startswith(sha) for c in commits)) or not writes(repo, author(comment)):
            continue
        said = (verdict or "unreadable").replace("-", "_")
        return None if said == "approve" and sha else f"the newest review session on the head says {said}"
    return None


def ci_refusal(comment: Json) -> str | None:
    review = Review(comment["body"], comment["updated_at"], trusted=True)
    if not approves(review, reviewed(review) or ""):
        return "the CI Argos has not approved with 0 blockers"
    return None


def run_answer(repo: str, head: str) -> tuple[str | None, Json | None]:
    """Why the runs on the head refuse, or None and the one that reviewed it.

    The review job, and the verdict job where the caller's version has one, must have ended well.
    """
    listed = gh(f"repos/{repo}/actions/workflows/argos.yml/runs?head_sha={head}&per_page=100")
    runs = [r for r in listed["workflow_runs"] if r["event"] in ("pull_request", "pull_request_target")]
    if not runs:
        return "no Argos run on the head", None
    if listed["total_count"] > 100:
        return "too many Argos runs on the head to read", None
    ended = [r for r in runs if r["status"] == "completed"]
    # A failure already known is the reason, also while another run is still going.
    refusal, reviewing = ended_answer(repo, ended) if ended else (NO_REVIEW, None)
    if len(ended) < len(runs) and refusal in (None, NO_REVIEW):
        return RUNNING, None
    return refusal, reviewing


def released_by(job: Json) -> bool:
    """The verdict job passed the head, and did not only say that it waits for a person. (#177)"""
    waits = any(step["name"] == PENDING_STEP and step["conclusion"] != "skipped" for step in job.get("steps") or [])
    return job["conclusion"] == "success" and not waits


def ended_answer(repo: str, runs: list[Json]) -> tuple[str | None, Json | None]:
    # When each verdict ended, and how. (#173)
    verdicts: list[tuple[str, bool]] = []
    for run in sorted(runs, key=lambda r: r["run_started_at"], reverse=True):
        jobs = gh(f"repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
        if not jobs:
            # GitHub cancels a run that waits in a concurrency group when a newer event arrives: it said nothing.
            if run["conclusion"] == "cancelled":
                continue
            return "an Argos run on the head has no job", None
        # `argos / verdict`, or `argos/verdict`: a caller's own job, or the check run listed with the jobs.
        ended = [(job["name"].split("/")[-1].strip(), job["conclusion"]) for job in jobs]
        said = [(job.get("completed_at") or run["run_started_at"], released_by(job))
                for job, (name, _) in zip(jobs, ended) if name == "verdict"]
        if said:
            verdicts.append((max(at for at, _ in said), all(good for _, good in said)))
        # A label event skips the review: the one before it decides.
        reviews = [conclusion for name, conclusion in ended if name == "argos" and conclusion != "skipped"]
        if reviews:
            # The verdict that ended last is the one the check shows. A label event that came in while the reviews (#173)
            # ran started later and ended first. (#173)
            if verdicts and not max(verdicts)[1]:
                return NO_VERDICT, None
            if any(conclusion != "success" for conclusion in reviews):
                return "the Argos review job on the head did not succeed", None
            return None, run
    return (NO_VERDICT if verdicts and not max(verdicts)[1] else NO_REVIEW), None


def workflow(repo: str, ref: str) -> str:
    """The text of argos.yml in a repository, at a ref."""
    return base64.b64decode(gh(f"repos/{repo}/contents/{CALLER}?ref={quote(ref, safe='')}")["content"]).decode()


def before_second_review(repo: str, branch: str, run: Json) -> bool:
    """The run is of the one version the default branch pins, and that version has no second review. (#173)

    The version is a commit, and its own text tells whether it has the job.
    """
    pins = CALL.findall(workflow(repo, branch))
    if run["conclusion"] != "success" or len(pins) != 1 or not re.fullmatch(r"[0-9a-f]{40}", pins[0]):
        return False
    ran = [(called["path"].split("@")[0], called["sha"]) for called in run.get("referenced_workflows") or []]
    if ran != [(f"{REUSABLE}/{CALLER}", pins[0])]:
        return False
    text = workflow(REUSABLE, pins[0])
    return "\njobs:" in text and not HAS_SECOND_JOB.search(text)


def picks_its_reviewer(repo: str, number: str) -> bool:
    """The pull request changes the workflow that calls the Argos, or has too many files to tell."""
    files = pages(f"repos/{repo}/pulls/{number}/files?per_page=100")
    return len(files) >= FILES_LISTED or any(CALLER in (f["filename"], f.get("previous_filename")) for f in files)


def dependabot_answer(ci: list[Json], commits: tuple[str, ...]) -> str:
    """No review is due on Dependabot's own commits, but one that refused them counts."""
    # A comment whose commit cannot be read may be about this head.
    about = [c for c in ci if reviewed(Review(c["body"], c["updated_at"], trusted=True)) in (None, *commits)]
    refusal = ci_refusal(about[-1]) if about else None
    return f"wait {refusal}" if refusal else "dependabot every commit is Dependabot's own: its workflow decides"


def released(decision: str | None, opinions: tuple[Opinion, ...], commits: tuple[str, ...]) -> str | None:
    """The answer the two reviews give, when everything else allows the merge. (#173)

    The round limit is read first, then the newest opinion of the second review on the commits: one that asks for
    changes waits. None when no second review spoke and the Decisor did not answer `auto_merge`.
    """
    if rounds(opinions) >= MAX_ROUNDS:
        return f"wait {PERSON_DECIDES}"
    opinion = newest(opinions, commits)
    if opinion is not None and not opinion.approved:
        return f"wait the second review asked for changes on {opinion.commit[:7]}"
    if decision == "auto_merge":
        return f"approve the Argos released {commits[0][:7]}"
    if opinion is None:
        return None
    return f"approve the Argos released {commits[0][:7]}, and so did the second review"


def live_bases(repo: str, pull: Json, said: Spoken, head: Head) -> dict[str, str]:
    """The merge base each commit an approve can be about has now, for the commits the reviews name. (#173)"""
    named = {reviewed(said.review), *(opinion.commit for opinion in said.opinions)}
    return {c: merge_base(repo, pull["base"]["ref"], c) for c in head.approvable if c in named}


def base_refusal(said: Spoken, bases: Mapping[str, str]) -> str | None:
    """Why the review does not count for the base the pull request has now. (#173)"""
    commit = reviewed(said.review)
    if said.review is None or commit is None or read_another_base(said.review, bases[commit], said.rebased_at):
        return OTHER_BASE
    return None


def released_before(decision: str | None, repo: str, number: str, pull: Json) -> str | None:
    """The answer for a head reviewed by a version without the second review (the exception of the docstring)."""
    if decision is None or picks_its_reviewer(repo, number):
        return None
    head = pull["head"]["sha"][:7]
    if SECOND_REVIEW in [label["name"] for label in pull["labels"]]:
        return f"approve the Argos released {head}, and {SECOND_REVIEW} records that the Decisor said {decision}"
    return f"approve-with-risk the Argos released {head}, and the Decisor said {decision}"


def gate(repo: str, number: str, head: Head, require_run: bool) -> str:
    """The answer for the head."""
    pull = gh(f"repos/{repo}/pulls/{number}")
    refusal = pull_refusal(pull, repo, head.sha)
    if refusal:
        return f"wait {refusal}"
    comments = pages(f"repos/{repo}/issues/{number}/comments")
    ci = [c for c in comments if author(c) == ARGOS and c["body"].startswith(MARKER)]
    said = spoken(repo, number, comments)
    refusal = session_refusal(comments, repo, number, head.commits) or (ALTERED if said.altered_at else None)
    if refusal:
        return f"wait {refusal}"
    if author(pull) == DEPENDABOT and only_dependabot(pages(f"repos/{repo}/pulls/{number}/commits"), head.sha):
        return dependabot_answer(ci, head.commits)
    refusal = ci_refusal(ci[-1]) if ci else "no CI Argos comment"
    if refusal:
        return f"wait {refusal}"
    commit = reviewed(said.review)
    if commit not in head.approvable:
        return f"stale {commit} the approve is of {str(commit)[:7]}, not of the head {head.sha[:7]}"
    bases = live_bases(repo, pull, said, head)
    refusal = base_refusal(said, bases)
    if refusal:
        return f"wait {refusal}"
    refusal, run = run_answer(repo, head.sha) if require_run else (None, None)
    if refusal:
        return f"{'running' if refusal == RUNNING else 'wait'} {refusal}"
    decision = decided(ci[-1]["body"])
    answer = released(decision, counted(said.opinions, bases), head.commits)
    if answer is None and run and before_second_review(repo, pull["base"]["ref"], run):
        answer = released_before(decision, repo, number, pull)
    return answer or f"wait the Decisor did not answer auto_merge, and no second review approved {head.sha[:7]}"


def main() -> int:
    env = os.environ
    try:
        head = Head(env["HEAD"], tuple(env.get("BASE_MERGE_OF", "").split()), tuple(env.get("SAME_DIFF_AS", "").split()))
        answer = gate(env["REPO"], env["PR"], head, env.get("REQUIRE_RUN") == "true")
    except Exception as error:  # Whatever fails refuses. Only the type: the message may carry a response.
        answer = f"wait could not read the pull request ({type(error).__name__})"
    print(answer)
    return 0 if answer.startswith("approve ") else 1


if __name__ == "__main__":
    sys.exit(main())
