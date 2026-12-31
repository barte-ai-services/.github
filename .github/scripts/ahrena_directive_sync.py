#!/usr/bin/env python3
"""Keeps the `ahrena:agency` and `barte:handbook` blocks current in every repository of the organization (barte-ai-services/.github#243, P2b, and #266).

Stdlib only. ahrena-directive-sync.yml runs it in two jobs that never share a runner:

    ahrena_directive_sync.py render --framework DIR --github-output FILE
        In the `render` job, which holds no secret: runs the installer of the ahrena-framework checkout DIR (its HEAD,
        framework main) in an empty folder under an empty HOME (claude_settings_check.render, the code of the grace
        window), and writes `commit=<sha>` and `rendered=<json>` to FILE. The JSON is data: the framework commit and, per
        instruction file, the block between `<!-- ahrena:agency:start -->` and `<!-- ahrena:agency:end -->`.

    ahrena_directive_sync.py sync --org ORG --handbook FILE [--summary FILE]
        In the `sync` job, the only one with the App token, and with no code of a caller or of the framework: reads
        RENDERED (that JSON, validated as data), GH_TOKEN and APP_SLUG (the herald-barte installation token and slug),
        ONLY_REPOSITORY (optional) and DRY_RUN from the environment, and FILE, the agents/handbook-block.md of this
        run's own checkout: exactly one `barte:handbook` block, or exit 2. The commit named for it is the last one that
        changed FILE, so the checkout needs its history. Which block a repository gets is decided per block:
          - `ahrena:agency`, in CLAUDE.md and AGENTS.md: when `.claude/settings.json` declares the `ahrena` marketplace;
          - `barte:handbook`, in AGENTS.md: whenever the file holds that one block. Without `ahrena`, only this block.
        For each repository the installation reaches with one of its blocks different from the source:
          1. one open issue, reused when there is one (found by a marker in its body, opened by the App): Issue Type
             `Task`, the repository's labels among LABEL_CANDIDATES, the org project PROJECT_NUMBER with PROJECT_FIELDS;
             then read back, and the repository fails when the type, the labels, the project or the acceptance
             criteria are missing. A reused issue with no criteria section gets one, and the rest of its body stays;
          2. one pull request from `chore/<issue>-ahrena-directive-sync` against the default branch, `Closes #<issue>`,
             with the issue's labels and in the same project, whose one commit, on the tip of the default branch,
             replaces only the text between the markers. The commit is made through the git data API, so GitHub signs it
             as the App; an unsigned answer is never published. git only reads the history of FILE.
          3. a later run updates the same pull request (its branch moves to a new commit on the current default branch
             when either changed, or when its commit has a subject of another format) and opens no second issue or pull
             request. A framework commit that leaves the block as it was rewrites nothing. A current repository gets
             neither.
        A file without the block, with it repeated or malformed, or that is not a regular file, is left alone and
        reported; no block is ever created. A repository that fails does not stop the others; each failure is one `::error`, the step summary lists every repository, and the exit is 1.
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
HANDBOOK_FILE = "AGENTS.md"
HANDBOOK_SOURCE = "agents/handbook-block.md"
HANDBOOK_REPOSITORY = "barte-ai-services/.github"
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
# What check-traceability.py of ahrena-framework reads in the issue a pull request closes. The callers have no test of the
# sync, so each criterion ends with the words by which that check takes it as decided by a reader.
CRITERIA = (
    "### Critérios de aceite\n\n"
    "- AC-1: Cada bloco citado no corpo do pull request fica igual à fonte dele, no commit citado. (checked by review)\n"
    "- AC-2: O pull request muda só o texto entre os marcadores desses blocos, e nenhum outro arquivo. (checked by review)"
)
CRITERIA_HEADING = re.compile(r"^#{1,6}\s*(?:Acceptance criteria|Crit[ée]rios de aceite)\s*$", re.IGNORECASE | re.MULTILINE)
NOT_PROSE = re.compile(r"^(```|~~~).*?^\1[^\n]*$|<!--.*?-->", re.DOTALL | re.MULTILINE)
COMMIT_ID = re.compile(r"\b[0-9a-f]{7}(?:[0-9a-f]{33})?\b")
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
class Markers:
    """The two lines that delimit a block. `whole_lines`: a marker that shares its line with other text is malformed."""

    name: str
    start: str
    end: str
    whole_lines: bool = False


DIRECTIVE = Markers("ahrena:agency", START, END)
# handbook-check.yml compares whole lines, so text beside a marker would never pass it
HANDBOOK = Markers("barte:handbook", "<!-- barte:handbook:start -->", "<!-- barte:handbook:end -->", whole_lines=True)
BLOCKS = (DIRECTIVE, HANDBOOK)


@dataclass(frozen=True)
class Rendered:
    """What the callers should hold: the commit the block comes from and the block per instruction file."""

    commit: str
    blocks: dict[str, str]


@dataclass(frozen=True)
class Sources:
    directive: Rendered
    handbook: Rendered

    def of(self, markers: Markers) -> Rendered:
        return self.directive if markers == DIRECTIVE else self.handbook


@dataclass(frozen=True)
class Changes:
    """What one repository's sync writes: each file's old and new text, and the files where each block changes."""

    files: dict[str, tuple[str, str]]
    blocks: dict[Markers, list[str]]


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
    message: str = ""


@dataclass(frozen=True)
class Item:
    number: int
    node_id: str


@dataclass(frozen=True)
class Pull(Item):
    title: str
    body: str


@dataclass(frozen=True)
class IssueState:
    number: int
    node_id: str
    body: str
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
    def update_issue_body(self, repo: str, number: int, body: str) -> None: ...
    def issue_state(self, repo: str, number: int) -> IssueState: ...
    def project(self, org: str, number: int) -> Project: ...
    def add_to_project(self, project_id: str, content_id: str) -> str: ...
    def set_single_select(self, project_id: str, item_id: str, field_id: str, option_id: str) -> None: ...
    def create_commit(self, repo: str, base: str, files: dict[str, str], message: str) -> Commit: ...
    def create_branch(self, repo: str, branch: str, sha: str) -> None: ...
    def move_branch(self, repo: str, branch: str, sha: str) -> None: ...
    def find_open_pull(self, repo: str, branch: str) -> Pull | None: ...
    def create_pull(self, repo: str, branch: str, base: str, title: str, body: str) -> Item: ...
    def update_pull(self, repo: str, number: int, title: str, body: str) -> None: ...
    def add_labels(self, repo: str, number: int, labels: list[str]) -> None: ...


# --- the block -----------------------------------------------------------------------------------------------------


def region(text: str, markers: Markers = DIRECTIVE) -> tuple[int, int] | None:
    """Where the one block of `text` starts and ends, or None when there is no block, or more than one, or it is malformed."""
    if text.count(markers.start) != 1 or text.count(markers.end) != 1:
        return None
    start, end = text.find(markers.start), text.find(markers.end) + len(markers.end)
    if end < start + len(markers.start) or holds_marker(text[start:end], [other for other in BLOCKS if other != markers]):
        return None
    alone = text[:start].endswith("\n") or start == 0, text[end:].startswith("\n") or end == len(text)
    return None if markers.whole_lines and not all(alone) else (start, end)


def holds_marker(text: str, blocks: Sequence[Markers]) -> bool:
    return any(marker in text for markers in blocks for marker in (markers.start, markers.end))


def replace_block(text: str, block: str, markers: Markers = DIRECTIVE) -> str | None:
    """`text` with its block replaced by `block`, and nothing outside the markers touched; None when it has no single block."""
    found = region(text, markers)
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


def read_handbook(source: Path) -> Rendered:
    """agents/handbook-block.md of the checkout this run is from, taken as data, and the last commit that changed it.

    That commit, unlike the checkout's HEAD, stays the same while other files change, so the texts stay the same too."""
    try:
        with source.open("rb") as handle:
            text = handle.read(MAX_BLOCK + 1).decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise InputError(f"{HANDBOOK_SOURCE} cannot be read") from None
    block = text.removesuffix("\n")
    if len(text.encode()) > MAX_BLOCK or text != f"{block}\n" or region(block, HANDBOOK) != (0, len(block)):
        raise InputError(f"{HANDBOOK_SOURCE} is not one {HANDBOOK.name} block")
    log = subprocess.run(["git", "-C", str(source.parent), "log", "-1", "--format=%H", "--", source.name], capture_output=True, text=True, check=False)
    commit = log.stdout.strip()
    if not SHA.fullmatch(commit):
        raise InputError(f"the last commit of {HANDBOOK_SOURCE} cannot be read")
    return Rendered(commit, {HANDBOOK_FILE: block})


