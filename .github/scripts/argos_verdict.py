#!/usr/bin/env python3
"""The argos/verdict check: main merges only what the CI Argos released.

The CI Argos publishes its opinion as a comment, and its own check stays green in
comment mode. This check turns that opinion into something the ruleset can require.
It passes only on positive evidence:
- the Argos comment, edited by no one but the Argos, names the pull request's current
  head, or a commit the head only merges the base into (the same diff against the base);
- the header of that comment declares approve, its count line names 0 blockers, and its
  decision is not `fixed:` (the Erodos pushed a commit, and that commit's review decides);
- that review read the diff against the merge base the pull request has now (#173);
- no other account edited or deleted a comment of the Argos (#173);
- the pull request has no argos:hold.

The Decisor (the Clef) makes no pull request wait for a person (barte-ai-services/.github#45, #116). When it
answers anything but `auto_merge`, or its answer cannot be read, the approve above is not enough: a second
automated review, focused on the risk, decides (#173). It leaves its own comment, bound to one commit, and
the check passes only when the newest one about the head approves. An approve counts for the merge base it read,
and a request for changes for any. After MAX_ROUNDS commits it asked to change, a person decides, whatever the
Decisor says. A newest opinion about the head that asks for changes fails the check whatever the Decisor says
(#173).

The absence of the hold is not enough. Between ready and the comment there is no
label, and that is the window the org's auto-merge cron merged #163 through.

The cron keeps branches up to date by merging main, and a merge must not void the
approval of the same diff. From the head down the first parents to the reviewed commit,
each commit is a merge whose second parent is in the base and whose tree is the one
`git merge-tree` writes for its parents, so no hand-made resolution rides along. On top,
the diff against the base keeps its patch-id (`git diff --binary`, --verbatim: line
numbers do not count, whitespace does, a binary counts by its content). The org's
reusable applies the same rule (barte-ai-services/.github#39, merged by #40) and then
leaves the comment alone, so an admin's lift outlives the merge too.

The one bypass is an admin who removes argos:hold after the Argos last spoke, the second review included: while
one is due, the check waits for it (#173). A change of the base, or of a comment of the Argos, after the removal
voids it. The check reads the bypass from the timeline, not from the event that started the run,
because a waiting run can be replaced by a later one. A removal by anyone else
(other than the Argos app, through which the reusable lifts the hold when it approves)
gets the label back.

Run by the verdict job of the reusable .github/workflows/argos.yml (barte-ai-services/.github#108),
from the commit of that workflow and never from the pull request, with GH_TOKEN, REPO, PR, BASE,
HEAD, ARGOS_RESULT and SECOND_RESULT in the environment, in a checkout of the head with its history. It exits 1
when the check fails. A draft or argos:hold is a wait and not a failure (#177), and so is a head whose ci did not end
green, which WAITS_FOR_CI=true says (#183): no earlier opinion releases it. The script also reads the head's newest run
of CI_WORKFLOW itself, because the review job does not read it on an inherited opinion and does not run on a label
event; with CI_WORKFLOW empty, or no run, workflow or permission to read, it reads nothing and waits for nothing. A merge
conflict with main, which MERGE_CONFLICT=true says or the pull request's own `mergeable: false` shows, is a wait too,
read before the ci's. A wait exits 0 and says `pending=true` in
GITHUB_OUTPUT, and the workflow publishes a check run in progress, which a ruleset does not let merge. When VERDICT_REASON_FILE is set, the reason is written there too, for the
step that publishes it in the argos/verdict check run.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import quote

HOLD = "argos:hold"
ARGOS = "argos-by-ahrena[bot]"
# The reusable adds and lifts the hold with the Argos app's token (#45).
REUSABLE = ARGOS
# The GraphQL API gives the login of an app without the suffix. (#173)
APP = ARGOS.removesuffix("[bot]")
MARKER = "<!-- ahrena-review -->"
HEADER = re.compile(r"^\*\*Verdict:\*\*.*$", re.MULTILINE)
APPROVE = re.compile(r"^\*\*Verdict:\*\*\s*`approve`")
# The Erodos pushed a commit: the opinion is about a head that is no longer the PR's. (#108)
FIXED = re.compile(r"\*\*Decisor:\*\*\s*`fixed[:`]")
# The runtime's count line, the line right after the header and a blank one: (#108)
# "🔴 **0** bloqueantes · 🟡 **2** warnings". Anchored there, a count line anywhere else (in (#108)
# the findings table, in the opinion, or after a newline smuggled into the decision) never (#108)
# stands in for it. (#108)
BLOCKERS = re.compile(r"^\*\*Verdict:\*\*[^\n]*\n\n🔴 \*\*(\d+)\*\* bloqueante", re.MULTILINE)
# The reusable appends this line last, after the model's text (#108). `base` is the merge base of the diff the (#173)
# review read; a version from before #173 does not name it.
FOOTER = re.compile(r"^<sub>commit ([0-9a-f]{40}) · (?:modo \w+ · base ([0-9a-f]{40})</sub>)?", re.MULTILINE)
DECISOR = re.compile(r"\*\*Decisor:\*\*\s*`([^`]*)`")
# What the Decisor can say on an approve. A word that is not here is not a decision that was read. (#173)
DECISIONS = ("auto_merge", "hold_for_human")
# The first line of the second review's comment, which argos_second_review.py writes before any text of the (#173)
# model (#173). `base` is the merge base of the diff it read.
SECOND = re.compile(
    r"\A<!-- argos-second-review commit=([0-9a-f]{40}) base=([0-9a-f]{40}) verdict=(approve|request_changes) -->\n"
)
# After this many commits the second review asked to change, a person decides (#173).
MAX_ROUNDS = 3
PERSON_DECIDES = f"the second review asked for changes on {MAX_ROUNDS} commits: a person decides"
OTHER_BASE = "the CI Argos read the diff against another base"
ALTERED = "someone other than the CI Argos edited or deleted one of its comments"


@dataclass(frozen=True)
class Review:
    body: str
    updated_at: str
    # No one but the Argos edited the comment: editing does not change the author. (#108)
    trusted: bool


@dataclass(frozen=True)
class Opinion:
    """What the second review said about one commit, in a comment that no one but the Argos wrote. (#173)"""

    commit: str
    base: str
    approved: bool
    at: str
    # It read the diff the commit has now: `base` is still the merge base of the commit. (#173)
    current: bool = True


@dataclass(frozen=True)
class HoldEvent:
    action: str
    at: str
    by_admin: bool
    by_reusable: bool


@dataclass(frozen=True)
class PullRequest:
    draft: bool
    held: bool
    head: str
    # The latest review comment of the CI Argos, if there is one. (#108)
    review: Review | None
    # The latest argos:hold label event on the timeline, if there is one. (#108)
    hold_event: HoldEvent | None
    # The result of the Argos job in this run; skipped on a label event. (#108)
    argos_result: str
    # The head only merges the base into the commit the review names: same diff against the base. (#108)
    same_diff: bool = False
    # Every opinion of the second review, oldest first, and the result of its job in this run. (#173)
    opinions: tuple[Opinion, ...] = ()
    second_result: str = "skipped"
    # The review read the diff against a base the pull request no longer has. (#173)
    other_base: bool = False
    # When someone else last edited or deleted a comment of the CI Argos, and when the base last changed: "" is never. (#173)
    altered_at: str = ""
    rebased_at: str = ""
    # The head's ci did not end green, so the review job did not review it.
    waits_for_ci: bool = False
    # The pull request has a merge conflict with main, or the review job could not learn it has none.
    merge_conflict: bool = False


@dataclass(frozen=True)
class Verdict:
    passed: bool
    reason: str
    restore_hold: bool = False
    # Nothing is wrong, and it waits for a person: neither a pass nor a failure. (#177)
    pending: bool = False


def readable(review: Review) -> bool:
    """The reusable's comment format is the contract this check reads; a change fails loudly."""
    return HEADER.search(review.body) is not None and FOOTER.search(review.body) is not None


def read(review: Review | None) -> tuple[str | None, str | None]:
    """The commit and the merge base in the footer of the comment. (#173)"""
    found = FOOTER.findall(review.body) if review is not None else []
    return (found[-1][0], found[-1][1] or None) if found else (None, None)


def reviewed(review: Review | None) -> str | None:
    return read(review)[0]


def read_another_base(review: Review, base: str, rebased_at: str) -> bool:
    """Whether the review read its commit against another base than `base`, the merge base the commit has now. (#173)

    A footer that names no base counts until the base of the pull request changes, or its history is rewritten.
    """
    recorded = read(review)[1]
    if recorded is not None:
        return recorded != base
    return rebased_at != "" and rebased_at >= review.updated_at


def counted(opinions: Iterable[Opinion], bases: Mapping[str, str]) -> tuple[Opinion, ...]:
    """The opinions that count, by the merge base each commit has now. (#173)

    An approve counts only for the base it read. A request for changes always counts.
    """
    marked = [replace(o, current=bases.get(o.commit) == o.base) for o in opinions]
    return tuple(o for o in marked if o.current or not o.approved)


def approves(review: Review | None, head: str, same_diff: bool = False) -> bool:
    if review is None or not review.trusted:
        return False
    header = HEADER.search(review.body)
    blockers = BLOCKERS.search(review.body)
    commit = reviewed(review)
    return (
        header is not None
        and APPROVE.match(header.group(0)) is not None
        and FIXED.search(header.group(0)) is None
        and blockers is not None
        and blockers.group(1) == "0"
        and commit is not None
        and (commit == head or same_diff)
    )


def decided(body: str) -> str | None:
    """The word of the Decisor in the header of the Argos comment, or None when it cannot be read."""
    header = HEADER.search(body)
    decisor = DECISOR.search(header.group(0)) if header else None
    decision = decisor.group(1).split(":")[0].strip() if decisor else None
    return decision if decision in DECISIONS else None


def newest(opinions: Iterable[Opinion], commits: Iterable[str | None]) -> Opinion | None:
    """The last thing the second review said about any of these commits."""
    about = set(commits)
    return next((o for o in reversed(tuple(opinions)) if o.commit in about), None)


def rounds(opinions: Iterable[Opinion]) -> int:
    """How many commits the second review asked to change. A run that did not conclude leaves no opinion."""
    return len({o.commit for o in opinions if not o.approved})


def second_refusal(pr: PullRequest) -> str | None:
    """Why the second review does not release an approved head, or None when it does. (#173)

    The round limit is read first, then the newest opinion about the head: one that asks for changes refuses.
    Without one, a head the Decisor answered `auto_merge` for needs no second review.
    """
    if pr.review is None:
        return None
    if rounds(pr.opinions) >= MAX_ROUNDS:
        return PERSON_DECIDES
    # Under a head that only merges the base, what was said about the commit the review names still holds. (#173)
    opinion = newest(pr.opinions, (pr.head, reviewed(pr.review)))
    if opinion is None and decided(pr.review.body) == "auto_merge":
        return None
    if opinion is not None and opinion.approved:
        return None
    if opinion is not None:
        return f"the second review asked for changes on {opinion.commit}"
    return f"the Decisor did not answer auto_merge, and no second review approved {pr.head}"


def refusal_of(pr: PullRequest) -> str | None:
    """Why an approve of the head does not release it, or None when it does. (#173)"""
    if pr.altered_at:
        return ALTERED
    return OTHER_BASE if pr.other_base else second_refusal(pr)


def second_due(pr: PullRequest) -> bool:
    """The head waits for an opinion the second review has not given yet: the condition its job plans on. (#173)"""
    if pr.altered_at or pr.other_base or rounds(pr.opinions) >= MAX_ROUNDS:
        return False
    if pr.review is None or not approves(pr.review, pr.head, pr.same_diff) or decided(pr.review.body) == "auto_merge":
        return False
    opinion = newest([o for o in pr.opinions if o.current], (pr.head, reviewed(pr.review)))
    return opinion is None


def second_failed(pr: PullRequest) -> bool:
    """The second review was due for this approve, and its job did not conclude. (#173)"""
    due = pr.review is not None and decided(pr.review.body) != "auto_merge"
    return due and pr.second_result not in ("success", "skipped")


def lifted_by_admin(pr: PullRequest) -> bool:
    event = pr.hold_event
    spoke = [pr.review.updated_at] if pr.review is not None else []
    spoke += [opinion.at for opinion in pr.opinions]
    # What changed under the reviews is later than what the admin read. (#173)
    spoke += [pr.altered_at, pr.rebased_at]
    return (
        event is not None
        and event.action == "unlabeled"
        and event.by_admin
        and all(event.at > at for at in spoke)
    )


def waiting(pr: PullRequest) -> Verdict | None:
    """The pending verdict of a head the review job did not review, or None."""
    # Before the ci's wait and any opinion or lift: updating the branch with main makes a new head, which runs the
    # ci and the Argos again.
    if pr.merge_conflict:
        return Verdict(
            False,
            "merge conflict with main: the pull request does not merge into its base, or GitHub could not say that "
            "it does; update the branch, and the Argos reviews the new head",
            pending=True,
        )
    # Before any opinion or lift is read: an earlier one is about a head the ci has not cleared.
    if pr.waits_for_ci:
        return Verdict(
            False,
            "the review waits for a green `ci`: the ci of the head did not end in success; "
            "re-run it, and once it is green, re-run the Argos",
            pending=True,
        )
    return None


def decide(pr: PullRequest) -> Verdict:
    event = pr.hold_event
    # The reusable lifts the hold only when the Argos approves the head with 0 blockers, so (#108)
    # a removal under the app's identity counts only when the comment says exactly that. (#108)
    approved = approves(pr.review, pr.head, pr.same_diff)
    lifted_by_reusable = event is not None and event.by_reusable and approved
    if (
        event is not None
        and event.action == "unlabeled"
        and not (event.by_admin or lifted_by_reusable)
        and not pr.held
    ):
        return Verdict(False, f"only an admin lifts {HOLD}; the label is back", restore_hold=True)
    if pr.draft:
        return Verdict(False, "the pull request is a draft, and the CI Argos does not read drafts", pending=True)
    if pr.argos_result not in ("success", "skipped"):
        return Verdict(False, f"the CI Argos job ended {pr.argos_result}")
    wait = waiting(pr)
    if wait is not None:
        return wait
    if pr.held:
        return Verdict(False, f"{HOLD} is on: a person releases the pull request", pending=True)
    if approved and second_failed(pr):
        return Verdict(False, f"the second review ended {pr.second_result}: run the failed jobs again")
    if pr.review is not None and not pr.review.trusted:
        return Verdict(False, "someone other than the CI Argos edited its comment")
    if pr.review is not None and not readable(pr.review):
        return Verdict(
            False,
            "the Argos comment has no Verdict header or commit footer: the reusable's "
            "comment format changed, and this check reads the one pinned in argos.yml",
        )
    refusal = refusal_of(pr) if approved or pr.altered_at else None
    if approved and refusal is None:
        commit = reviewed(pr.review)
        merged = "" if commit == pr.head else f", and {pr.head} only merges the base into it"
        return Verdict(True, f"the CI Argos approved {commit}{merged} with 0 blockers")
    if lifted_by_admin(pr) and not second_due(pr):
        return Verdict(True, f"an admin lifted {HOLD} after the CI Argos last spoke")
    if refusal is not None:
        return Verdict(False, refusal)
    return Verdict(False, f"the CI Argos has not approved {pr.head}")


# Any: gh api returns JSON whose shape depends on the endpoint; each caller reads the (#108)
# fields it needs, and a missing one raises, which fails the check. (#108)
def gh(*args: str) -> Any:
    out = subprocess.run(["gh", "api", *args], check=True, capture_output=True, text=True).stdout
    return json.loads(out) if out.strip() else None


# Any: the items of a list endpoint, as `gh` returns them. (#173)
def pages(path: str) -> list[Any]:
    return [item for page in gh("--paginate", "--slurp", path) for item in page]


def is_admin(repo: str, login: str) -> bool:
    # The permission today, not at the time of the label event: a demoted admin's old (#108)
    # lift stops counting, which errs toward failing. (#108)
    try:
        permission = gh(f"repos/{repo}/collaborators/{login}/permission").get("permission")
        return bool(permission == "admin")
    except subprocess.CalledProcessError as error:
        # A bot is not a collaborator, and the endpoint answers 404. Any other failure (#108)
        # stops the check, rather than reading an admin as no one and restoring the hold. (#108)
        if "HTTP 404" in error.stderr:
            return False
        raise


def patch_id(base: str, commit: str, cwd: str | None) -> str:
    diff = subprocess.run(
        ["git", "diff", "--binary", "--no-color", "--no-ext-diff", f"{base}...{commit}"],
        cwd=cwd,
        check=True,
        capture_output=True,
    ).stdout
    out = subprocess.run(
        ["git", "patch-id", "--verbatim"], cwd=cwd, input=diff, check=True, capture_output=True
    ).stdout.split()
    return out[0].decode() if out else ""


def git(cwd: str | None, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, check=False, capture_output=True, text=True)


def merges_only(base: str, commit: str, head: str, cwd: str | None) -> bool:
    """From the head down the first parents to the commit, only clean merges of the base."""
    current = head
    for _ in range(20):
        if current == commit:
            return True
        parents = git(cwd, "rev-list", "--parents", "-n1", current).stdout.split()[1:]
        if len(parents) != 2:
            return False
        if git(cwd, "merge-base", "--is-ancestor", parents[1], base).returncode != 0:
            return False
        tree = git(cwd, "merge-tree", "--write-tree", parents[0], parents[1])
        if tree.returncode != 0:
            return False
        if tree.stdout.strip() != git(cwd, "rev-parse", f"{current}^{{tree}}").stdout.strip():
            return False
        current = parents[0]
    return False


def same_diff(base: str, commit: str, head: str, cwd: str | None = None) -> bool:
    """The head only merges the base into the commit, cleanly, and keeps its diff."""
    if commit == head:
        return False
    # A force push can take the reviewed commit away; then there is nothing to compare. (#108)
    if git(cwd, "cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
        return False
    if not merges_only(base, commit, head, cwd):
        return False
    try:
        before = patch_id(base, commit, cwd)
        return before != "" and before == patch_id(base, head, cwd)
    except subprocess.CalledProcessError:
        # A diff git cannot make is not the same diff; the check fails with its reason. (#108)
        return False


EDITORS = """
query($id: ID!, $endCursor: String) {
  node(id: $id) {
    ... on IssueComment {
      author { login }
      userContentEdits(first: 100, after: $endCursor) {
        pageInfo { hasNextPage endCursor }
        nodes { editor { login } }
      }
    }
  }
}
"""


def trusted(node_id: str) -> bool:
    responses = gh(
        "graphql", "--paginate", "--slurp", "-f", f"query={EDITORS}", "-f", f"id={node_id}"
    )
    nodes = [page["data"]["node"] for page in responses]
    if any(node is None for node in nodes):
        # The comment was deleted after it was listed. (#108)
        return False
    # Every edit, not only the latest: the Argos edits its comment on every push. (#108)
    return all(
        edit["editor"] is not None and edit["editor"]["login"] == node["author"]["login"]
        for node in nodes
        for edit in node["userContentEdits"]["nodes"]
    )


def merge_base(repo: str, ref: str, commit: str) -> str:
    """The merge base of a commit and a branch, as the branch is now. (#173)"""
    sha: str = gh(f"repos/{repo}/compare/{quote(ref, safe='')}...{commit}?per_page=1")["merge_base_commit"]["sha"]
    return sha


EVENTS = """
query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      timelineItems(first: 100, after: $endCursor, itemTypes: [
        COMMENT_DELETED_EVENT, BASE_REF_CHANGED_EVENT, AUTOMATIC_BASE_CHANGE_SUCCEEDED_EVENT, BASE_REF_FORCE_PUSHED_EVENT
      ]) {
        pageInfo { hasNextPage endCursor }
        nodes {
          __typename
          ... on CommentDeletedEvent { createdAt actor { login } deletedCommentAuthor { login } }
          ... on BaseRefChangedEvent { createdAt }
          ... on AutomaticBaseChangeSucceededEvent { createdAt }
          ... on BaseRefForcePushedEvent { createdAt }
        }
      }
    }
  }
}
"""


# Any: the events as the GraphQL API returns them, with the fields EVENTS asks for. (#173)
def events(repo: str, number: str) -> list[Any]:
    owner, name = repo.split("/")
    fields = ("-f", f"query={EVENTS}", "-f", f"owner={owner}", "-f", f"name={name}", "-F", f"number={number}")
    responses = gh("graphql", "--paginate", "--slurp", *fields)
    return [e for page in responses for e in page["data"]["repository"]["pullRequest"]["timelineItems"]["nodes"]]


# Any: the comments as gh api returns them, JSON of the GitHub API's shape. (#173)
def read_opinions(comments: Iterable[Any]) -> tuple[Opinion, ...]:
    """The opinions of the second review among the comments of a pull request, in their order. (#173)

    Only the Argos app's account counts: anyone can post the marker. `spoken` tells whether someone else edited one.
    """
    marked = [
        (c, SECOND.match(c["body"])) for c in comments if (c["user"] or {}).get("login") == ARGOS
    ]
    return tuple(
        Opinion(match.group(1), match.group(2), match.group(3) == "approve", c["updated_at"])
        for c, match in marked
        if match is not None
    )


@dataclass(frozen=True)
class Spoken:
    """What the CI Argos said on a pull request, when someone else last edited or deleted a comment of it, and when the
    base last changed. "" is never. (#173)
    """

    review: Review | None
    opinions: tuple[Opinion, ...]
    altered_at: str
    rebased_at: str


# Any: one event as `events` returns it. (#173)
def deletes_from_the_argos(event: Any) -> bool:
    """Another account deleted a comment of the CI Argos. An account that is gone comes as null, and may be either."""
    author, actor = event["deletedCommentAuthor"], event["actor"]
    return (author is None or author["login"] == APP) and (actor is None or actor["login"] != APP)


# Any: the comments as gh api returns them. (#173)
def spoken(repo: str, number: str, comments: Iterable[Any]) -> Spoken:
    own = [c for c in comments if (c["user"] or {}).get("login") == ARGOS]
    edited = {c["node_id"]: c["updated_at"] for c in own if not trusted(c["node_id"])}
    first = [c for c in own if c["body"].startswith(MARKER)]
    review = Review(first[-1]["body"], first[-1]["updated_at"], first[-1]["node_id"] not in edited) if first else None
    listed = events(repo, number)
    deletions = [e for e in listed if e["__typename"] == "CommentDeletedEvent"]
    altered = [*edited.values(), *(e["createdAt"] for e in deletions if deletes_from_the_argos(e))]
    rebased = [e["createdAt"] for e in listed if e not in deletions]
    return Spoken(review, read_opinions(own), max(altered, default=""), max(rebased, default=""))


def last_hold_event(repo: str, number: str) -> HoldEvent | None:
    found = [
        e
        for e in pages(f"repos/{repo}/issues/{number}/timeline")
        if e.get("event") in ("labeled", "unlabeled") and e["label"]["name"] == HOLD
    ]
    if not found:
        return None
    actor = found[-1]["actor"]["login"]
    return HoldEvent(found[-1]["event"], found[-1]["created_at"], is_admin(repo, actor), actor == REUSABLE)


# The REST API's answers when the token cannot read the runs: no `actions: read`, or no such workflow.
NO_CI = ("HTTP 404", "Resource not accessible by integration")


def head_ci_waits(repo: str, workflow: str, head: str) -> bool:
    """The head's newest pull_request run of `workflow`, of this repository, has not ended in success. (#183)

    The same run the review job's `ci` step reads and waits for, read here too because the review job does not run on a
    label event. No workflow named, none to read or no run of the head is
    no wait, as in the review job. Any other failure raises, which fails the check: an unread red ci is not green.
    A page that holds none of this repository's runs but not every run of the head may hide its own: that waits.
    """
    if not workflow:
        return False
    path = f"repos/{repo}/actions/workflows/{quote(workflow, safe='')}/runs?head_sha={head}&event=pull_request&per_page=50"
    try:
        listed = gh(path)
    except subprocess.CalledProcessError as error:
        if any(answer in error.stderr for answer in NO_CI) and "rate limit" not in error.stderr.lower():
            return False
        raise
    # Only a run of this repository: a fork's PR can run the ci on the same head SHA.
    own = [r for r in listed["workflow_runs"] if (r.get("head_repository") or {}).get("full_name") == repo]
    if not own:
        return int(listed.get("total_count", 0)) > len(listed["workflow_runs"])
    newest = max(own, key=lambda r: str(r["created_at"]))
    return not (newest["status"] == "completed" and newest["conclusion"] == "success")


@dataclass(frozen=True)
class Run:
    """What the workflow run gives this check: the commits of the event, and how the two reviews ended. (#173)"""

    head: str
    base: str
    argos_result: str
    second_result: str
    # The review job waited for a green ci and did not review.
    waits_for_ci: bool = False
    # The caller's ci workflow, which this check reads on the head; "" reads none.
    ci_workflow: str = ""
    # The review job found a merge conflict with main, or no answer, and did not review.
    merge_conflict: bool = False


# Any: the pull request as gh api returns it, JSON of the GitHub API's shape.
def conflicted(pull: Mapping[str, Any]) -> bool:
    """The pull request says it does not merge into its base. Null is no answer: the review job, which asks
    again, gates it, and this check does not wait."""
    return pull.get("mergeable") is False


def load(repo: str, number: str, run: Run) -> PullRequest:
    pull = gh(f"repos/{repo}/pulls/{number}")
    said = spoken(repo, number, pages(f"repos/{repo}/issues/{number}/comments"))
    commit = reviewed(said.review)
    same = commit is not None and same_diff(run.base, commit, run.head)
    bases: dict[str, str] = {}
    other_base = False
    if said.review is not None and commit is not None and approves(said.review, run.head, same):
        bases = {c: merge_base(repo, pull["base"]["ref"], c) for c in {run.head, commit}}
        other_base = read_another_base(said.review, bases[commit], said.rebased_at)
    return PullRequest(
        draft=pull["draft"],
        held=HOLD in [label["name"] for label in pull["labels"]],
        head=run.head,
        review=said.review,
        hold_event=last_hold_event(repo, number),
        argos_result=run.argos_result,
        same_diff=same,
        opinions=counted(said.opinions, bases),
        second_result=run.second_result,
        other_base=other_base,
        altered_at=said.altered_at,
        rebased_at=said.rebased_at,
        waits_for_ci=run.waits_for_ci or head_ci_waits(repo, run.ci_workflow, run.head),
        merge_conflict=run.merge_conflict or conflicted(pull),
    )


def main() -> int:
    env = os.environ
    repo, number = env["REPO"], env["PR"]
    run = Run(
        env["HEAD"],
        env["BASE"],
        env["ARGOS_RESULT"],
        env["SECOND_RESULT"],
        env.get("WAITS_FOR_CI") == "true",
        env.get("CI_WORKFLOW", ""),
        env.get("MERGE_CONFLICT") == "true",
    )
    verdict = decide(load(repo, number, run))
    if verdict.restore_hold:
        gh("-X", "POST", f"repos/{repo}/issues/{number}/labels", "-f", f"labels[]={HOLD}")
    print(("pass: " if verdict.passed else "pending: " if verdict.pending else "fail: ") + verdict.reason)
    with open(env.get("GITHUB_STEP_SUMMARY", os.devnull), "a") as summary:
        summary.write(f"argos/verdict: {verdict.reason}\n")
    reason_file = env.get("VERDICT_REASON_FILE")
    if reason_file:
        with open(reason_file, "w") as handle:
            handle.write(verdict.reason + "\n")
    if verdict.pending:
        with open(env.get("GITHUB_OUTPUT", os.devnull), "a") as output:
            output.write("pending=true\n")
    return 0 if verdict.passed or verdict.pending else 1


if __name__ == "__main__":
    sys.exit(main())
