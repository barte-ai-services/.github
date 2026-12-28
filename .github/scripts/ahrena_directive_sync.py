#!/usr/bin/env python3
"""Keeps the `ahrena:agency` directive block current in every repository of the organization (barte-ai-services/.github#243, P2b).

Stdlib only. ahrena-directive-sync.yml runs it in two jobs that never share a runner:

    ahrena_directive_sync.py render --framework DIR --github-output FILE
        In the `render` job, which holds no secret: runs the installer of the ahrena-framework checkout DIR (its HEAD,
        framework main) in an empty folder under an empty HOME (claude_settings_check.render, the code of the grace
        window), and writes `commit=<sha>` and `rendered=<json>` to FILE. The JSON is data: the framework commit and, per
        instruction file, the block between `<!-- ahrena:agency:start -->` and `<!-- ahrena:agency:end -->`.

    ahrena_directive_sync.py sync --org ORG [--summary FILE]
        In the `sync` job, the only one with the App token, and with no code of a caller or of the framework: reads
        RENDERED (that JSON, validated as data), GH_TOKEN and APP_SLUG (the herald-barte installation token and slug),
        ONLY_REPOSITORY (optional) and DRY_RUN from the environment. For each repository the installation reaches whose
        `.claude/settings.json` declares the `ahrena` marketplace and whose CLAUDE.md or AGENTS.md holds a block that
        differs from the rendered one:
          1. one open issue, reused when there is one (found by a marker in its body, opened by the App): Issue Type
             `Task`, the repository's labels among LABEL_CANDIDATES, the org project PROJECT_NUMBER with PROJECT_FIELDS;
             then read back, and the repository fails when the type, the labels or the project are missing;
          2. one pull request from `chore/<issue>-ahrena-directive-sync` against the default branch, `Closes #<issue>`,
             with the issue's labels and in the same project, whose one commit, on the tip of the default branch,
             replaces only the text between the markers. The commit is made through the git data API, so GitHub signs it
             as the App; an unsigned answer is never published. git is never run.
          3. a later run updates the same pull request (its branch moves to a new commit on the current default branch
             when either changed) and opens no second issue or pull request. A current repository gets neither.
        A file with no block, or that is not a regular file, is left alone and reported. A repository that fails does
        not stop the others; each failure is one `::error`, the step summary lists every repository, and the exit is 1.
        With DRY_RUN=true nothing is written: each repository is listed with the diff it would open, and the
        preconditions (a fitting label, the project readable, the branch the App's) are checked.

The App has no `workflows` permission and needs none: only CLAUDE.md and AGENTS.md are written. Adding the issue and the
pull request to the org project needs the App's organization permission Projects: read and write
(`organization_projects`); without it the repository fails naming that permission.

Exit codes: 0 done, 1 a repository failed, 2 a bad input.
"""

from __future__ import annotations

import argparse
import base64
import difflib
import json
import os
import re
import secrets
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

START = "<!-- ahrena:agency:start -->"
END = "<!-- ahrena:agency:end -->"
INSTRUCTION_FILES = ("CLAUDE.md", "AGENTS.md")
SETTINGS = ".claude/settings.json"
MARKETPLACE = "ahrena"
SKILL = "engineering/development/skills/installing-the-agency"
INSTALLER = f"{SKILL}/scripts/install.py"
FRAMEWORK = "ahrenatechnology/ahrena-framework"
ISSUE_TYPE = "Task"
# The labels a sync issue may carry, in this order; each one the repository has is applied, matched by its first word
# (`ci 🏗️` of .github/labels.yml is `ci`). A repository with none of them fails before anything is opened.
LABEL_CANDIDATES = ("ci", "documentation", "chore", "agents", "enhancement")
PROJECT_NUMBER = 1
PROJECT_TITLE = "Barte AI Services"
PROJECT_FIELDS = {
    "Status": "Todo",
    "Frente": "Barte AI Platform",
    "Priority": "P1",
    "Origem da demanda": "Barte",
    "Motivação": "Necessidade técnica identificada",
    "Stage": "Development",
}
PROJECT_PERMISSION = "the herald-barte App needs the organization permission Projects: read and write (organization_projects), granted by an org owner"
ISSUE_MARKER = "<!-- ahrena-directive-sync -->"
MAX_BLOCK = 64 * 1024
NAME = re.compile(r"[A-Za-z0-9._-]+")
SHA = re.compile(r"[0-9a-f]{40}")

API = "https://api.github.com"
PAGE_SIZE = 100
MAX_PAGES = 10  # a bounded read: 1000 repositories, labels or issues at most
TIMEOUT = 30  # seconds a call waits on the forge