# --- the texts -----------------------------------------------------------------------------------------------------


def branch_for(number: int) -> str:
    return f"chore/{number}-ahrena-directive-sync"


def title_for(sources: Sources, changes: Changes) -> str:
    """The commit's subject and the pull request's title: with the ` (#12345)` of the squash, at most 72 characters."""
    directive, handbook = sources.directive.commit[:7], sources.handbook.commit[:7]
    if HANDBOOK not in changes.blocks:
        return f"chore(agency): sync the Ahrena directive at {directive}"
    if DIRECTIVE not in changes.blocks:
        return f"chore(agency): sync the handbook block at {handbook}"
    return f"chore(agency): sync Ahrena {directive} and handbook {handbook}"


def issue_title(changes: Changes) -> str:
    if HANDBOOK not in changes.blocks:
        return "Sincronizar a diretiva do Ahrena com a main do ahrena-framework"
    if DIRECTIVE not in changes.blocks:
        return f"Sincronizar o bloco do handbook com a main do {HANDBOOK_REPOSITORY}"
    return "Sincronizar a diretiva do Ahrena e o bloco do handbook"


def issue_body(sources: Sources, changes: Changes) -> str:
    origins = {DIRECTIVE: f"do que o instalador do `{FRAMEWORK}` escreve hoje", HANDBOOK: f"do `{HANDBOOK_SOURCE}` de `{HANDBOOK_REPOSITORY}`"}
    stale = "".join(
        f"- O bloco `{markers.name}` de " + " e ".join(f"`{path}`" for path in files) + f" difere {origins[markers]} (commit `{sources.of(markers).commit}`).\n"
        for markers, files in changes.blocks.items()
    )
    return (
        f"Neste repositório, quando esta issue foi aberta:\n\n{stale}\n"
        "O workflow `ahrena-directive-sync` de `barte-ai-services/.github` abre o pull request que fecha esta issue e o mantém "
        "atualizado enquanto ele estiver aberto. Ele troca só o texto entre os marcadores dos blocos que sincroniza, nada fora "
        "deles, e o corpo do pull request diz quais mudaram. Basta revisar e fazer o merge.\n\n"
        "Referência: `docs/ahrena-directive-sync.md` em `barte-ai-services/.github` (barte-ai-services/.github#243).\n\n"
        f"{CRITERIA}\n\n{ISSUE_MARKER}"
    )


