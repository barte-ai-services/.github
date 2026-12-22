#!/usr/bin/env python3
"""The argos/verdict check: main merges only what the CI Argos released.

The CI Argos publishes its opinion as a comment, and its own check stays green in
comment mode. This check turns that opinion into something the ruleset can require.
It passes only on positive evidence:
- the Argos comment, edited by no one but the Argos, names the pull request's current
  head, or a commit the head only merges the base into (the same diff against the base);
- the header of that comment declares approve, its count line names 0 blockers, and its
  decision is not `fixed:` (the Erodos pushed a commit, and that commit's review decides);
- the pull request has no argos:hold.

The Decisor (the Clef) makes no pull request wait for a person (barte-ai-services/.github#45, #116). When it
answers anything but `auto_merge`, or its answer cannot be read, the approve above is not enough: a second
automated review, focused on the risk, decides (#173). It leaves its own comment, bound to one commit, and
the check passes only when the newest one about the head approves. After MAX_ROUNDS commits it asked to
change, a person decides. A newest opinion about the head that asks for changes fails the check whatever the
Decisor says (#173).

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

The one bypass is an admin who removes argos:hold after the Argos last spoke, the second review included. The
check reads the bypass from the timeline, not from the event that started the run,
because a waiting run can be replaced by a later one. A removal by anyone else
(other than the Argos app, through which the reusable lifts the hold when it approves)
gets the label back.

Run by the verdict job of the reusable .github/workflows/argos.yml (barte-ai-services/.github#108),
from the commit of that workflow and never from the pull request, with GH_TOKEN, REPO, PR, BASE,
HEAD, ARGOS_RESULT and SECOND_RESULT in the environment, in a checkout of the head with its history. It exits 1
when the check fails. When VERDICT_REASON_FILE is set, the reason is written there too, for the
step that publishes it in the argos/verdict check run.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

HOLD = "argos:hold"
ARGOS = "argos-by-ahrena[bot]"
# The reusable adds and lifts the hold with the Argos app's token (#45).
REUSABLE = ARGOS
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
# The reusable appends this line last, after the model's text. (#108)
FOOTER = re.compile(r"^<sub>commit ([0-9a-f]{40}) · ", re.MULTILINE)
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


@dataclass(frozen=True)
class Verdict:
    passed: bool
    reason: str
    restore_hold: bool = False


def readable(review: Review) -> bool:
    """The reusable's comment format is the contract this check reads; a change fails loudly."""
    return HEADER.search(review.body) is not None and FOOTER.search(review.body) is not None


def reviewed(review: Review | None) -> str | None:
    commits = FOOTER.findall(review.body) if review is not None else []
    return commits[-1] if commits else None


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


def second_failed(pr: PullRequest) -> bool:
    """The second review was due for this approve, and its job did not conclude. (#173)"""
    due = pr.review is not None and decided(pr.review.body) != "auto_merge"
    return due and pr.second_result not in ("success", "skipped")


def lifted_by_admin(pr: PullRequest) -> bool:
    event = pr.hold_event
    spoke = [pr.review.updated_at] if pr.review is not None else []
    spoke += [opinion.at for opinion in pr.opinions]
    return (
        event is not None
        and event.action == "unlabeled"
        and event.by_admin
        and all(event.at > at for at in spoke)
    )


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
        return Verdict(False, "the pull request is a draft, and the CI Argos does not read drafts")
    if pr.held:
        return Verdict(False, f"the CI Argos holds the pull request ({HOLD})")
    if pr.argos_result not in ("success", "skipped"):
        return Verdict(False, f"the CI Argos job ended {pr.argos_result}")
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
    refusal = second_refusal(pr) if approved else None
    if approved and refusal is None:
        commit = reviewed(pr.review)
        merged = "" if commit == pr.head else f", and {pr.head} only merges the base into it"
        return Verdict(True, f"the CI Argos approved {commit}{merged} with 0 blockers")
    if lifted_by_admin(pr):
        return Verdict(True, f"an admin lifted {HOLD} after the CI Argos last spoke")
    if refusal is not None:
        return Verdict(False, refusal)
    return Verdict(False, f"the CI Argos has not approved {pr.head}")


# Any: gh api returns JSON whose shape depends on the endpoint; each caller reads the (#108)
# fields it needs, and a missing one raises, which fails the check. (#108)
def gh(*args: str) -> Any:
    out = subprocess.run(["gh", "api", *args], check=True, capture_output=True, text=True).stdout
    return json.loads(out) if out.strip() else None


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


# Any: the comments as gh api returns them, JSON of the GitHub API's shape. (#173)
def read_opinions(comments: Iterable[Any]) -> tuple[Opinion, ...]:
    """The opinions of the second review among the comments of a pull request, in their order. (#173)

    Only the Argos app's account counts, and only a comment no one else edited: anyone can post the marker.
    """
    marked = [
        (c, SECOND.match(c["body"])) for c in comments if (c["user"] or {}).get("login") == ARGOS
    ]
    return tuple(
        Opinion(match.group(1), match.group(2), match.group(3) == "approve", c["updated_at"])
        for c, match in marked
        if match is not None and trusted(c["node_id"])
    )


def load(
    repo: str, number: str, base: str, head: str, argos_result: str, second_result: str
) -> PullRequest:
    pull = gh(f"repos/{repo}/pulls/{number}")
    listed = pages(f"repos/{repo}/issues/{number}/comments")
    comments = [
        c for c in listed if (c["user"] or {}).get("login") == ARGOS and c["body"].startswith(MARKER)
    ]
    review = None
    if comments:
        last = comments[-1]
        review = Review(last["body"], last["updated_at"], trusted(last["node_id"]))
    hold_events = [
        e
        for e in pages(f"repos/{repo}/issues/{number}/timeline")
        if e.get("event") in ("labeled", "unlabeled") and e["label"]["name"] == HOLD
    ]
    hold_event = None
    if hold_events:
        e = hold_events[-1]
        actor = e["actor"]["login"]
        hold_event = HoldEvent(
            e["event"], e["created_at"], is_admin(repo, actor), actor == REUSABLE
        )
    commit = reviewed(review)
    return PullRequest(
        draft=pull["draft"],
        held=HOLD in [label["name"] for label in pull["labels"]],
        head=head,
        review=review,
        hold_event=hold_event,
        argos_result=argos_result,
        same_diff=commit is not None and same_diff(base, commit, head),
        opinions=read_opinions(listed),
        second_result=second_result,
    )


def main() -> int:
    env = os.environ
    repo, number = env["REPO"], env["PR"]
    pr = load(repo, number, env["BASE"], env["HEAD"], env["ARGOS_RESULT"], env["SECOND_RESULT"])
    verdict = decide(pr)
    if verdict.restore_hold:
        gh("-X", "POST", f"repos/{repo}/issues/{number}/labels", "-f", f"labels[]={HOLD}")
    print(("pass: " if verdict.passed else "fail: ") + verdict.reason)
    with open(env.get("GITHUB_STEP_SUMMARY", os.devnull), "a") as summary:
        summary.write(f"argos/verdict: {verdict.reason}\n")
    reason_file = env.get("VERDICT_REASON_FILE")
    if reason_file:
        with open(reason_file, "w") as handle:
            handle.write(verdict.reason + "\n")
    return 0 if verdict.passed else 1


if __name__ == "__main__":
    sys.exit(main())
