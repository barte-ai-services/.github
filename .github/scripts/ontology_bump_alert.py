"""The alert of a red ontology bump pull request (barte-ai-services/.github#130, parent #128; ADR-0060 of the platform-ontology).

The bump pull request (branch `ci/ontology-pin-bump`, opened by ontology-pin-bump.yml) is merged by the herald (argos-auto-merge.yml)
when the Argos approved its head. This script is the other side: when a required check of that pull request is red, a person
has to know, and every red is counted. No agent fixes it.

Three steps, each given only the token it needs (ontology-bump-alert.yml):
  plan      reads the pull request, its comments and its checks, and decides: red, green or nothing, and whether the
            platform-ontology has to be told (a red head not reported yet, or a green after a red). Writes the plan to a file.
  dispatch  sends `repository_dispatch` to the platform-ontology, where ontology-bump-issue.yml files the issue.
  mark      puts the label `ontology-bump:red` on the pull request and writes (or updates) its one comment.

The comment of the pull request is the acknowledgement of the run: it carries `<!-- ontology-bump-alert state=<s> head=<sha> -->`.
A run finds that the same red head was already reported and does nothing, so the run every ten minutes counts a red once. The
dispatch goes before the comment: a dispatch that fails leaves no acknowledgement and the next run sends it again, and the issue
counts a head once.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import ontology_bump_forge as bf

BRANCH = "ci/ontology-pin-bump"
LABEL = "ontology-bump:red"
LABEL_COLOR = "B60205"
TARGET = "barte-ai-services/platform-ontology"
EVENT_RED = "ontology-bump-red"
EVENT_GREEN = "ontology-bump-green"
UNKNOWN_VERSION = "desconhecida"

COMMENT_MARKER = re.compile(r"\A<!-- ontology-bump-alert state=(red|green) head=([0-9a-f]{40}) -->\n")
TITLE = re.compile(r"ci: bump platform-ontology to (\d+\.\d+\.\d+)")
REPOSITORY = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
COMPONENT = re.compile(r"[a-z0-9][a-z0-9._-]{0,99}")
GITHUB_URL = re.compile(r"https://github\.com/[A-Za-z0-9._/?=&#%:-]+")
UNSAFE_TEXT = re.compile(r"[`<>\[\]|@\r\n\t]+")

RUN_STATES = {"failure": "red", "timed_out": "red", "startup_failure": "red", "success": "ok", "neutral": "ok", "skipped": "ok"}
STATUS_STATES = {"failure": "red", "error": "red", "success": "ok", "pending": "pending"}

# reason: JSON from the forge, untyped by design (#130)
Json = dict[str, Any]


class AlertError(Exception):
    """An input the alert refuses: exit 2."""


@dataclass(frozen=True)
class Check:
    name: str
    state: str  # red, ok, pending or other (cancelled, stale, action_required: neither red nor green) (#130)
    url: str


@dataclass(frozen=True)
class Judgment:
    state: str  # red, green or pending (#130)
    failed: tuple[Check, ...]


@dataclass(frozen=True)
class Reported:
    state: str
    head: str
    comment_id: int


@dataclass(frozen=True)
class Facts:
    number: int
    head: str
    state: str
    merged: bool
    labeled: bool


@dataclass(frozen=True)
class Decision:
    kind: str  # red, green or none (#130)
    dispatch: bool


@dataclass(frozen=True)
class Plan:
    kind: str
    dispatch: bool
    pr: int
    head: str
    component: str
    version: str
    pr_url: str
    comment_id: int | None
    checks: tuple[Check, ...]


def plan_to_json(plan: Plan) -> str:
    return json.dumps(asdict(plan), sort_keys=True)


def plan_from_json(text: str) -> Plan:
    try:
        data = json.loads(text)
        plan = Plan(**{**data, "checks": tuple(Check(**check) for check in data["checks"])})
    except (ValueError, TypeError, KeyError) as error:
        raise AlertError("the plan file is not a plan of this script") from error
    if plan.kind not in ("red", "green", "none") or not isinstance(plan.pr, int) or not COMPONENT.fullmatch(plan.component):
        raise AlertError("the plan file is not a plan of this script")
    return plan


# --- the texts (#130) -----------------------------------------------------------------------------------------


def sanitize(text: object, limit: int = 80) -> str:
    """A name chosen by someone else, made safe to sit in a Markdown line: no code, link, HTML, table, mention or line break."""
    return UNSAFE_TEXT.sub(" ", str(text)).strip()[:limit]


def safe_url(url: object) -> str:
    """Only a link to github.com is kept; anything else is dropped, so a check cannot point a person elsewhere."""
    return url if isinstance(url, str) and GITHUB_URL.fullmatch(url) else ""


def version_of(title: str) -> str:
    match = TITLE.fullmatch(title)
    return match.group(1) if match else UNKNOWN_VERSION


def link(check: Check) -> str:
    name = sanitize(check.name)
    return f"[`{name}`]({check.url})" if check.url else f"`{name}`"


def render_comment(plan: Plan) -> str:
    marker = f"<!-- ontology-bump-alert state={'red' if plan.kind == 'red' else 'green'} head={plan.head} -->\n"
    short = plan.head[:7]
    if plan.kind == "red":
        failed = "\n".join(f"- {link(check)}" for check in plan.checks)
        return (
            f"{marker}**VERMELHO: o bump da ontologia para {plan.version} falhou** em `{short}`.\n\n"
            f"Checks obrigatórios que falharam:\n{failed}\n\n"
            "Uma pessoa precisa corrigir: nenhum agente corrige este PR sozinho (ADR-0060 da platform-ontology). "
            "Este comentário é atualizado a cada novo vermelho e passa a resolvido quando o PR fica verde. "
            "Cada vermelho é contado na issue do componente na platform-ontology.\n"
        )
    return f"{marker}**Resolvido:** o bump da ontologia para {plan.version} não está mais vermelho (`{short}`).\n"


# --- the checks (#130) ----------------------------------------------------------------------------------------


def checks_of(runs: Sequence[Json], statuses: Sequence[Json]) -> list[Check]:
    checks = []
    for run in runs:
        state = RUN_STATES.get(str(run.get("conclusion")), "other") if run.get("status") == "completed" else "pending"
        checks.append(Check(str(run["name"]), state, safe_url(run.get("html_url"))))
    for status in statuses:
        checks.append(Check(str(status["context"]), STATUS_STATES.get(str(status.get("state")), "other"), safe_url(status.get("target_url"))))
    return checks


def required_contexts(rules: Sequence[Json]) -> frozenset[str]:
    """The contexts the rulesets of the branch require. Empty when none, or when the rules could not be read."""
    names: set[str] = set()
    for rule in rules:
        if rule.get("type") == "required_status_checks":
            names.update(item["context"] for item in rule.get("parameters", {}).get("required_status_checks", []))
    return frozenset(names)


def judge(checks: Sequence[Check], required: frozenset[str]) -> Judgment:
    """Red when a required check failed (or any check, when the required ones are not known); green only when all of them passed."""
    considered = [check for check in checks if not required or check.name in required]
    red = tuple(check for check in considered if check.state == "red")
    if red:
        return Judgment("red", red)
    missing = required - {check.name for check in considered}
    settled = bool(considered) and not missing and all(check.state == "ok" for check in considered)
    return Judgment("green" if settled else "pending", ())


# --- the decision (#130) --------------------------------------------------------------------------------------


def reported_in(comments: Sequence[Json], slug: str) -> Reported | None:
    """What the last run said about this pull request: the comment of the app that carries the marker."""
    for comment in reversed(comments):
        match = COMMENT_MARKER.match(str(comment.get("body", "")))
        if match and comment.get("user", {}).get("login") == f"{slug}[bot]":
            return Reported(match.group(1), match.group(2), int(comment["id"]))
    return None


def decide(facts: Facts, judgment: Judgment, reported: Reported | None) -> Decision:
    open_alert = facts.labeled or (reported is not None and reported.state == "red")
    if facts.merged:
        return Decision("green", True) if open_alert else Decision("none", False)
    if facts.state != "open":
        return Decision("none", False)
    if judgment.state == "red":
        already = reported is not None and reported.state == "red" and reported.head == facts.head
        return Decision("none", False) if already and facts.labeled else Decision("red", not already)
    if judgment.state == "green" and open_alert:
        return Decision("green", True)
    return Decision("none", False)


def judge_pull(read: bf.Forge, repository: str, pull: Json) -> Judgment:
    sha, base = pull["head"]["sha"], pull["base"]["ref"]
    runs = read.pages(f"/repos/{repository}/commits/{sha}/check-runs?filter=latest", "check_runs")
    statuses = read.call("GET", f"/repos/{repository}/commits/{sha}/status").get("statuses", [])
    try:
        rules = read.call("GET", f"/repos/{repository}/rules/branches/{bf.quote(base)}")
    except bf.ForgeError:  # no ruleset, or not readable: every check counts (#130)
        rules = []
    return judge(checks_of(runs, statuses), required_contexts(rules))


def build_plan(read: bf.Forge, app: bf.Forge, repository: str, slug: str) -> Plan:
    head_filter = bf.quote(f"{repository.split('/', 1)[0]}:{BRANCH}")
    pulls = app.call("GET", f"/repos/{repository}/pulls?state=all&head={head_filter}&sort=updated&direction=desc&per_page=1")
    if not pulls:
        return Plan("none", False, 0, "0" * 40, repository.split("/", 1)[1], UNKNOWN_VERSION, "", None, ())
    pull = pulls[0]
    labels = [label["name"] for label in pull.get("labels", [])]
    facts = Facts(pull["number"], pull["head"]["sha"], pull["state"], bool(pull.get("merged_at")), LABEL in labels)
    reported = reported_in(app.pages(f"/repos/{repository}/issues/{facts.number}/comments"), slug)
    judgment = judge_pull(read, repository, pull) if facts.state == "open" and not facts.merged else Judgment("pending", ())
    decision = decide(facts, judgment, reported)
    return Plan(
        decision.kind, decision.dispatch, facts.number, facts.head, repository.split("/", 1)[1],
        version_of(pull.get("title", "")), safe_url(pull.get("html_url")), reported.comment_id if reported else None, judgment.failed,
    )  # fmt: skip


# --- the writes (#130) ----------------------------------------------------------------------------------------


def dispatch(forge: bf.Forge, plan: Plan) -> None:
    """Tell the platform-ontology: its workflow files the issue, counts the red and closes it on the green."""
    if plan.kind == "none" or not plan.dispatch:
        return
    data: Json = {"component": plan.component, "version": plan.version, "head": plan.head, "pr": plan.pr, "pr_url": plan.pr_url}
    if plan.kind == "red" and plan.checks:
        data.update(check=sanitize(plan.checks[0].name), url=plan.checks[0].url)
    event = EVENT_RED if plan.kind == "red" else EVENT_GREEN
    forge.call("POST", f"/repos/{TARGET}/dispatches", {"event_type": event, "client_payload": data})


def write_comment(app: bf.Forge, repository: str, plan: Plan) -> None:
    payload = {"body": render_comment(plan)}
    if plan.comment_id is not None:
        app.call("PATCH", f"/repos/{repository}/issues/comments/{plan.comment_id}", payload)
    elif plan.kind == "red":
        app.call("POST", f"/repos/{repository}/issues/{plan.pr}/comments", payload)


def ensure_label(app: bf.Forge, repository: str) -> None:
    try:
        app.call("POST", f"/repos/{repository}/labels", {"name": LABEL, "color": LABEL_COLOR, "description": "O bump da ontologia está vermelho: uma pessoa corrige"})
    except bf.ForgeError as error:
        if error.status != 422:  # 422: the label exists (#130)
            raise


def mark(app: bf.Forge, repository: str, plan: Plan) -> None:
    if plan.kind == "none":
        return
    write_comment(app, repository, plan)
    if plan.kind == "red":
        ensure_label(app, repository)
        app.call("POST", f"/repos/{repository}/issues/{plan.pr}/labels", {"labels": [LABEL]})
        return
    try:
        app.call("DELETE", f"/repos/{repository}/issues/{plan.pr}/labels/{bf.quote(LABEL)}")
    except bf.ForgeError as error:
        if error.status != 404:  # 404: the label is already gone (#130)
            raise


# --- the commands (#130) --------------------------------------------------------------------------------------


def need(environ: Mapping[str, str], name: str) -> str:
    value = environ.get(name, "")
    if not value:
        raise AlertError(f"{name} is not in the environment")
    return value


def repository_of(args: argparse.Namespace) -> str:
    if not REPOSITORY.fullmatch(args.repository) or ".." in args.repository.split("/") or "." in args.repository.split("/"):
        raise AlertError("repository must be owner/name")
    return str(args.repository)


@dataclass(frozen=True)
class Invocation:
    """What a command runs with: its arguments, the openers of the tests and the environment that holds the tokens."""

    args: argparse.Namespace
    openers: Mapping[str, bf.Opener]
    environ: Mapping[str, str]

    def forge(self, token: str, opener: str) -> bf.Forge:
        return bf.Forge(need(self.environ, token), self.openers.get(opener))


def command_plan(call: Invocation) -> int:
    repository = repository_of(call.args)
    read = call.forge("READ_TOKEN", "read")
    app = call.forge("APP_TOKEN", "app")
    plan = build_plan(read, app, repository, need(call.environ, "APP_SLUG"))
    Path(call.args.plan_file).write_text(plan_to_json(plan), encoding="utf-8")
    with open(call.args.github_output, "a", encoding="utf-8") as output:
        output.write(f"kind={plan.kind}\ndispatch={'true' if plan.dispatch else 'false'}\n")
    print(f"{repository}#{plan.pr}: {plan.kind}{' (dispatch)' if plan.dispatch else ''}")
    return 0


def command_dispatch(call: Invocation) -> int:
    forge = call.forge("DISPATCH_TOKEN", "dispatch")
    plan = plan_from_json(Path(call.args.plan_file).read_text(encoding="utf-8"))
    dispatch(forge, plan)
    print(f"{plan.component}: {plan.kind} sent to {TARGET}")
    return 0


def command_mark(call: Invocation) -> int:
    repository = repository_of(call.args)
    forge = call.forge("APP_TOKEN", "app")
    plan = plan_from_json(Path(call.args.plan_file).read_text(encoding="utf-8"))
    mark(forge, repository, plan)
    print(f"{repository}#{plan.pr}: {plan.kind} marked")
    return 0


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(description=__doc__)
    sub = top.add_subparsers(dest="command", required=True)
    for name in ("plan", "dispatch", "mark"):
        command = sub.add_parser(name)
        command.add_argument("--plan-file", required=True)
        if name != "dispatch":
            command.add_argument("--repository", required=True)
    sub.choices["plan"].add_argument("--github-output", required=True)
    return top


def main(argv: Sequence[str] | None = None, openers: Mapping[str, bf.Opener] | None = None, env: Mapping[str, str] | None = None) -> int:
    args = parser().parse_args(argv)
    environ = os.environ if env is None else env
    run = {"plan": command_plan, "dispatch": command_dispatch, "mark": command_mark}[args.command]
    try:
        return run(Invocation(args, openers or {}, environ))
    except (AlertError, bf.ForgeError) as error:
        print(f"::error::{error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