# reason: JSON from the forge and from the render job, whose shape is checked where each field is read (#243)
Json = Any
# reason: urllib's `urlopen` or a test fake, called with a Request and a timeout (#243)
Opener = Callable[..., Any]


class InputError(Exception):
    """An input the script refuses: exit 2."""


class ForgeError(Exception):
    """A call the forge refused or could not answer; the message names the method, the path and the status, never a body."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class Failure(Exception):
    """One repository failed; the others go on."""


@dataclass(frozen=True)
class Rendered:
    commit: str
    blocks: dict[str, str]


@dataclass(frozen=True)
class Entry:
    """A path at a ref: `kind` is `file` (with its text) or what else the forge reports (`symlink`, `dir`, `submodule`, `other`)."""

    kind: str
    text: str


@dataclass(frozen=True)
class Repo:
    name: str
    default_branch: str
    archived: bool


@dataclass(frozen=True)
class Commit:
    sha: str
    parents: tuple[str, ...]
    author_email: str
    verified: bool


@dataclass(frozen=True)
class Item:
    number: int
    node_id: str


@dataclass(frozen=True)
class IssueState:
    number: int
    node_id: str
    issue_type: str | None
    labels: list[str]
    projects: list[int]


@dataclass(frozen=True)
class Field:
    id: str
    options: dict[str, str]


@dataclass(frozen=True)
class Project:
    id: str
    fields: dict[str, Field]


@dataclass
class Outcome:
    repository: str
    status: str
    detail: str = ""
    failed: bool = False
    notes: list[str] = field(default_factory=list)
    diff: str = ""


class Forge(Protocol):
    """What the sync asks of the forge; `GitHub` below is the real one, the tests use a fake. `repo` is a bare name."""

    def repositories(self) -> list[Repo]: ...
    def repository(self, name: str) -> Repo | None: ...
    def entry(self, repo: str, path: str, ref: str) -> Entry | None: ...
    def branch_head(self, repo: str, branch: str) -> str | None: ...
    def commit_info(self, repo: str, sha: str) -> Commit: ...
    def labels(self, repo: str) -> list[str]: ...
    def app_email(self) -> str: ...
    def find_open_issue(self, repo: str, marker: str) -> int | None: ...
    def create_issue(self, repo: str, title: str, body: str, issue_type: str, labels: list[str]) -> Item: ...
    def issue_state(self, repo: str, number: int) -> IssueState: ...
    def project(self, org: str, number: int) -> Project: ...
    def add_to_project(self, project_id: str, content_id: str) -> str: ...
    def set_single_select(self, project_id: str, item_id: str, field_id: str, option_id: str) -> None: ...
    def create_commit(self, repo: str, base: str, files: dict[str, str], message: str) -> Commit: ...
    def create_branch(self, repo: str, branch: str, sha: str) -> None: ...
    def move_branch(self, repo: str, branch: str, sha: str) -> None: ...
    def find_open_pull(self, repo: str, branch: str) -> Item | None: ...
    def create_pull(self, repo: str, branch: str, base: str, title: str, body: str) -> Item: ...
    def update_pull(self, repo: str, number: int, title: str, body: str) -> None: ...
    def add_labels(self, repo: str, number: int, labels: list[str]) -> None: ...


# --- the block -----------------------------------------------------------------------------------------------------


def region(text: str) -> tuple[int, int] | None:
    """Where the one block of `text` starts and ends, or None when there is no block, or more than one, or it is malformed."""
    if text.count(START) != 1 or text.count(END) != 1:
        return None
    start, end = text.find(START), text.find(END)
    return (start, end + len(END)) if end > start else None


def replace_block(text: str, block: str) -> str | None:
    """`text` with its block replaced by `block`, and nothing outside the markers touched; None when it has no single block."""
    found = region(text)
    return None if found is None else text[: found[0]] + block + text[found[1] :]


def declares_ahrena(settings: str) -> bool:
    try:
        data = json.loads(settings)
    except ValueError:
        return False
    markets = data.get("extraKnownMarketplaces") if isinstance(data, dict) else None
    return isinstance(markets, dict) and isinstance(markets.get(MARKETPLACE), dict)


def pick_labels(available: Sequence[str]) -> list[str]:
    """The repository's labels that fit, in the order of LABEL_CANDIDATES."""
    picked: list[str] = []
    for candidate in LABEL_CANDIDATES:
        picked += [name for name in available if name.split(" ", 1)[0].lower() == candidate and name not in picked]
    return picked