def has_criteria(body: str) -> bool:
    return CRITERIA_HEADING.search(NOT_PROSE.sub("", body)) is not None


def with_criteria(body: str) -> str:
    """The body of a sync issue with the criteria before its marker, and the rest of it as it was."""
    before, marker, after = body.rpartition(ISSUE_MARKER)
    return f"{before}{CRITERIA}\n\n{marker}{after}"


def same_but_commits(one: str, other: str) -> bool:
    """Whether two texts of the sync differ only in the commits they name.

    ahrena-framework moves many times a day without changing the directive. A text that names an earlier commit with the
    same block is still true, and rewriting it would start every check of the caller again."""
    return COMMIT_ID.sub("", one) == COMMIT_ID.sub("", other)


def pull_body(number: int, sources: Sources, changes: Changes) -> str:
    origins = {DIRECTIVE: f"as the installer of `{FRAMEWORK}` writes it", HANDBOOK: f"as `{HANDBOOK_SOURCE}` of `{HANDBOOK_REPOSITORY}` holds it"}
    synced = "".join(
        f"- `{markers.name}` in " + " and ".join(f"`{path}`" for path in files) + f", {origins[markers]} at commit `{sources.of(markers).commit}`.\n"
        for markers, files in changes.blocks.items()
    )
    return (
        f"Closes #{number}\n\n"
        f"Syncs:\n\n{synced}\n"
        "Only the text between the start and end markers named above changed; nothing outside them, and no other file.\n\n"
        "Opened by the `ahrena-directive-sync` workflow of `barte-ai-services/.github` (docs/ahrena-directive-sync.md)."
    )


