#!/usr/bin/env python3
"""Whether a bot may merge a pull request (barte-ai-services/.github#116, #168).

One rule for the two bots that merge: the merge job of the reusable argos.yml (argos-by-ahrena) and
auto-merge.yml (herald-barte). It allows a merge only when all of this holds for the current head:
- the pull request is open, not a draft, not from a fork, at the head the caller read, based on the
  repository's default branch, and without argos:hold;
- the newest comment of the CI Argos, edited by no one else, approves that head with 0 blockers, is
  not a `fixed:` one, and its Decisor answered exactly `auto_merge`;
- the newest marker the review sessions left on that head, if any, is an approve.
The two sources are read apart: a later CI approve does not hide a session that asked for changes, as
in infra#665; a later session approve on the same head does. Only a writer of the repository speaks
for a session. What is missing, unreadable or unknown refuses.

An approve that only a person may act on answers `person`, and never hides another reason: the Decisor
did not answer auto_merge, or an Argos run on the head is still going. This stops the bots only. The check argos/verdict (argos_verdict.py) stays green on an approve whose
Decisor asked for a person, so that a person can merge it (#45, #116).

Environment: GH_TOKEN, REPO, PR, HEAD, and optionally
- BASE_MERGE_OF: the approved commit and every commit the head carries over from it, separated by
  whitespace, once the caller proved that they only merge the base (only-base-merges.sh). What was said
  about any of them holds for the head;
- REQUIRE_RUN=true: the Argos run on the head must also have completed well. The Actions API answers
  this, because the herald's app reads neither check runs nor commit statuses.

It prints one line and exits 0 only on approve:
- `approve <why>`: a bot may merge;
- `person <why>`: only a person may. An auto-merge that a person turned on is that decision, and stays;
- `stale <sha> <why>`: the approve is of an earlier commit, for the caller to prove BASE_MERGE_OF;
- `dependabot <why>`: every commit is Dependabot's own. The Argos does not review it, and
  dependabot-auto-merge.yml decides;
- `wait <why>`: anything else. No auto-merge stays on, whoever turned it on.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from typing import Any

# `python3 -I` leaves this directory off sys.path, and argos_verdict.py is next to this file.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from argos_verdict import ARGOS, HEADER, HOLD, MARKER, Review, approves, gh, pages, reviewed, trusted  # noqa: E402

DECISOR = re.compile(r"\*\*Decisor:\*\*\s*`([^`]*)`")
SESSION = "<!-- ahrena-review:"
SESSION_MARKER = re.compile(r"<!-- ahrena-review:(\d+):([0-9a-f]{7,40})?(?: verdict=([a-z_-]+) -->)?")
WRITERS = ("admin", "maintain", "write")
DEPENDABOT = "dependabot[bot]"
# The API lists at most this many commits of a pull request.
COMMITS_LISTED = 250
RUNNING = "an Argos run on the head is still running"
NO_REVIEW = "no Argos review ran on the head"
# Any: the GitHub API's JSON; each reader takes the fields it needs, and a missing one raises, which refuses.
Json = dict[str, Any]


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


def session_refusal(comments: list[Json], repo: str, number: str, commits: list[str]) -> str | None:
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
    if not trusted(comment["node_id"]):
        return "someone other than the CI Argos edited its comment"
    return None


def decisor_refusal(comment: Json) -> str | None:
    header = HEADER.search(comment["body"])
    decisor = DECISOR.search(header.group(0)) if header else None
    decision = decisor.group(1).split(":")[0].strip() if decisor else ""
    return None if decision == "auto_merge" else f"the Decisor said {decision or 'nothing'}, not auto_merge: a person merges"


def run_refusal(repo: str, head: str) -> str | None:
    """The review job, and the verdict job where the caller's version has one, ended well on the head."""
    listed = gh(f"repos/{repo}/actions/workflows/argos.yml/runs?head_sha={head}&per_page=100")
    runs = [r for r in listed["workflow_runs"] if r["event"] in ("pull_request", "pull_request_target")]
    if not runs:
        return "no Argos run on the head"
    if listed["total_count"] > 100:
        return "too many Argos runs on the head to read"
    ended = [r for r in runs if r["status"] == "completed"]
    # A failure already known is the reason, also while another run is still going.
    refusal = ended_refusal(repo, ended) if ended else NO_REVIEW
    if len(ended) < len(runs) and refusal in (None, NO_REVIEW):
        return RUNNING
    return refusal


def ended_refusal(repo: str, runs: list[Json]) -> str | None:
    verdict_read = False
    for run in sorted(runs, key=lambda r: r["run_started_at"], reverse=True):
        jobs = gh(f"repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
        if not jobs:
            return "an Argos run on the head has no job"
        # `argos / verdict`, or `argos/verdict`: a caller's own job, or the check run listed with the jobs.
        ended = [(job["name"].split("/")[-1].strip(), job["conclusion"]) for job in jobs]
        verdicts = [conclusion for name, conclusion in ended if name == "verdict"]
        if verdicts and not verdict_read:
            verdict_read = True
            if any(conclusion != "success" for conclusion in verdicts):
                return "the Argos verdict job on the head did not succeed"
        # A label event skips the review: the one before it decides.
        reviews = [conclusion for name, conclusion in ended if name == "argos" and conclusion != "skipped"]
        if reviews:
            return None if all(c == "success" for c in reviews) else "the Argos review job on the head did not succeed"
    return NO_REVIEW


def gate(repo: str, number: str, head: str, base_merge_of: str, require_run: bool) -> str:
    pull = gh(f"repos/{repo}/pulls/{number}")
    refusal = pull_refusal(pull, repo, head)
    if refusal:
        return f"wait {refusal}"
    if author(pull) == DEPENDABOT and only_dependabot(pages(f"repos/{repo}/pulls/{number}/commits"), head):
        return "dependabot every commit is Dependabot's own: its workflow decides"
    comments = pages(f"repos/{repo}/issues/{number}/comments")
    commits = [head, *base_merge_of.split()]
    ci = [c for c in comments if author(c) == ARGOS and c["body"].startswith(MARKER)]
    if not ci:
        return "wait no CI Argos comment"
    refusal = ci_refusal(ci[-1]) or session_refusal(comments, repo, number, commits)
    if refusal:
        return f"wait {refusal}"
    commit = reviewed(Review(ci[-1]["body"], ci[-1]["updated_at"], trusted=True))
    if commit not in commits:
        return f"stale {commit} the approve is of {str(commit)[:7]}, not of the head {head[:7]}"
    refusal = run_refusal(repo, head) if require_run else None
    if refusal and refusal != RUNNING:
        return f"wait {refusal}"
    # Last, so that nothing else is hidden behind them.
    refusal = refusal or decisor_refusal(ci[-1])
    if refusal:
        return f"person {refusal}"
    return f"approve the Argos released {head[:7]}"


def main() -> int:
    env = os.environ
    try:
        answer = gate(env["REPO"], env["PR"], env["HEAD"], env.get("BASE_MERGE_OF", ""), env.get("REQUIRE_RUN") == "true")
    except Exception as error:  # Whatever fails refuses. Only the type: the message may carry a response.
        answer = f"wait could not read the pull request ({type(error).__name__})"
    print(answer)
    return 0 if answer.startswith("approve ") else 1


if __name__ == "__main__":
    sys.exit(main())