def check_block(name: str, block: object) -> str:
    if not isinstance(block, str) or len(block) > MAX_BLOCK or not block.startswith(START) or not block.endswith(END) or region(block) is None:
        raise InputError(f"the rendered block of {name} is not one ahrena:agency block")
    return block


def parse_rendered(text: str) -> Rendered:
    """The render job's output, taken as data: a framework commit and one marker-delimited block per instruction file."""
    try:
        data = json.loads(text)
    except ValueError:
        raise InputError("the rendered directive is not JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("commit"), str) or not SHA.fullmatch(data["commit"]):
        raise InputError("the rendered directive has no framework commit")
    blocks = data.get("blocks")
    if not isinstance(blocks, dict) or not blocks or not set(blocks) <= set(INSTRUCTION_FILES):
        raise InputError("the rendered directive holds no block, or a file other than CLAUDE.md and AGENTS.md")
    return Rendered(data["commit"], {name: check_block(name, blocks[name]) for name in INSTRUCTION_FILES if name in blocks})


def render_framework(framework: Path) -> Rendered:
    """The block the installer of the framework checkout's HEAD writes into an empty folder, under an empty HOME."""
    import claude_settings_check as cs  # the grace window's renderer (#243, P2a); imported here, the sync job never renders

    files = cs.render(framework, SKILL, INSTALLER, "HEAD")
    if not files:
        raise InputError("the installer of ahrena-framework wrote nothing")
    head = subprocess.run(["git", "-C", str(framework), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    blocks: dict[str, str] = {}
    for name, text in files.items():
        found = region(text)
        if found is None:
            raise InputError(f"the installer of ahrena-framework wrote no ahrena:agency block into {name}")
        blocks[name] = text[found[0] : found[1]]
    return parse_rendered(json.dumps({"commit": head.stdout.strip(), "blocks": blocks}))


# --- the texts -----------------------------------------------------------------------------------------------------


def branch_for(number: int) -> str:
    return f"chore/{number}-ahrena-directive-sync"


def title_for(rendered: Rendered) -> str:
    return f"chore(agency): sync the Ahrena directive from ahrena-framework {rendered.commit[:7]}"


def issue_title() -> str:
    return "Sincronizar a diretiva do Ahrena com a main do ahrena-framework"


def issue_body(rendered: Rendered, files: Sequence[str]) -> str:
    return (
        "O bloco `ahrena:agency` de " + " e ".join(f"`{name}`" for name in files) + " deste repositório difere do que o instalador "
        f"do `{FRAMEWORK}` escreve hoje (commit `{rendered.commit}`).\n\n"
        "O workflow `ahrena-directive-sync` de `barte-ai-services/.github` abre o pull request que fecha esta issue e o mantém "
        "atualizado enquanto ele estiver aberto. Ele troca só o texto entre os marcadores `ahrena:agency`, nada fora deles. "
        "Basta revisar e fazer o merge.\n\n"
        "Referência: `docs/ahrena-directive-sync.md` em `barte-ai-services/.github` (barte-ai-services/.github#243).\n\n"
        f"{ISSUE_MARKER}"
    )


def pull_body(number: int, rendered: Rendered, files: Sequence[str]) -> str:
    return (
        f"Closes #{number}\n\n"
        f"Syncs the `ahrena:agency` block with the installer of `{FRAMEWORK}` at commit `{rendered.commit}`.\n\n"
        "Only the text between the `ahrena:agency` start and end markers changed, in " + " and ".join(f"`{name}`" for name in files)
        + "; nothing outside the markers, and no other file.\n\n"
        "Opened by the `ahrena-directive-sync` workflow of `barte-ai-services/.github` (docs/ahrena-directive-sync.md)."
    )


def commit_message(number: int, rendered: Rendered) -> str:
    return f"{title_for(rendered)}\n\nOnly the ahrena:agency block changes, as the installer of {FRAMEWORK} at {rendered.commit} writes it.\n\nRefs #{number}\n"


def unified(changes: Mapping[str, tuple[str, str]]) -> str:
    return "".join(
        "".join(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True), f"a/{path}", f"b/{path}"))
        for path, (old, new) in changes.items()
    )


# --- one repository ------------------------------------------------------------------------------------------------


class ProjectCache:
    """The org project, read once per run; a refusal is kept and fails every repository that needs it."""

    def __init__(self, forge: Forge, org: str) -> None:
        self.forge, self.org = forge, org
        self.value: Project | None = None
        self.error: str | None = None

    def get(self) -> Project:
        if self.value is None and self.error is None:
            try:
                project = self.forge.project(self.org, PROJECT_NUMBER)
                missing = [f"{name}={value}" for name, value in PROJECT_FIELDS.items() if value not in getattr(project.fields.get(name), "options", {})]
                if missing:
                    self.error = f"the project {PROJECT_TITLE} has no single-select option " + ", ".join(missing)
                else:
                    self.value = project
            except ForgeError as error:
                self.error = f"the project {PROJECT_TITLE} cannot be read ({error}); {PROJECT_PERMISSION}"
        if self.value is None:
            raise Failure(str(self.error))
        return self.value


def stale_files(forge: Forge, repo: Repo, rendered: Rendered, notes: list[str]) -> dict[str, tuple[str, str]]:
    changes: dict[str, tuple[str, str]] = {}
    for path in INSTRUCTION_FILES:
        entry = forge.entry(repo.name, path, repo.default_branch)
        block = rendered.blocks.get(path)
        new = None if entry is None or entry.kind != "file" or block is None else replace_block(entry.text, block)
        if entry is None:
            notes.append(f"{path}: absent")
        elif entry.kind != "file":
            notes.append(f"{path}: not a regular file, left alone")
        elif block is None:
            notes.append(f"{path}: the installer writes no block for it, left alone")
        elif new is None:
            notes.append(f"{path}: no ahrena:agency block, left alone")
        elif new != entry.text:
            changes[path] = (entry.text, new)
    return changes


def add_to_project(forge: Forge, project: Project, content_id: str, what: str, fields: bool) -> None:
    try:
        item = forge.add_to_project(project.id, content_id)
        for name, value in PROJECT_FIELDS.items() if fields else ():
            wanted = project.fields[name]
            forge.set_single_select(project.id, item, wanted.id, wanted.options[value])
    except ForgeError as error:
        raise Failure(f"{what} could not be added to the project {PROJECT_TITLE} ({error}); {PROJECT_PERMISSION}") from None


def complete_issue(forge: Forge, repo: Repo, rendered: Rendered, files: Sequence[str], labels: list[str], project: Project) -> IssueState:
    """#243/AC-5: the open sync issue, opened when there is none, in the project with its fields, read back complete.

    The fields are set only on the issue this run opened: a reused issue keeps what a person or the project's
    automation set on it since (#243/AC-6)."""
    number = forge.find_open_issue(repo.name, ISSUE_MARKER)
    created = number is None
    if number is None:
        number = forge.create_issue(repo.name, issue_title(), issue_body(rendered, files), ISSUE_TYPE, labels).number
    state = forge.issue_state(repo.name, number)
    add_to_project(forge, project, state.node_id, f"issue #{number}", fields=created)
    state = forge.issue_state(repo.name, number)
    missing = [what for what, ok in (("Issue Type Task", state.issue_type == ISSUE_TYPE), ("labels", bool(state.labels)),
                                     (f"project {PROJECT_TITLE}", PROJECT_NUMBER in state.projects)) if not ok]
    if missing:
        raise Failure(f"issue #{number} reads back without " + ", ".join(missing) + "; no pull request is opened for it")
    return state


def lease(forge: Forge, repo: Repo, branch: str) -> Commit | None:
    """The tip of the sync branch, which the App may move only while its commit is the App's (None: no branch yet)."""
    tip = forge.branch_head(repo.name, branch)
    if tip is None:
        return None
    commit = forge.commit_info(repo.name, tip)
    if commit.author_email != forge.app_email():
        raise Failure(f"the branch {branch} has a commit that is not the App's, and the sync does not overwrite it")
    return commit


def publish(forge: Forge, repo: Repo, rendered: Rendered, number: int, changes: Mapping[str, tuple[str, str]]) -> None:
    """The one commit on the tip of the default branch, through the git data API, and the branch moved to it."""
    branch = branch_for(number)
    base = forge.branch_head(repo.name, repo.default_branch)
    if base is None:
        raise Failure(f"the default branch {repo.default_branch} cannot be read")
    tip = lease(forge, repo, branch)
    if tip is not None and tip.parents == (base,) and all(forge.entry(repo.name, path, branch) == Entry("file", new) for path, (_, new) in changes.items()):
        return  # #243/AC-6: the branch already holds this sync on this default branch
    commit = forge.create_commit(repo.name, base, {path: new for path, (_, new) in changes.items()}, commit_message(number, rendered))
    if not commit.verified:
        raise Failure("GitHub did not sign the sync commit, and the sync publishes no unsigned commit")
    if tip is None:
        forge.create_branch(repo.name, branch, commit.sha)
    elif forge.branch_head(repo.name, branch) != tip.sha:
        raise Failure(f"the branch {branch} moved while the commit was made, and the sync does not overwrite what it did not read")
    else:
        forge.move_branch(repo.name, branch, commit.sha)


def sync_one(forge: Forge, repo: Repo, rendered: Rendered, dry_run: bool, project: ProjectCache) -> Outcome:
    if repo.archived:
        return Outcome(repo.name, "skipped", "archived")
    settings = forge.entry(repo.name, SETTINGS, repo.default_branch)
    if settings is None or settings.kind != "file" or not declares_ahrena(settings.text):
        return Outcome(repo.name, "skipped", f"{SETTINGS} does not declare the {MARKETPLACE} marketplace")
    outcome = Outcome(repo.name, "current")
    changes = stale_files(forge, repo, rendered, outcome.notes)
    if not changes:
        return outcome
    outcome.diff = unified(changes)
    try:
        sync_stale(forge, repo, rendered, dry_run, project, changes, outcome)
    except (Failure, ForgeError) as error:
        outcome.status, outcome.detail, outcome.failed = "failed", str(error), True
    return outcome


def sync_stale(forge: Forge, repo: Repo, rendered: Rendered, dry_run: bool, project: ProjectCache,
               changes: Mapping[str, tuple[str, str]], outcome: Outcome) -> None:
    files = list(changes)
    labels = pick_labels(forge.labels(repo.name))
    if not labels:
        raise Failure("the repository has no label among " + ", ".join(LABEL_CANDIDATES) + "; nothing is opened until one exists")
    ready = project.get()
    existing = forge.find_open_issue(repo.name, ISSUE_MARKER)
    pull = forge.find_open_pull(repo.name, branch_for(existing)) if existing is not None else None
    if dry_run:
        if existing is not None:
            lease(forge, repo, branch_for(existing))
        outcome.status = "would update" if pull else "would open"
        outcome.detail = (f"pull request #{pull.number}" if pull else f"issue #{existing} and a pull request" if existing else "an issue and a pull request") + ", for " + " and ".join(files)
        return
    state = complete_issue(forge, repo, rendered, files, labels, ready)
    publish(forge, repo, rendered, state.number, changes)
    title, body = title_for(rendered), pull_body(state.number, rendered, files)
    pull = forge.find_open_pull(repo.name, branch_for(state.number))
    if pull is None:
        pull = forge.create_pull(repo.name, branch_for(state.number), repo.default_branch, title, body)
        outcome.status = "opened"
    else:
        forge.update_pull(repo.name, pull.number, title, body)
        outcome.status = "updated"
    forge.add_labels(repo.name, pull.number, state.labels)
    add_to_project(forge, ready, pull.node_id, f"pull request #{pull.number}", fields=False)
    outcome.detail = f"issue #{state.number}, pull request #{pull.number}, for " + " and ".join(files)


# --- the run -------------------------------------------------------------------------------------------------------


def one_line(text: str) -> str:
    return " ".join(text.split())


def print_diff(diff: str) -> None:
    """The diff carries text of the repository: workflow commands are stopped while it prints, by a token it cannot guess."""
    token = secrets.token_hex(16)
    print(f"::stop-commands::{token}")
    print(diff, end="" if diff.endswith("\n") else "\n")
    print(f"::{token}::")


def report(outcome: Outcome, dry_run: bool) -> None:
    if dry_run and outcome.diff:
        print_diff(outcome.diff)
    for note in outcome.notes:
        print(f"{outcome.repository}: {note}")
    if outcome.failed:
        print(f"::error title=ahrena-directive-sync::{outcome.repository}: {one_line(outcome.detail)}")
    else:
        print(f"{outcome.repository}: {outcome.status}" + (f", {outcome.detail}" if outcome.detail else ""))


def targets(forge: Forge, org: str, only: str) -> list[Repo | str]:
    if not only:
        return sorted(forge.repositories(), key=lambda repo: repo.name.lower())
    owner, _, name = only.rpartition("/")
    if owner not in ("", org) or not NAME.fullmatch(name) or name in (".", ".."):
        raise InputError("the repository input is not a repository of the organization")
    found = forge.repository(name)
    return [found if found is not None else name]


def sync_all(forge: Forge, org: str, rendered: Rendered, only: str, dry_run: bool) -> list[Outcome]:
    """Every target repository, each on its own: a failure is kept in its outcome and the next one goes on."""
    project = ProjectCache(forge, org)
    outcomes: list[Outcome] = []
    for repo in targets(forge, org, only):
        if isinstance(repo, str):
            outcome = Outcome(repo, "failed", "the repository does not exist or the App does not reach it", failed=True)
        else:
            try:
                outcome = sync_one(forge, repo, rendered, dry_run, project)
            except (Failure, ForgeError) as error:
                outcome = Outcome(repo.name, "failed", str(error), failed=True)
        report(outcome, dry_run)
        outcomes.append(outcome)
    return outcomes


def cell(text: str) -> str:
    return one_line(text).replace("|", "\\|").replace("<", "&lt;")


def summary_of(outcomes: Sequence[Outcome], rendered: Rendered, dry_run: bool) -> str:
    lines = [
        f"## ahrena-directive-sync{' (dry run)' if dry_run else ''}",
        "",
        f"Framework commit: `{rendered.commit}`",
        "",
        "| Repository | Result | Detail |",
        "| --- | --- | --- |",
    ]
    lines += [f"| `{o.repository}` | {o.status} | {cell('; '.join([o.detail, *o.notes]).strip('; '))} |" for o in outcomes]
    for outcome in outcomes:
        if dry_run and outcome.diff:
            fence = "`" * max(3, max((len(run) for run in re.findall(r"`+", outcome.diff)), default=0) + 1)
            lines += ["", f"<details><summary><code>{outcome.repository}</code></summary>", "", f"{fence}diff", outcome.diff.rstrip("\n"), fence, "", "</details>"]
    return "\n".join(lines) + "\n"


def run_sync(forge: Forge, org: str, rendered: Rendered, only: str, dry_run: bool, summary: Path | None) -> int:
    try:
        outcomes = sync_all(forge, org, rendered, only, dry_run)
    except InputError as error:
        print(f"::error title=ahrena-directive-sync::{error}")
        return 2
    except ForgeError as error:
        print(f"::error title=ahrena-directive-sync::the repositories could not be listed ({error})")
        return 1
    if summary is not None:
        with summary.open("a", encoding="utf-8") as handle:
            handle.write(summary_of(outcomes, rendered, dry_run))
    failed = sum(outcome.failed for outcome in outcomes)
    print(f"{len(outcomes)} repositories, {failed} failed{' (dry run: nothing was opened)' if dry_run else ''}")
    return 1 if failed else 0


# --- the forge -----------------------------------------------------------------------------------------------------


class GitHub:
    """The organization on GitHub's REST and GraphQL APIs, with the installation token in the Authorization header only."""

    def __init__(self, token: str, slug: str, opener: Opener | None = None, org: str = "", api: str = API) -> None:
        self._token, self._slug, self._org, self._api = token, slug, org, api
        self._opener = opener or urllib.request.urlopen
        self._email: str | None = None

    def call(self, method: str, path: str, payload: Json | None = None) -> Json:
        data = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(f"{self._api}{path}", data=data, method=method)
        request.add_unredirected_header("Authorization", f"Bearer {self._token}")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        shown = path.split("?", 1)[0]
        try:
            with self._opener(request, timeout=TIMEOUT) as response:
                raw = response.read()
            return json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            raise ForgeError(f"{method} {shown} ({error.code})", error.code) from None
        except (OSError, ValueError) as error:
            raise ForgeError(f"{method} {shown} ({type(error).__name__})") from None

    def graphql(self, query: str, variables: dict[str, Json]) -> Json:
        answer = self.call("POST", "/graphql", {"query": query, "variables": variables})
        errors = answer.get("errors") if isinstance(answer, dict) else None
        if errors or not isinstance(answer, dict):
            kinds = sorted({str(e.get("type")) if isinstance(e, dict) and re.fullmatch(r"[A-Z_]+", str(e.get("type"))) else "ERROR" for e in errors or [None]})
            raise ForgeError(f"POST /graphql ({', '.join(kinds)})", 200)
        return answer["data"]

    def pages(self, path: str, key: str | None = None) -> list[Json]:
        items: list[Json] = []
        joiner = "&" if "?" in path else "?"
        for page in range(1, MAX_PAGES + 1):
            answer = self.call("GET", f"{path}{joiner}per_page={PAGE_SIZE}&page={page}")
            chunk = answer[key] if key else answer
            items.extend(chunk)
            if len(chunk) < PAGE_SIZE:
                break
        return items

    def repo(self, name: str) -> str:
        return f"/repos/{self._org}/{urllib.parse.quote(name, safe='')}"

    @staticmethod
    def as_repo(data: Json) -> Repo:
        return Repo(str(data["name"]), str(data["default_branch"]), bool(data.get("archived")))

    def repositories(self) -> list[Repo]:
        found = self.pages("/installation/repositories", "repositories")
        return [self.as_repo(data) for data in found if str(data.get("owner", {}).get("login", "")).lower() == self._org.lower()]

    def repository(self, name: str) -> Repo | None:
        try:
            return self.as_repo(self.call("GET", self.repo(name)))
        except ForgeError as error:
            if error.status == 404:
                return None
            raise

    def entry(self, repo: str, path: str, ref: str) -> Entry | None:
        try:
            data = self.call("GET", f"{self.repo(repo)}/contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(ref, safe='')}")
        except ForgeError as error:
            if error.status == 404:
                return None
            raise
        if isinstance(data, list):
            return Entry("dir", "")
        if data.get("type") != "file":
            return Entry(str(data.get("type", "other")), "")
        if data.get("encoding") != "base64":
            return Entry("other", "")  # a file over 1 MB comes with no content: not an instruction file the sync rewrites
        try:
            return Entry("file", base64.b64decode(data["content"]).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return Entry("other", "")

    def branch_head(self, repo: str, branch: str) -> str | None:
        try:
            return str(self.call("GET", f"{self.repo(repo)}/git/ref/heads/{urllib.parse.quote(branch)}")["object"]["sha"])
        except ForgeError as error:
            if error.status == 404:
                return None
            raise

    @staticmethod
    def as_commit(data: Json) -> Commit:
        return Commit(str(data["sha"]), tuple(str(p["sha"]) for p in data.get("parents", [])), str((data.get("author") or {}).get("email", "")),
                      (data.get("verification") or {}).get("verified") is True)

    def commit_info(self, repo: str, sha: str) -> Commit:
        return self.as_commit(self.call("GET", f"{self.repo(repo)}/git/commits/{sha}"))

    def labels(self, repo: str) -> list[str]:
        return [str(label["name"]) for label in self.pages(f"{self.repo(repo)}/labels")]

    def app_email(self) -> str:
        if self._email is None:
            user = self.call("GET", f"/users/{urllib.parse.quote(self._slug + '[bot]')}")
            self._email = f"{user['id']}+{self._slug}[bot]@users.noreply.github.com"
        return self._email

    def find_open_issue(self, repo: str, marker: str) -> int | None:
        creator = urllib.parse.quote(f"{self._slug}[bot]")
        for issue in self.pages(f"{self.repo(repo)}/issues?state=open&creator={creator}"):
            if "pull_request" not in issue and marker in str(issue.get("body") or ""):
                return int(issue["number"])
        return None

    def create_issue(self, repo: str, title: str, body: str, issue_type: str, labels: list[str]) -> Item:
        data = self.call("POST", f"{self.repo(repo)}/issues", {"title": title, "body": body, "type": issue_type, "labels": labels})
        return Item(int(data["number"]), str(data["node_id"]))

    def issue_state(self, repo: str, number: int) -> IssueState:
        query = """query($owner: String!, $name: String!, $number: Int!) {
          repository(owner: $owner, name: $name) { issue(number: $number) {
            id issueType { name } labels(first: 100) { nodes { name } }
            projectItems(first: 50) { nodes { project { number owner { ... on Organization { login } } } } } } } }"""
        issue = self.graphql(query, {"owner": self._org, "name": repo, "number": number})["repository"]["issue"]
        projects = [int(n["project"]["number"]) for n in issue["projectItems"]["nodes"]
                    if str((n["project"].get("owner") or {}).get("login", "")).lower() == self._org.lower()]
        kind = (issue.get("issueType") or {}).get("name")
        return IssueState(number, str(issue["id"]), str(kind) if kind else None, [str(n["name"]) for n in issue["labels"]["nodes"]], projects)

    def project(self, org: str, number: int) -> Project:
        query = """query($org: String!, $number: Int!) { organization(login: $org) { projectV2(number: $number) {
          id fields(first: 100) { nodes { ... on ProjectV2SingleSelectField { id name options { id name } } } } } } }"""
        project = self.graphql(query, {"org": org, "number": number})["organization"]["projectV2"]
        if not project:
            raise ForgeError("POST /graphql (NOT_FOUND)", 200)
        fields = {str(n["name"]): Field(str(n["id"]), {str(o["name"]): str(o["id"]) for o in n["options"]}) for n in project["fields"]["nodes"] if n and "options" in n}
        return Project(str(project["id"]), fields)

    def add_to_project(self, project_id: str, content_id: str) -> str:
        mutation = "mutation($project: ID!, $content: ID!) { addProjectV2ItemById(input: {projectId: $project, contentId: $content}) { item { id } } }"
        return str(self.graphql(mutation, {"project": project_id, "content": content_id})["addProjectV2ItemById"]["item"]["id"])

    def set_single_select(self, project_id: str, item_id: str, field_id: str, option_id: str) -> None:
        mutation = """mutation($project: ID!, $item: ID!, $field: ID!, $option: String!) { updateProjectV2ItemFieldValue(input: {
          projectId: $project, itemId: $item, fieldId: $field, value: {singleSelectOptionId: $option}}) { projectV2Item { id } } }"""
        self.graphql(mutation, {"project": project_id, "item": item_id, "field": field_id, "option": option_id})

    def create_commit(self, repo: str, base: str, files: dict[str, str], message: str) -> Commit:
        """Blobs, a tree on the base's tree, and a commit on the base. No author, committer or signature is sent:
        GitHub signs a commit made with an App token only when it fills the identity itself (#148)."""
        base_tree = self.call("GET", f"{self.repo(repo)}/git/commits/{base}")["tree"]["sha"]
        entries = [{"path": path, "mode": "100644", "type": "blob",
                    "sha": self.call("POST", f"{self.repo(repo)}/git/blobs", {"content": text, "encoding": "utf-8"})["sha"]}
                   for path, text in files.items()]
        tree = self.call("POST", f"{self.repo(repo)}/git/trees", {"base_tree": base_tree, "tree": entries})["sha"]
        return self.as_commit(self.call("POST", f"{self.repo(repo)}/git/commits", {"message": message, "tree": tree, "parents": [base]}))

    def create_branch(self, repo: str, branch: str, sha: str) -> None:
        self.call("POST", f"{self.repo(repo)}/git/refs", {"ref": f"refs/heads/{branch}", "sha": sha})

    def move_branch(self, repo: str, branch: str, sha: str) -> None:
        self.call("PATCH", f"{self.repo(repo)}/git/refs/heads/{urllib.parse.quote(branch)}", {"sha": sha, "force": True})

    def find_open_pull(self, repo: str, branch: str) -> Item | None:
        head = urllib.parse.quote(f"{self._org}:{branch}", safe=":")
        found = self.call("GET", f"{self.repo(repo)}/pulls?state=open&head={head}")
        return Item(int(found[0]["number"]), str(found[0]["node_id"])) if found else None

    def create_pull(self, repo: str, branch: str, base: str, title: str, body: str) -> Item:
        data = self.call("POST", f"{self.repo(repo)}/pulls", {"title": title, "body": body, "head": branch, "base": base})
        return Item(int(data["number"]), str(data["node_id"]))

    def update_pull(self, repo: str, number: int, title: str, body: str) -> None:
        self.call("PATCH", f"{self.repo(repo)}/pulls/{number}", {"title": title, "body": body})

    def add_labels(self, repo: str, number: int, labels: list[str]) -> None:
        self.call("POST", f"{self.repo(repo)}/issues/{number}/labels", {"labels": labels})


# --- the commands --------------------------------------------------------------------------------------------------


def command_render(args: argparse.Namespace) -> int:
    rendered = render_framework(args.framework)
    with args.github_output.open("a", encoding="utf-8") as handle:
        handle.write(f"commit={rendered.commit}\n")
        handle.write("rendered=" + json.dumps({"commit": rendered.commit, "blocks": rendered.blocks}, separators=(",", ":")) + "\n")
    print(f"rendered the ahrena:agency block of {FRAMEWORK} {rendered.commit} for " + " and ".join(rendered.blocks))
    return 0


def command_sync(args: argparse.Namespace, env: Mapping[str, str], forge: Forge | None) -> int:
    missing = [name for name in ("GH_TOKEN", "APP_SLUG", "RENDERED") if not env.get(name)]
    if missing:
        raise InputError(", ".join(missing) + " is not in the environment")
    rendered = parse_rendered(env["RENDERED"])
    real = forge if forge is not None else GitHub(env["GH_TOKEN"], env["APP_SLUG"], org=args.org)
    dry_run = env.get("DRY_RUN", "").lower() == "true"
    return run_sync(real, args.org, rendered, env.get("ONLY_REPOSITORY", "").strip(), dry_run, args.summary)


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None, forge: Forge | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    render = commands.add_parser("render", help="render the block of the framework checkout (the render job)")
    render.add_argument("--framework", type=Path, required=True, help="a git checkout of ahrena-framework")
    render.add_argument("--github-output", type=Path, required=True, help="the file the outputs are appended to")
    sync = commands.add_parser("sync", help="open or update the issue and the pull request of each stale repository (the sync job)")
    sync.add_argument("--org", required=True, help="the organization")
    sync.add_argument("--summary", type=Path, default=None, help="the step summary file")
    args = parser.parse_args(argv)
    environ = os.environ if env is None else env
    try:
        return command_render(args) if args.command == "render" else command_sync(args, environ, forge)
    except InputError as error:
        print(f"::error title=ahrena-directive-sync::{error}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