def commit_message(number: int, sources: Sources, changes: Changes) -> str:
    origins = {DIRECTIVE: FRAMEWORK, HANDBOOK: HANDBOOK_REPOSITORY}
    synced = "\n".join(f"{markers.name}: {origins[markers]} at {sources.of(markers).commit}" for markers in changes.blocks)
    return f"{title_for(sources, changes)}\n\nOnly the text between these markers changes:\n{synced}\n\nRefs #{number}\n"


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


def left_alone(path: str, text: str, markers: Markers) -> str:
    problem = f"{markers.name} block repeated or malformed" if holds_marker(text, [markers]) else f"no {markers.name} block"
    return f"{path}: {problem}, left alone"


def updated(path: str, text: str, markers: Markers, sources: Sources, notes: list[str]) -> str:
    """`text` with the block of `markers` as its source has it, or `text` itself, with a note when the block is left alone."""
    block = sources.of(markers).blocks.get(path)
    if block is None:
        if markers == DIRECTIVE:
            notes.append(f"{path}: the installer writes no block for it, left alone")
        return text
    new = replace_block(text, block, markers)
    if new is None:
        notes.append(left_alone(path, text, markers))
        return text
    return new


def changes_of(forge: Forge, repo: Repo, sources: Sources, blocks: Sequence[Markers], notes: list[str]) -> Changes:
    """What brings `blocks` up to date in the instruction files that carry them; what cannot be is left alone, in `notes`."""
    changes = Changes({}, {})
    for path in INSTRUCTION_FILES if DIRECTIVE in blocks else (HANDBOOK_FILE,):
        entry = forge.entry(repo.name, path, repo.default_branch)
        if entry is None or entry.kind != "file":
            notes.append(f"{path}: absent" if entry is None else f"{path}: not a regular file, left alone")
            continue
        text = entry.text
        for markers in blocks:
            before, text = text, updated(path, text, markers, sources, notes)
            if text != before:
                changes.blocks.setdefault(markers, []).append(path)
        if text != entry.text:
            changes.files[path] = (entry.text, text)
    return changes


def add_to_project(forge: Forge, project: Project, content_id: str, what: str, fields: bool) -> None:
    try:
        item = forge.add_to_project(project.id, content_id)
        for name, value in PROJECT_FIELDS.items() if fields else ():
            wanted = project.fields[name]
            forge.set_single_select(project.id, item, wanted.id, wanted.options[value])
    except ForgeError as error:
        raise Failure(f"{what} could not be added to the project {PROJECT_TITLE} ({error}); {PROJECT_PERMISSION}") from None


def complete_issue(forge: Forge, repo: Repo, sources: Sources, changes: Changes, labels: list[str], project: Project) -> IssueState:
    """#243/AC-5: the open sync issue, opened when there is none, in the project with its fields, read back complete.

    The fields are set only on the issue this run opened: a reused issue keeps what a person or the project's
    automation set on it since (#243/AC-6). Its body changes only to receive the criteria when it has none."""
    number = forge.find_open_issue(repo.name, ISSUE_MARKER)
    created = number is None
    if number is None:
        number = forge.create_issue(repo.name, issue_title(changes), issue_body(sources, changes), ISSUE_TYPE, labels).number
    state = forge.issue_state(repo.name, number)
    if not has_criteria(state.body):
        forge.update_issue_body(repo.name, number, with_criteria(state.body))
    add_to_project(forge, project, state.node_id, f"issue #{number}", fields=created)
    state = forge.issue_state(repo.name, number)
    missing = [what for what, ok in (("Issue Type Task", state.issue_type == ISSUE_TYPE), ("labels", bool(state.labels)),
                                     ("acceptance criteria", has_criteria(state.body)),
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


def publish(forge: Forge, repo: Repo, sources: Sources, number: int, changes: Changes) -> bool:
    """The one commit on the tip of the default branch, through the git data API, and the branch moved to it.

    False when the branch is left as it is: it already holds this sync, on this default branch, under today's subject."""
    branch = branch_for(number)
    base = forge.branch_head(repo.name, repo.default_branch)
    if base is None:
        raise Failure(f"the default branch {repo.default_branch} cannot be read")
    tip = lease(forge, repo, branch)
    files = {path: new for path, (_, new) in changes.files.items()}
    if (tip is not None and tip.parents == (base,) and same_but_commits(tip.message.partition("\n")[0], title_for(sources, changes))
            and all(forge.entry(repo.name, path, branch) == Entry("file", new) for path, new in files.items())):
        return False
    commit = forge.create_commit(repo.name, base, files, commit_message(number, sources, changes))
    if not commit.verified:
        raise Failure("GitHub did not sign the sync commit, and the sync publishes no unsigned commit")
    if tip is None:
        forge.create_branch(repo.name, branch, commit.sha)
    elif forge.branch_head(repo.name, branch) != tip.sha:
        raise Failure(f"the branch {branch} moved while the commit was made, and the sync does not overwrite what it did not read")
    else:
        forge.move_branch(repo.name, branch, commit.sha)
    return True


def sync_one(forge: Forge, repo: Repo, sources: Sources, dry_run: bool, project: ProjectCache) -> Outcome:
    if repo.archived:
        return Outcome(repo.name, "skipped", "archived")
    settings = forge.entry(repo.name, SETTINGS, repo.default_branch)
    ahrena = settings is not None and settings.kind == "file" and declares_ahrena(settings.text)
    outcome = Outcome(repo.name, "current")
    changes = changes_of(forge, repo, sources, BLOCKS if ahrena else (HANDBOOK,), outcome.notes)
    if not ahrena and outcome.notes:  # its one block could not be read, so nothing here is the sync's
        outcome.status, outcome.detail = "skipped", f"{SETTINGS} does not declare the {MARKETPLACE} marketplace"
    if not changes.files:
        return outcome
    outcome.diff = unified(changes.files)
    try:
        sync_stale(forge, repo, sources, dry_run, project, changes, outcome)
    except (Failure, ForgeError) as error:
        outcome.status, outcome.detail, outcome.failed = "failed", str(error), True
    return outcome


def sync_stale(forge: Forge, repo: Repo, sources: Sources, dry_run: bool, project: ProjectCache,
               changes: Changes, outcome: Outcome) -> None:
    where = " and ".join(changes.files) + " (" + ", ".join(markers.name for markers in changes.blocks) + ")"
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
        outcome.detail = (f"pull request #{pull.number}" if pull else f"issue #{existing} and a pull request" if existing else "an issue and a pull request") + ", for " + where
        return
    state = complete_issue(forge, repo, sources, changes, labels, ready)
    published = publish(forge, repo, sources, state.number, changes)
    title, body = title_for(sources, changes), pull_body(state.number, sources, changes)
    opened = forge.find_open_pull(repo.name, branch_for(state.number))
    pull = opened or forge.create_pull(repo.name, branch_for(state.number), repo.default_branch, title, body)
    outcome.status = "updated" if opened else "opened"
    if opened and (published or not same_but_commits(f"{opened.title}\n{opened.body}", f"{title}\n{body}")):
        forge.update_pull(repo.name, pull.number, title, body)
    forge.add_labels(repo.name, pull.number, state.labels)
    add_to_project(forge, ready, pull.node_id, f"pull request #{pull.number}", fields=False)
    outcome.detail = f"issue #{state.number}, pull request #{pull.number}, for {where}"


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


def sync_all(forge: Forge, org: str, sources: Sources, only: str, dry_run: bool) -> list[Outcome]:
    """Every target repository, each on its own: a failure is kept in its outcome and the next one goes on."""
    project = ProjectCache(forge, org)
    outcomes: list[Outcome] = []
    for repo in targets(forge, org, only):
        if isinstance(repo, str):
            outcome = Outcome(repo, "failed", "the repository does not exist or the App does not reach it", failed=True)
        else:
            try:
                outcome = sync_one(forge, repo, sources, dry_run, project)
            except (Failure, ForgeError) as error:
                outcome = Outcome(repo.name, "failed", str(error), failed=True)
        report(outcome, dry_run)
        outcomes.append(outcome)
    return outcomes


def cell(text: str) -> str:
    return one_line(text).replace("|", "\\|").replace("<", "&lt;")


def summary_of(outcomes: Sequence[Outcome], sources: Sources, dry_run: bool) -> str:
    lines = [
        f"## ahrena-directive-sync{' (dry run)' if dry_run else ''}",
        "",
        f"Framework commit: `{sources.directive.commit}`",
        "",
        f"Handbook block commit: `{sources.handbook.commit}`",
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


def run_sync(forge: Forge, org: str, sources: Sources, only: str, dry_run: bool, summary: Path | None) -> int:
    try:
        outcomes = sync_all(forge, org, sources, only, dry_run)
    except InputError as error:
        print(f"::error title=ahrena-directive-sync::{error}")
        return 2
    except ForgeError as error:
        print(f"::error title=ahrena-directive-sync::the repositories could not be listed ({error})")
        return 1
    if summary is not None:
        with summary.open("a", encoding="utf-8") as handle:
            handle.write(summary_of(outcomes, sources, dry_run))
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
                      (data.get("verification") or {}).get("verified") is True, str(data.get("message") or ""))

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

    def update_issue_body(self, repo: str, number: int, body: str) -> None:
        self.call("PATCH", f"{self.repo(repo)}/issues/{number}", {"body": body})

    def issue_state(self, repo: str, number: int) -> IssueState:
        query = """query($owner: String!, $name: String!, $number: Int!) {
          repository(owner: $owner, name: $name) { issue(number: $number) {
            id body issueType { name } labels(first: 100) { nodes { name } }
            projectItems(first: 50) { nodes { project { number owner { ... on Organization { login } } } } } } } }"""
        issue = self.graphql(query, {"owner": self._org, "name": repo, "number": number})["repository"]["issue"]
        projects = [int(n["project"]["number"]) for n in issue["projectItems"]["nodes"]
                    if str((n["project"].get("owner") or {}).get("login", "")).lower() == self._org.lower()]
        kind = (issue.get("issueType") or {}).get("name")
        return IssueState(number, str(issue["id"]), str(issue["body"]), str(kind) if kind else None, [str(n["name"]) for n in issue["labels"]["nodes"]], projects)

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

    def find_open_pull(self, repo: str, branch: str) -> Pull | None:
        head = urllib.parse.quote(f"{self._org}:{branch}", safe=":")
        found = self.call("GET", f"{self.repo(repo)}/pulls?state=open&head={head}")
        if not found:
            return None
        pull = found[0]
        return Pull(int(pull["number"]), str(pull["node_id"]), str(pull["title"]), str(pull.get("body") or ""))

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
    sources = Sources(parse_rendered(env["RENDERED"]), read_handbook(args.handbook))
    real = forge if forge is not None else GitHub(env["GH_TOKEN"], env["APP_SLUG"], org=args.org)
    dry_run = env.get("DRY_RUN", "").lower() == "true"
    return run_sync(real, args.org, sources, env.get("ONLY_REPOSITORY", "").strip(), dry_run, args.summary)


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None, forge: Forge | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    render = commands.add_parser("render", help="render the block of the framework checkout (the render job)")
    render.add_argument("--framework", type=Path, required=True, help="a git checkout of ahrena-framework")
    render.add_argument("--github-output", type=Path, required=True, help="the file the outputs are appended to")
    sync = commands.add_parser("sync", help="open or update the issue and the pull request of each stale repository (the sync job)")
    sync.add_argument("--org", required=True, help="the organization")
    sync.add_argument("--handbook", type=Path, required=True, help=f"{HANDBOOK_SOURCE} of the checkout this run is from, with its history")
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
