"""Tests of the directive and handbook block sync (barte-ai-services/.github#243, part P2b, #266 and #269).

No network: the forge is an in-memory fake behind the same interface the real one implements, the installer is a fixture
in a temporary git repository, and the real REST client is driven by a fake opener. No real organization data: every
repository, label, project id and token below is invented. Set AHRENA_FRAMEWORK to a checkout of ahrenatechnology/
ahrena-framework to also render its real installer (scripts-test.yml does).

    python3 .github/scripts/ahrena_directive_sync_test.py
"""

from __future__ import annotations

import base64
import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, ClassVar

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))

import ahrena_directive_sync as ads  # noqa: E402  (after the path insert)

WORKFLOW = (REPO / ".github" / "workflows" / "ahrena-directive-sync.yml").read_text(encoding="utf-8")
SCRIPTS_TEST = (REPO / ".github" / "workflows" / "scripts-test.yml").read_text(encoding="utf-8")
DOC = REPO / "docs" / "ahrena-directive-sync.md"

ORG = "example-org"
APP_EMAIL = "1+example-app[bot]@users.noreply.github.com"
COMMIT = "a" * 40
OLD = f"{ads.START}\n## Old directive\n\nThe text the installer wrote before.\n{ads.END}"
NEW = f"{ads.START}\n## New directive\n\nThe text the installer writes now.\n{ads.END}"
HANDBOOK_START, HANDBOOK_END = "<!-- barte:handbook:start -->", "<!-- barte:handbook:end -->"
HANDBOOK_OLD = f"{HANDBOOK_START}\nhandbook\n{HANDBOOK_END}"
HANDBOOK_NEW = f"{HANDBOOK_START}\n## New handbook\n\nThe text of agents/handbook-block.md now.\n{HANDBOOK_END}"
RENDERED = ads.Rendered(COMMIT, {"CLAUDE.md": NEW, "AGENTS.md": NEW})
SOURCES = ads.Sources(RENDERED, ads.Rendered("b" * 40, {"AGENTS.md": HANDBOOK_OLD}))
SETTINGS = json.dumps({"extraKnownMarketplaces": {"ahrena": {"source": {"source": "github", "repo": "x/y", "ref": "main"}}}})
LABELS = ["ci 🏗️", "documentation 📃", "bug", "enhancement"]
FIELDS = {name: ads.Field(f"F_{index}", {option: f"O_{index}_{option}" for option in (wanted, "Other")})
          for index, (name, wanted) in enumerate(ads.PROJECT_FIELDS.items())}

# reason: test doubles carry whatever JSON the forge would return (#243)
Value = Any


def claude_md(block: str) -> str:
    return f"# Repo\n\nBefore the block, kept.\n\n{block}\n\nAfter the block, kept.\n"


def agents_md(block: str, handbook: str = HANDBOOK_OLD) -> str:
    return f"# AGENTS.md\n\nBefore the blocks, kept.\n\n{handbook}\n\nBetween the blocks, kept.\n\n{block}\n\nAfter the blocks, kept.\n"


@dataclass
class FakeCommit:
    files: dict[str, ads.Entry]
    parents: tuple[str, ...]
    author: str
    verified: bool = True
    message: str = ""


@dataclass
class FakeRepo:
    name: str
    default: str = "main"
    archived: bool = False
    labels: list[str] = field(default_factory=lambda: list(LABELS))
    branches: dict[str, str] = field(default_factory=dict)
    issues: dict[int, dict[str, Value]] = field(default_factory=dict)
    pulls: dict[int, dict[str, Value]] = field(default_factory=dict)
    next_number: int = 1


class FakeForge:
    """The organization in memory. Every write is recorded in `writes`; a test reads the state after a run."""

    def __init__(self) -> None:
        self.repos: dict[str, FakeRepo] = {}
        self.commits: dict[str, FakeCommit] = {}
        self.writes: list[tuple[str, ...]] = []
        self.project_items: dict[str, dict[str, str]] = {}  # content node id -> field id -> option id
        self.project_readable = True
        self.project_add_refused = False
        self.drop_type_on_read = False
        self.unsigned = False
        self.counter = 0

    # --- fixture helpers ---

    def sha(self) -> str:
        self.counter += 1
        return f"{self.counter:040x}"

    def add_repo(self, name: str, files: dict[str, str | ads.Entry], **kwargs: Value) -> FakeRepo:
        repo = FakeRepo(name, **kwargs)
        entries = {path: (value if isinstance(value, ads.Entry) else ads.Entry("file", value)) for path, value in files.items()}
        sha = self.sha()
        self.commits[sha] = FakeCommit(entries, (), "person@example.com")
        repo.branches[repo.default] = sha
        self.repos[name] = repo
        return repo

    def push_default(self, name: str, path: str, text: str) -> None:
        """A person's commit on the default branch."""
        repo = self.repos[name]
        head = repo.branches[repo.default]
        sha = self.sha()
        self.commits[sha] = FakeCommit({**self.commits[head].files, path: ads.Entry("file", text)}, (head,), "person@example.com")
        repo.branches[repo.default] = sha

    def files_at(self, name: str, ref: str) -> dict[str, ads.Entry]:
        repo = self.repos[name]
        return self.commits[repo.branches.get(ref, ref)].files

    # --- the interface ---

    def repositories(self) -> list[ads.Repo]:
        return [self.repository(name) for name in self.repos]  # type: ignore[misc]

    def repository(self, name: str) -> ads.Repo | None:
        repo = self.repos.get(name)
        return ads.Repo(repo.name, repo.default, repo.archived) if repo else None

    def entry(self, repo: str, path: str, ref: str) -> ads.Entry | None:
        return self.files_at(repo, ref).get(path)

    def branch_head(self, repo: str, branch: str) -> str | None:
        return self.repos[repo].branches.get(branch)

    def commit_info(self, repo: str, sha: str) -> ads.Commit:
        commit = self.commits[sha]
        return ads.Commit(sha, commit.parents, commit.author, commit.verified, commit.message)

    def labels(self, repo: str) -> list[str]:
        return list(self.repos[repo].labels)

    def app_email(self) -> str:
        return APP_EMAIL

    def find_open_issue(self, repo: str, marker: str) -> int | None:
        for number, issue in self.repos[repo].issues.items():
            if issue["state"] == "open" and issue["author"] == APP_EMAIL and marker in issue["body"]:
                return number
        return None

    def create_issue(self, repo: str, title: str, body: str, issue_type: str, labels: list[str]) -> ads.Item:
        self.writes.append(("create_issue", repo))
        fake = self.repos[repo]
        number = fake.next_number
        fake.next_number += 1
        node = f"I_{repo}_{number}"
        fake.issues[number] = {"title": title, "body": body, "type": issue_type, "labels": list(labels), "state": "open", "author": APP_EMAIL, "node": node}
        return ads.Item(number, node)

    def update_issue_body(self, repo: str, number: int, body: str) -> None:
        self.writes.append(("update_issue_body", repo))
        self.repos[repo].issues[number]["body"] = body

    def issue_state(self, repo: str, number: int) -> ads.IssueState:
        issue = self.repos[repo].issues[number]
        projects = [ads.PROJECT_NUMBER] if issue["node"] in self.project_items else []
        kind = None if self.drop_type_on_read else issue["type"]
        return ads.IssueState(number, issue["node"], issue["body"], kind, list(issue["labels"]), projects)

    def project(self, org: str, number: int) -> ads.Project:
        if not self.project_readable:
            raise ads.ForgeError("POST /graphql (FORBIDDEN)", 200)
        assert (org, number) == (ORG, ads.PROJECT_NUMBER)
        return ads.Project("P_1", FIELDS)

    def add_to_project(self, project_id: str, content_id: str) -> str:
        self.writes.append(("add_to_project", content_id))
        if self.project_add_refused:
            raise ads.ForgeError("POST /graphql (FORBIDDEN)", 200)
        self.project_items.setdefault(content_id, {})
        return f"PVTI_{content_id}"

    def set_single_select(self, project_id: str, item_id: str, field_id: str, option_id: str) -> None:
        self.writes.append(("set_field", item_id))
        self.project_items[item_id.removeprefix("PVTI_")][field_id] = option_id

    def create_commit(self, repo: str, base: str, files: dict[str, str], message: str) -> ads.Commit:
        self.writes.append(("create_commit", repo))
        sha = self.sha()
        merged = {**self.commits[base].files, **{path: ads.Entry("file", text) for path, text in files.items()}}
        self.commits[sha] = FakeCommit(merged, (base,), APP_EMAIL, not self.unsigned, message)
        self.last_message = message
        self.last_files = dict(files)
        return ads.Commit(sha, (base,), APP_EMAIL, not self.unsigned)

    def create_branch(self, repo: str, branch: str, sha: str) -> None:
        self.writes.append(("create_branch", repo))
        assert branch not in self.repos[repo].branches
        self.repos[repo].branches[branch] = sha

    def move_branch(self, repo: str, branch: str, sha: str) -> None:
        self.writes.append(("move_branch", repo))
        assert branch in self.repos[repo].branches
        self.repos[repo].branches[branch] = sha

    def find_open_pull(self, repo: str, branch: str) -> ads.Pull | None:
        for number, pull in self.repos[repo].pulls.items():
            if pull["state"] == "open" and pull["head"] == branch:
                return ads.Pull(number, pull["node"], pull["title"], pull["body"])
        return None

    def create_pull(self, repo: str, branch: str, base: str, title: str, body: str) -> ads.Item:
        self.writes.append(("create_pull", repo))
        fake = self.repos[repo]
        number = fake.next_number
        fake.next_number += 1
        node = f"PR_{repo}_{number}"
        fake.pulls[number] = {"head": branch, "base": base, "title": title, "body": body, "state": "open", "labels": [], "node": node}
        return ads.Item(number, node)

    def update_pull(self, repo: str, number: int, title: str, body: str) -> None:
        self.writes.append(("update_pull", repo))
        self.repos[repo].pulls[number].update(title=title, body=body)

    def add_labels(self, repo: str, number: int, labels: list[str]) -> None:
        self.writes.append(("add_labels", repo))
        self.repos[repo].pulls[number]["labels"] = sorted(set(self.repos[repo].pulls[number]["labels"]) | set(labels))


def stale_forge() -> FakeForge:
    forge = FakeForge()
    forge.add_repo("stale", {ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(OLD), "AGENTS.md": agents_md(OLD), "README.md": "r\n"})
    return forge


def run(forge: FakeForge, dry_run: bool = False, only: str = "") -> tuple[list[ads.Outcome], str]:
    out = io.StringIO()
    with redirect_stdout(out):
        outcomes = ads.sync_all(forge, ORG, SOURCES, only=only, dry_run=dry_run)
    return outcomes, out.getvalue()


def outside(text: str) -> tuple[str, str]:
    start, end = text.index(ads.START), text.index(ads.END) + len(ads.END)
    return text[:start], text[end:]


class Block(unittest.TestCase):
    def test_replace_changes_only_the_text_between_the_markers(self) -> None:
        for before in (claude_md(OLD), agents_md(OLD)):
            after = ads.replace_block(before, NEW)
            assert after is not None
            self.assertEqual(outside(after), outside(before))
            self.assertIn(NEW, after)
            self.assertNotIn("Old directive", after)

    def test_a_file_with_no_block_or_a_malformed_one_is_not_rewritten(self) -> None:
        self.assertIsNone(ads.replace_block("# no block\n", NEW))
        self.assertIsNone(ads.replace_block(f"{ads.END}\nx\n{ads.START}\n", NEW))
        self.assertIsNone(ads.replace_block(f"{OLD}\n{OLD}\n", NEW))

    def test_declares_ahrena_reads_the_marketplace(self) -> None:
        self.assertTrue(ads.declares_ahrena(SETTINGS))
        self.assertFalse(ads.declares_ahrena(json.dumps({"extraKnownMarketplaces": {"barte": {}}})))
        self.assertFalse(ads.declares_ahrena("{not json"))
        self.assertFalse(ads.declares_ahrena("[]"))

    def test_labels_are_the_candidates_the_repository_has_in_candidate_order(self) -> None:
        self.assertEqual(ads.pick_labels(["enhancement", "ci 🏗️", "bug", "Documentation 📃"]), ["ci 🏗️", "Documentation 📃", "enhancement"])
        self.assertEqual(ads.pick_labels(["bug", "circle"]), [])


class Rendering(unittest.TestCase):
    def framework(self, tmp: Path, block: str) -> Path:
        repo = tmp / "framework"
        script = repo / ads.INSTALLER
        script.parent.mkdir(parents=True)
        script.write_text(
            "import os, sys, pathlib\n"
            "home = pathlib.Path(os.environ['HOME'])\n"
            "assert home.is_dir() and not any(home.iterdir()), 'HOME is not empty'\n"
            "root = pathlib.Path(sys.argv[-1])\n"
            "assert not any(root.iterdir()), 'the folder is not empty'\n"
            f"block = {block!r}\n"
            "for name in ('CLAUDE.md', 'AGENTS.md'):\n"
            "    (root / name).write_text(block + '\\n', encoding='utf-8')\n",
            encoding="utf-8",
        )
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
        return repo

    def test_render_runs_the_installer_in_an_empty_folder_and_outputs_the_block_as_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.framework(Path(tmp), NEW)
            output = Path(tmp) / "out"
            with redirect_stdout(io.StringIO()):
                code = ads.main(["render", "--framework", str(repo), "--github-output", str(output)], env={})
            self.assertEqual(code, 0)
            lines = output.read_text(encoding="utf-8").splitlines()
            values = dict(line.split("=", 1) for line in lines)
            head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(values["commit"], head)
            rendered = ads.parse_rendered(values["rendered"])
            self.assertEqual(rendered, ads.Rendered(head, {"CLAUDE.md": NEW, "AGENTS.md": NEW}))

    def test_render_fails_when_the_installer_writes_no_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.framework(Path(tmp), "no markers here")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(ads.main(["render", "--framework", str(repo), "--github-output", str(Path(tmp) / "out")], env={}), 2)

    def test_parse_rendered_refuses_anything_that_is_not_our_data(self) -> None:
        good = {"commit": COMMIT, "blocks": {"CLAUDE.md": NEW, "AGENTS.md": NEW}}
        self.assertEqual(ads.parse_rendered(json.dumps(good)), RENDERED)
        bad = [
            "not json",
            json.dumps({**good, "commit": "main"}),
            json.dumps({**good, "blocks": {}}),
            json.dumps({**good, "blocks": {"README.md": NEW}}),
            json.dumps({**good, "blocks": {"CLAUDE.md": "no markers"}}),
            json.dumps({**good, "blocks": {"CLAUDE.md": f"{NEW}\n{NEW}"}}),
            json.dumps({**good, "blocks": {"CLAUDE.md": 3}}),
        ]
        for text in bad:
            with self.subTest(text=text[:40]), self.assertRaises(ads.InputError):
                ads.parse_rendered(text)

    @unittest.skipUnless(os.environ.get("AHRENA_FRAMEWORK"), "AHRENA_FRAMEWORK is not set")
    def test_render_reads_the_real_installer_of_ahrena_framework(self) -> None:
        rendered = ads.render_framework(Path(os.environ["AHRENA_FRAMEWORK"]))
        self.assertEqual(set(rendered.blocks), set(ads.INSTRUCTION_FILES))
        for block in rendered.blocks.values():
            self.assertTrue(block.startswith(ads.START) and block.endswith(ads.END))


class OpensIssueAndPull(unittest.TestCase):
    """#243/AC-5."""

    def test_243_AC_5_a_stale_repository_gets_one_complete_issue_and_one_pull_request_closing_it(self) -> None:
        forge = stale_forge()
        outcomes, _ = run(forge)
        self.assertEqual([(o.repository, o.status, o.failed) for o in outcomes], [("stale", "opened", False)])
        repo = forge.repos["stale"]
        self.assertEqual(len(repo.issues), 1)
        number, issue = next(iter(repo.issues.items()))
        self.assertEqual(issue["type"], "Task")
        self.assertEqual(issue["labels"], ["ci 🏗️", "documentation 📃", "enhancement"])
        self.assertIn(ads.ISSUE_MARKER, issue["body"])
        self.assertIn(COMMIT, issue["body"])
        item = forge.project_items[issue["node"]]
        self.assertEqual(item, {FIELDS[name].id: FIELDS[name].options[value] for name, value in ads.PROJECT_FIELDS.items()})
        self.assertEqual(len(repo.pulls), 1)
        pull = next(iter(repo.pulls.values()))
        self.assertEqual(pull["head"], f"chore/{number}-ahrena-directive-sync")
        self.assertEqual(pull["base"], "main")
        self.assertRegex(pull["title"], rf"^chore\(agency\): sync the Ahrena directive at {COMMIT[:7]}$")
        self.assertTrue(pull["body"].startswith(f"Closes #{number}\n"))
        self.assertIn(COMMIT, pull["body"])
        self.assertEqual(pull["labels"], sorted(issue["labels"]))
        self.assertIn(pull["node"], forge.project_items)

    def test_243_AC_5_the_commit_changes_only_the_block_of_claude_md_and_agents_md(self) -> None:
        forge = stale_forge()
        run(forge)
        self.assertEqual(set(forge.last_files), {"CLAUDE.md", "AGENTS.md"})
        self.assertRegex(forge.last_message, rf"^chore\(agency\): sync the Ahrena directive at {COMMIT[:7]}\n")
        branch = next(iter(forge.repos["stale"].pulls.values()))["head"]
        base, head = forge.files_at("stale", "main"), forge.files_at("stale", branch)
        self.assertEqual(set(base), set(head))
        for path in base:
            if path in ("CLAUDE.md", "AGENTS.md"):
                self.assertEqual(outside(head[path].text), outside(base[path].text))
                self.assertIn(NEW, head[path].text)
            else:
                self.assertEqual(head[path], base[path])
        tip = forge.commit_info("stale", forge.repos["stale"].branches[branch])
        self.assertEqual(tip.parents, (forge.repos["stale"].branches["main"],))

    def test_243_AC_5_an_unsigned_commit_is_never_published(self) -> None:
        forge = stale_forge()
        forge.unsigned = True
        outcomes, out = run(forge)
        self.assertTrue(outcomes[0].failed)
        self.assertNotIn(("create_branch", "stale"), forge.writes)
        self.assertIn("::error", out)

    def test_243_AC_5_a_file_with_no_block_is_left_alone_and_reported(self) -> None:
        forge = FakeForge()
        forge.add_repo("half", {ads.SETTINGS: SETTINGS, "CLAUDE.md": "# no block\n", "AGENTS.md": agents_md(OLD)})
        outcomes, _ = run(forge)
        self.assertEqual(outcomes[0].status, "opened")
        self.assertEqual(set(forge.last_files), {"AGENTS.md"})
        self.assertIn("CLAUDE.md: no ahrena:agency block, left alone", outcomes[0].notes)

    def test_243_AC_5_a_symlinked_or_absent_file_is_left_alone(self) -> None:
        forge = FakeForge()
        forge.add_repo("link", {ads.SETTINGS: SETTINGS, "CLAUDE.md": ads.Entry("symlink", ""), "AGENTS.md": agents_md(OLD)})
        outcomes, _ = run(forge)
        self.assertEqual(set(forge.last_files), {"AGENTS.md"})
        self.assertIn("CLAUDE.md: not a regular file, left alone", outcomes[0].notes)
        forge = FakeForge()
        forge.add_repo("absent", {ads.SETTINGS: SETTINGS, "AGENTS.md": agents_md(OLD)})
        outcomes, _ = run(forge)
        self.assertIn("CLAUDE.md: absent", outcomes[0].notes)

    def test_243_AC_5_a_repository_that_does_not_declare_ahrena_is_skipped(self) -> None:
        forge = FakeForge()
        forge.add_repo("other", {ads.SETTINGS: json.dumps({}), "CLAUDE.md": claude_md(OLD)})
        forge.add_repo("bare", {"CLAUDE.md": claude_md(OLD)})
        forge.add_repo("gone", {ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(OLD)}, archived=True)
        outcomes, _ = run(forge)
        self.assertEqual([o.status for o in outcomes], ["skipped", "skipped", "skipped"])
        self.assertEqual(forge.writes, [])

    def test_243_AC_5_an_issue_that_reads_back_incomplete_fails_the_repository_loudly(self) -> None:
        forge = stale_forge()
        forge.drop_type_on_read = True
        outcomes, out = run(forge)
        self.assertTrue(outcomes[0].failed)
        self.assertIn("Issue Type", outcomes[0].detail)
        self.assertNotIn(("create_pull", "stale"), forge.writes)
        self.assertEqual(out.count("::error"), 1)

    def test_243_AC_5_a_refused_project_add_fails_the_repository_and_names_the_permission(self) -> None:
        forge = stale_forge()
        forge.add_repo("second", {ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(OLD)})
        forge.project_add_refused = True
        outcomes, out = run(forge)
        self.assertEqual([o.failed for o in outcomes], [True, True])
        for outcome in outcomes:
            self.assertIn("organization_projects", outcome.detail)
        self.assertEqual(out.count("::error"), 2)
        self.assertNotIn(("create_pull", "stale"), forge.writes)

    def test_243_AC_5_an_unreadable_project_opens_no_issue(self) -> None:
        forge = stale_forge()
        forge.project_readable = False
        outcomes, _ = run(forge)
        self.assertTrue(outcomes[0].failed)
        self.assertIn("organization_projects", outcomes[0].detail)
        self.assertEqual(forge.writes, [])

    def test_243_AC_5_a_repository_with_no_fitting_label_opens_nothing_and_fails(self) -> None:
        forge = FakeForge()
        forge.add_repo("unlabelled", {ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(OLD)}, labels=["bug"])
        outcomes, _ = run(forge)
        self.assertTrue(outcomes[0].failed)
        self.assertIn("no label", outcomes[0].detail)
        self.assertEqual(forge.writes, [])

    def test_243_AC_5_one_failure_does_not_stop_the_others_and_the_run_ends_red(self) -> None:
        forge = FakeForge()
        forge.add_repo("a-unlabelled", {ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(OLD)}, labels=[])
        forge.add_repo("b-stale", {ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(OLD)})
        forge.add_repo("c-current", {ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(NEW)})
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp) / "summary.md"
            out = io.StringIO()
            with redirect_stdout(out):
                code = ads.run_sync(forge, ORG, SOURCES, only="", dry_run=False, summary=summary)
            self.assertEqual(code, 1)
            self.assertEqual(out.getvalue().count("::error"), 1)
            text = summary.read_text(encoding="utf-8")
            for name in ("a-unlabelled", "b-stale", "c-current"):
                self.assertIn(f"`{name}`", text)
        self.assertEqual(len(forge.repos["b-stale"].pulls), 1)

    def test_a_branch_whose_tip_is_not_the_apps_is_not_overwritten(self) -> None:
        forge = stale_forge()
        run(forge)
        branch = next(iter(forge.repos["stale"].pulls.values()))["head"]
        foreign = forge.sha()
        forge.commits[foreign] = FakeCommit({}, (forge.repos["stale"].branches[branch],), "person@example.com")
        forge.repos["stale"].branches[branch] = foreign
        forge.push_default("stale", "README.md", "moved\n")
        outcomes, _ = run(forge)
        self.assertTrue(outcomes[0].failed)
        self.assertEqual(forge.repos["stale"].branches[branch], foreign)


class SecondRun(unittest.TestCase):
    """#243/AC-6."""

    def test_243_AC_6_a_second_run_updates_the_same_pull_request_on_the_new_default_branch(self) -> None:
        forge = stale_forge()
        run(forge)
        repo = forge.repos["stale"]
        (number, pull), = repo.pulls.items()
        first_tip = repo.branches[pull["head"]]
        forge.push_default("stale", "README.md", "a later change\n")
        outcomes, _ = run(forge)
        self.assertEqual(outcomes[0].status, "updated")
        self.assertEqual(len(repo.issues), 1)
        self.assertEqual(list(repo.pulls), [number])
        tip = forge.commit_info("stale", repo.branches[pull["head"]])
        self.assertNotEqual(tip.sha, first_tip)
        self.assertEqual(tip.parents, (repo.branches["main"],))
        self.assertEqual(forge.files_at("stale", pull["head"])["README.md"].text, "a later change\n")
        self.assertIn(("update_pull", "stale"), forge.writes)

    def test_243_AC_6_a_second_run_with_nothing_new_makes_no_commit(self) -> None:
        forge = stale_forge()
        run(forge)
        forge.writes.clear()
        outcomes, _ = run(forge)
        self.assertEqual(outcomes[0].status, "updated")
        self.assertNotIn(("create_commit", "stale"), forge.writes)
        self.assertNotIn(("create_issue", "stale"), forge.writes)
        self.assertNotIn(("create_pull", "stale"), forge.writes)

    def test_243_AC_6_a_project_field_changed_between_two_runs_stays_changed(self) -> None:
        forge = stale_forge()
        run(forge)
        repo = forge.repos["stale"]
        (_, issue), = repo.issues.items()
        (_, pull), = repo.pulls.items()
        status, priority = FIELDS["Status"], FIELDS["Priority"]
        moved = {name: next(option for value, option in field.options.items() if value != ads.PROJECT_FIELDS[name])
                 for name, field in (("Status", status), ("Priority", priority))}
        forge.project_items[issue["node"]][status.id] = moved["Status"]
        forge.project_items[issue["node"]][priority.id] = moved["Priority"]
        forge.project_items[pull["node"]][status.id] = moved["Status"]
        forge.push_default("stale", "README.md", "a later change\n")
        forge.writes.clear()
        outcomes, _ = run(forge)
        self.assertEqual((outcomes[0].status, outcomes[0].failed), ("updated", False))
        self.assertEqual(forge.project_items[issue["node"]][status.id], moved["Status"])
        self.assertEqual(forge.project_items[issue["node"]][priority.id], moved["Priority"])
        self.assertEqual(forge.project_items[pull["node"]][status.id], moved["Status"])
        self.assertNotIn("set_field", [write for write, _ in forge.writes])

    def test_243_AC_6_a_repository_whose_directive_is_current_gets_neither(self) -> None:
        forge = FakeForge()
        forge.add_repo("current", {ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(NEW), "AGENTS.md": agents_md(NEW)})
        outcomes, _ = run(forge)
        self.assertEqual((outcomes[0].status, outcomes[0].failed), ("current", False))
        self.assertEqual(forge.writes, [])


class DryRun(unittest.TestCase):
    """#243/AC-8."""

    def test_243_AC_8_dry_run_lists_each_repository_and_the_diff_and_opens_nothing(self) -> None:
        forge = stale_forge()
        forge.add_repo("current", {ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(NEW)})
        forge.add_repo("other", {"CLAUDE.md": claude_md(OLD)})
        outcomes, out = run(forge, dry_run=True)
        self.assertEqual(forge.writes, [])
        self.assertEqual([(o.repository, o.status) for o in sorted(outcomes, key=lambda o: o.repository)], [("current", "current"), ("other", "skipped"), ("stale", "would open")])
        for name in ("stale", "current", "other"):
            self.assertIn(name, out)
        stale = next(o for o in outcomes if o.repository == "stale")
        self.assertIn("-## Old directive", stale.diff)
        self.assertIn("+## New directive", stale.diff)
        self.assertIn("--- a/CLAUDE.md", stale.diff)
        self.assertIn("--- a/AGENTS.md", stale.diff)
        self.assertIn("+## New directive", out)

    def test_243_AC_8_dry_run_wraps_the_diff_so_its_text_runs_no_workflow_command(self) -> None:
        forge = FakeForge()
        forge.add_repo("hostile", {ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(OLD.replace("before.", "before.\n::error::forged"))})
        _, out = run(forge, dry_run=True)
        token = re.search(r"^::stop-commands::(\S+)$", out, re.MULTILINE)
        assert token is not None
        start = out.index(f"::stop-commands::{token.group(1)}")
        self.assertLess(start, out.index("-::error::forged"))
        self.assertGreater(out.index(f"::{token.group(1)}::"), out.index("-::error::forged"))

    def test_243_AC_8_dry_run_reports_the_project_precondition(self) -> None:
        forge = stale_forge()
        forge.project_readable = False
        outcomes, _ = run(forge, dry_run=True)
        self.assertTrue(outcomes[0].failed)
        self.assertIn("organization_projects", outcomes[0].detail)
        self.assertEqual(forge.writes, [])

    def test_243_AC_8_dry_run_says_it_would_update_an_open_pull_request(self) -> None:
        forge = stale_forge()
        run(forge)
        forge.push_default("stale", "README.md", "later\n")
        forge.writes.clear()
        outcomes, _ = run(forge, dry_run=True)
        self.assertEqual(outcomes[0].status, "would update")
        self.assertEqual(forge.writes, [])


class Main(unittest.TestCase):
    def env(self, **extra: str) -> dict[str, str]:
        return {"GH_TOKEN": "t0ken-for-tests", "APP_SLUG": "example-app", "RENDERED": json.dumps({"commit": COMMIT, "blocks": RENDERED.blocks}), **extra}

    def test_the_repository_input_limits_the_run_to_that_repository(self) -> None:
        forge = stale_forge()
        forge.add_repo("another", {ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(OLD)})
        outcomes, _ = run(forge, only="another")
        self.assertEqual([o.repository for o in outcomes], ["another"])
        outcomes, _ = run(forge, only=f"{ORG}/another")
        self.assertEqual([o.repository for o in outcomes], ["another"])

    def test_an_unknown_or_malformed_repository_input_fails(self) -> None:
        forge = stale_forge()
        for only in ("missing", "../x", "other-org/stale", "a b"):
            with self.subTest(only=only), redirect_stdout(io.StringIO()):
                self.assertEqual(ads.run_sync(forge, ORG, SOURCES, only=only, dry_run=False, summary=None), 2 if only != "missing" else 1)
        self.assertEqual(forge.writes, [])

    def test_sync_refuses_to_run_without_its_inputs(self) -> None:
        for missing in ("GH_TOKEN", "APP_SLUG", "RENDERED"):
            env = self.env()
            del env[missing]
            with self.subTest(missing=missing), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(ads.main(["sync", "--org", ORG, "--handbook", str(REPO / "agents" / "handbook-block.md")], env=env, forge=FakeForge()), 2)
            self.assertNotIn("t0ken-for-tests", out.getvalue())

    def test_dry_run_is_read_from_the_environment(self) -> None:
        forge = stale_forge()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(ads.main(["sync", "--org", ORG, "--handbook", str(REPO / "agents" / "handbook-block.md")], env=self.env(DRY_RUN="true"), forge=forge), 0)
        self.assertEqual(forge.writes, [])


def git(repo: Path, *args: str) -> str:
    """git with a fixed identity and date, so the same content is the same commit in every run."""
    fixed = {"GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z"}
    options = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    return subprocess.run(["git", "-C", str(repo), *options, *args], check=True, capture_output=True, text=True, env={**os.environ, **fixed}).stdout.strip()


@dataclass(frozen=True)
class Result:
    code: int
    out: str
    summary: str
    source: str


def sync_from(forge: FakeForge, handbook: str = f"{HANDBOOK_NEW}\n", dry_run: bool = False, later_commits: tuple[str, ...] = (),
              framework: str = COMMIT) -> Result:
    """The `sync` command as the workflow runs it, against a checkout whose agents/handbook-block.md is `handbook`."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "source"
        block = repo / "agents" / "handbook-block.md"
        block.parent.mkdir(parents=True)
        block.write_bytes(handbook.encode())
        git(repo, "init", "-q")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "the handbook block")
        source = git(repo, "rev-parse", "HEAD")
        for message in later_commits:
            git(repo, "commit", "-q", "--allow-empty", "-m", message)
        summary = Path(tmp) / "summary.md"
        summary.touch()
        env = {"GH_TOKEN": "t0ken-for-tests", "APP_SLUG": "example-app", "RENDERED": json.dumps({"commit": framework, "blocks": RENDERED.blocks}),
               "DRY_RUN": str(dry_run).lower()}
        out = io.StringIO()
        with redirect_stdout(out):
            code = ads.main(["sync", "--org", ORG, "--handbook", str(block), "--summary", str(summary)], env=env, forge=forge)
        return Result(code, out.getvalue(), summary.read_text(encoding="utf-8"), source)


def forge_with(files: dict[str, str | ads.Entry], name: str = "caller") -> FakeForge:
    forge = FakeForge()
    forge.add_repo(name, files)
    return forge


def synced(forge: FakeForge, name: str = "caller") -> tuple[dict[str, Value], dict[str, ads.Entry]]:
    """The one pull request of the repository and the files of its branch."""
    (pull,) = forge.repos[name].pulls.values()
    return pull, forge.files_at(name, pull["head"])


def handbook_check_reads(text: str) -> str:
    """What handbook-check.yml compares with agents/handbook-block.md, by its own awk program."""
    program = "/<!-- barte:handbook:start -->/{p=1} p{print} /<!-- barte:handbook:end -->/{p=0}"
    return subprocess.run(["awk", program], input=text, capture_output=True, text=True, check=True).stdout


class HandbookPull(unittest.TestCase):
    def test_266_AC_1_one_pull_request_changes_only_the_text_of_the_two_blocks(self) -> None:
        """#266/AC-1 #254/AC-1"""
        forge = forge_with({ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(OLD), "AGENTS.md": agents_md(OLD), "README.md": "r\n"})
        result = sync_from(forge)
        self.assertEqual(result.code, 0)
        pull, files = synced(forge)
        self.assertEqual(files["AGENTS.md"].text, agents_md(NEW, HANDBOOK_NEW))
        self.assertEqual(files["CLAUDE.md"].text, claude_md(NEW))
        self.assertEqual(files["README.md"].text, "r\n")
        self.assertEqual(forge.writes.count(("create_commit", "caller")), 1)
        for text in (pull["body"], forge.last_message):
            for named in ("ahrena:agency", "barte:handbook", COMMIT, result.source):
                self.assertIn(named, text)
        self.assertEqual(pull["title"], f"chore(agency): sync Ahrena {COMMIT[:7]} and handbook {result.source[:7]}")

    def test_266_AC_1_the_texts_name_only_the_block_that_changes(self) -> None:
        """#266/AC-1"""
        forge = forge_with({ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(NEW), "AGENTS.md": agents_md(NEW)})
        source = sync_from(forge).source
        pull, _ = synced(forge)
        self.assertEqual(pull["title"], f"chore(agency): sync the handbook block at {source[:7]}")
        for text in (pull["body"], forge.last_message):
            self.assertIn(source, text)
            self.assertNotIn(COMMIT, text)
            self.assertNotIn("ahrena:agency", text)
        forge = forge_with({ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(OLD), "AGENTS.md": agents_md(NEW, HANDBOOK_NEW)})
        source = sync_from(forge).source
        pull, _ = synced(forge)
        self.assertEqual(pull["title"], f"chore(agency): sync the Ahrena directive at {COMMIT[:7]}")
        for text in (pull["body"], forge.last_message):
            self.assertNotIn(source, text)
            self.assertNotIn("barte:handbook", text)

    def test_266_AC_1_a_synced_file_passes_handbook_check(self) -> None:
        """#266/AC-1"""
        for text in (agents_md(NEW), f"# A\n\n{HANDBOOK_OLD}", f"{HANDBOOK_OLD}\n"):
            with self.subTest(text=text[-30:]):
                forge = forge_with({"AGENTS.md": text})
                sync_from(forge)
                _, files = synced(forge)
                self.assertEqual(handbook_check_reads(files["AGENTS.md"].text), f"{HANDBOOK_NEW}\n")

    def test_266_AC_1_a_handbook_block_outside_agents_md_is_not_touched(self) -> None:
        """#266/AC-1"""
        forge = forge_with({ads.SETTINGS: SETTINGS, "CLAUDE.md": agents_md(NEW), "AGENTS.md": agents_md(NEW)})
        sync_from(forge)
        self.assertEqual(set(forge.last_files), {"AGENTS.md"})

    def test_266_AC_1_a_source_that_is_not_one_block_is_refused_and_nothing_is_written(self) -> None:
        """#266/AC-1"""
        sources = {
            "empty": "",
            "no markers": "handbook\n",
            "two blocks": f"{HANDBOOK_NEW}\n{HANDBOOK_NEW}\n",
            "text before": f"x\n{HANDBOOK_NEW}\n",
            "text after": f"{HANDBOOK_NEW}\nx\n",
            "no final newline": HANDBOOK_NEW,
            "a directive inside": f"{HANDBOOK_START}\n{NEW}\n{HANDBOOK_END}\n",
            "over the limit": f"{HANDBOOK_START}\n{'x' * ads.MAX_BLOCK}\n{HANDBOOK_END}\n",
        }
        for what, source in sources.items():
            with self.subTest(what=what):
                forge = forge_with({ads.SETTINGS: SETTINGS, "AGENTS.md": agents_md(OLD)})
                result = sync_from(forge, source)
                self.assertEqual(result.code, 2)
                self.assertIn("agents/handbook-block.md", result.out)
                self.assertEqual(forge.writes, [])


class HandbookCurrent(unittest.TestCase):
    def test_266_AC_2_a_repository_with_both_blocks_current_gets_nothing(self) -> None:
        """#266/AC-2 #254/AC-2"""
        forge = forge_with({ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(NEW), "AGENTS.md": agents_md(NEW, HANDBOOK_NEW)})
        forge.add_repo("handbook-only", {"AGENTS.md": f"{HANDBOOK_NEW}\n"})
        result = sync_from(forge)
        self.assertEqual(result.code, 0)
        self.assertEqual(forge.writes, [])
        self.assertIn("| `caller` | current |", result.summary)
        self.assertIn("| `handbook-only` | current |", result.summary)


class HandbookDryRun(unittest.TestCase):
    def test_266_AC_3_the_dry_run_lists_the_handbook_diff_and_opens_nothing(self) -> None:
        """#266/AC-3 #254/AC-3"""
        hostile = HANDBOOK_OLD.replace("handbook\n", "handbook\n::error::forged\n", 1)
        forge = forge_with({"AGENTS.md": agents_md(OLD, hostile)})
        result = sync_from(forge, dry_run=True)
        self.assertEqual(result.code, 0)
        self.assertEqual(forge.writes, [])
        token = re.search(r"^::stop-commands::(\S+)$", result.out, re.MULTILINE)
        assert token is not None
        guarded = result.out[token.end():result.out.index(f"\n::{token.group(1)}::")]
        for line in ("--- a/AGENTS.md", "-::error::forged", "+## New handbook"):
            self.assertIn(line, guarded)
            self.assertEqual(result.out.count(line), 1)
            self.assertIn(line, result.summary)
        self.assertIn("| `caller` | would open |", result.summary)


class HandbookWithoutAhrena(unittest.TestCase):
    def test_266_AC_4_only_the_handbook_block_changes(self) -> None:
        """#266/AC-4"""
        settings = json.dumps({"extraKnownMarketplaces": {"barte": {}}})
        forge = forge_with({ads.SETTINGS: settings, "CLAUDE.md": claude_md(OLD), "AGENTS.md": agents_md(OLD)})
        result = sync_from(forge)
        self.assertEqual(result.code, 0)
        pull, files = synced(forge)
        self.assertEqual(files["AGENTS.md"].text, agents_md(OLD, HANDBOOK_NEW))
        self.assertEqual(files["CLAUDE.md"].text, claude_md(OLD))
        self.assertNotIn("ahrena:agency", pull["body"])
        (issue,) = forge.repos["caller"].issues.values()
        self.assertIn("barte:handbook", issue["body"])
        self.assertIn(result.source, issue["body"])
        self.assertNotIn(COMMIT, issue["body"])

    def test_266_AC_4_a_repository_with_neither_is_skipped(self) -> None:
        """#266/AC-4"""
        forge = forge_with({"AGENTS.md": f"# A\n\n{OLD}\n"})
        forge.add_repo("bare", {"README.md": "r\n"})
        forge.add_repo("archived", {"AGENTS.md": agents_md(OLD)}, archived=True)
        result = sync_from(forge)
        self.assertEqual(forge.writes, [])
        for name in ("caller", "bare", "archived"):
            self.assertIn(f"| `{name}` | skipped |", result.summary)


class HandbookOpenSync(unittest.TestCase):
    def test_266_AC_5_an_open_directive_sync_is_updated_in_place(self) -> None:
        """#266/AC-5"""
        forge = forge_with({ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(OLD), "AGENTS.md": agents_md(OLD)})
        sync_from(forge, f"{HANDBOOK_OLD}\n")
        before, _ = synced(forge)
        self.assertNotIn("handbook", before["title"])
        head = before["head"]
        self.assertRegex(head, r"^chore/\d+-ahrena-directive-sync$")
        result = sync_from(forge)
        pull, files = synced(forge)
        self.assertEqual(pull["head"], head)
        self.assertEqual(len(forge.repos["caller"].issues), 1)
        self.assertEqual(files["AGENTS.md"].text, agents_md(NEW, HANDBOOK_NEW))
        self.assertIn("and handbook", pull["title"])
        self.assertIn(result.source, pull["body"])

    def test_266_AC_5_a_later_commit_of_the_source_repository_changes_nothing(self) -> None:
        """#266/AC-5 #243/AC-6"""
        forge = forge_with({"AGENTS.md": agents_md(OLD)})
        sync_from(forge)
        before = dict(synced(forge)[0])
        forge.writes.clear()
        self.assertEqual(sync_from(forge, later_commits=("something else",)).code, 0)
        self.assertEqual(synced(forge)[0], before)
        for write in ("create_commit", "move_branch", "create_issue", "create_pull"):
            self.assertNotIn((write, "caller"), forge.writes)


class HandbookLeftAlone(unittest.TestCase):
    CASES: ClassVar[dict[str, tuple[str | ads.Entry, str]]] = {
        "missing": ("# A\n", "no barte:handbook block"),
        "repeated": (f"{HANDBOOK_OLD}\n\n{HANDBOOK_OLD}\n", "barte:handbook block repeated or malformed"),
        "no end": (f"{HANDBOOK_START}\nhandbook\n", "barte:handbook block repeated or malformed"),
        "reversed": (f"{HANDBOOK_END}\nhandbook\n{HANDBOOK_START}\n", "barte:handbook block repeated or malformed"),
        "text after the end marker": (f"{HANDBOOK_OLD} tail\n", "barte:handbook block repeated or malformed"),
        "text before the start marker": (f"head {HANDBOOK_OLD}\n", "barte:handbook block repeated or malformed"),
        "a directive inside": (f"{HANDBOOK_START}\n{OLD}\n{HANDBOOK_END}\n", "barte:handbook block repeated or malformed"),
        "crossed with the directive": (f"{HANDBOOK_START}\n{ads.START}\n{HANDBOOK_END}\n{ads.END}\n", "barte:handbook block repeated or malformed"),
        "symlink": (ads.Entry("symlink", ""), "not a regular file"),
    }

    def test_266_AC_6_the_file_stays_as_it_is_and_the_summary_says_so(self) -> None:
        """#266/AC-6"""
        for what, (agents, reason) in self.CASES.items():
            with self.subTest(what=what):
                result = sync_from(forge := forge_with({"AGENTS.md": agents}))
                self.assertEqual((result.code, forge.writes), (0, []))
                self.assertIn(f"AGENTS.md: {reason}, left alone", result.summary)
                self.assertIn(f"AGENTS.md: {reason}, left alone", result.out)

    def test_266_AC_6_a_malformed_handbook_block_does_not_stop_the_directive(self) -> None:
        """#266/AC-6"""
        broken = f"{HANDBOOK_START}\nhandbook"
        forge = forge_with({ads.SETTINGS: SETTINGS, "AGENTS.md": agents_md(OLD, broken)})
        result = sync_from(forge)
        _, files = synced(forge)
        self.assertEqual(files["AGENTS.md"].text, agents_md(NEW, broken))
        self.assertIn("AGENTS.md: barte:handbook block repeated or malformed, left alone", result.summary)


OLD_SUBJECTS = (
    "chore(agency): sync the Ahrena directive from ahrena-framework 0a183c1",
    "chore(agency): sync the handbook block from barte-ai-services/.github e592cf5",
    "chore(agency): sync the Ahrena directive 0a183c1 and the handbook block e592cf5",
)
CASES = {
    "the directive": {ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(OLD), "AGENTS.md": agents_md(NEW, HANDBOOK_NEW)},
    "the handbook": {"AGENTS.md": agents_md(OLD)},
    "both": {ads.SETTINGS: SETTINGS, "CLAUDE.md": claude_md(OLD), "AGENTS.md": agents_md(OLD)},
}


def the_issue(forge: FakeForge) -> dict[str, Value]:
    (issue,) = forge.repos["caller"].issues.values()
    return issue


def tip_of(forge: FakeForge) -> FakeCommit:
    pull, _ = synced(forge)
    return forge.commits[forge.repos["caller"].branches[pull["head"]]]


class SubjectLength(unittest.TestCase):
    def test_269_AC_1_the_subject_and_the_title_fit_in_72_characters_with_the_squash_suffix(self) -> None:
        """#269/AC-1"""
        for what, files in CASES.items():
            with self.subTest(what=what):
                forge = forge_with(files)
                sync_from(forge)
                pull, _ = synced(forge)
                self.assertEqual(forge.last_message.splitlines()[0], pull["title"])
                self.assertLessEqual(len(pull["title"] + " (#12345)"), 72)
                self.assertRegex(pull["title"], r"^chore\(agency\): \S.*[^.]$")


class AcceptanceCriteria(unittest.TestCase):
    OLD_BODY = f"Texto que uma pessoa editou.\r\n\r\n```\n### Acceptance criteria\n```\n\n{ads.ISSUE_MARKER}\n\nDepois do marcador."

    def reused(self, body: str) -> FakeForge:
        """A repository whose sync issue is already open, by the App, with `body`."""
        forge = forge_with(CASES["both"])
        forge.create_issue("caller", "t", body, "Task", ["ci 🏗️"])
        return forge

    def test_269_AC_2_a_new_issue_lists_its_criteria_decided_by_review(self) -> None:
        """#269/AC-2"""
        for what, files in CASES.items():
            with self.subTest(what=what):
                forge = forge_with(files)
                sync_from(forge)
                body = the_issue(forge)["body"]
                section = body[body.index("\n### Critérios de aceite\n"):]
                items = re.findall(r"(?m)^- AC-(\d+): \S.* \(checked by review\)$", section)
                self.assertEqual(items, ["1", "2"])
                self.assertEqual(section.count("AC-"), 2)
                self.assertNotIn(("update_issue_body", "caller"), forge.writes)

    def test_269_AC_3_an_open_issue_without_the_section_gets_it_once_and_keeps_its_text(self) -> None:
        """#269/AC-3"""
        forge = self.reused(self.OLD_BODY)
        self.assertEqual(sync_from(forge).code, 0)
        body = the_issue(forge)["body"]
        before, after = self.OLD_BODY.split(ads.ISSUE_MARKER)
        self.assertTrue(body.startswith(before))
        self.assertTrue(body.endswith(ads.ISSUE_MARKER + after))
        self.assertIn("### Critérios de aceite", body)
        self.assertLess(forge.writes.index(("update_issue_body", "caller")), forge.writes.index(("create_commit", "caller")))
        sync_from(forge)
        self.assertEqual(the_issue(forge)["body"], body)
        self.assertEqual(forge.writes.count(("update_issue_body", "caller")), 1)
        self.assertEqual(len(forge.repos["caller"].issues), 1)

    def test_269_AC_3_an_issue_that_has_the_section_is_not_written(self) -> None:
        """#269/AC-3"""
        for heading in ("### Critérios de aceite", "## Acceptance criteria", "### criterios de aceite"):
            with self.subTest(heading=heading):
                body = f"x\r\n\r\n{heading}\r\n\r\n- AC-1: outro. (checked by review)\r\n\r\n{ads.ISSUE_MARKER}"
                forge = self.reused(body)
                sync_from(forge)
                self.assertEqual(the_issue(forge)["body"], body)
                self.assertNotIn(("update_issue_body", "caller"), forge.writes)

    def test_269_AC_3_an_issue_that_is_not_the_apps_is_not_written(self) -> None:
        """#269/AC-3"""
        forge = self.reused(self.OLD_BODY)
        the_issue(forge)["author"] = "person@example.com"
        sync_from(forge)
        first, second = forge.repos["caller"].issues.values()
        self.assertEqual(first["body"], self.OLD_BODY)
        self.assertEqual(second["author"], APP_EMAIL)

    def test_269_AC_3_the_dry_run_writes_no_issue(self) -> None:
        """#269/AC-3"""
        forge = self.reused(self.OLD_BODY)
        forge.writes.clear()
        sync_from(forge, dry_run=True)
        self.assertEqual(forge.writes, [])


class OldSubject(unittest.TestCase):
    def test_269_AC_4_an_open_pull_request_with_an_old_subject_gets_a_new_commit_once(self) -> None:
        """#269/AC-4"""
        for old in OLD_SUBJECTS:
            with self.subTest(old=old):
                forge = forge_with(CASES["both"])
                sync_from(forge)
                pull, files = synced(forge)
                wanted = pull["title"]
                tip_of(forge).message = f"{old}\n\nbody\n"
                pull["title"] = old
                forge.writes.clear()
                sync_from(forge)
                self.assertEqual(tip_of(forge).message.splitlines()[0], wanted)
                self.assertEqual(tip_of(forge).parents, (forge.repos["caller"].branches["main"],))
                self.assertEqual(synced(forge)[1], files)
                self.assertEqual(pull["title"], wanted)
                forge.writes.clear()
                sync_from(forge)
                self.assertNotIn(("create_commit", "caller"), forge.writes)

    def test_269_AC_4_a_framework_commit_that_changes_no_directive_changes_no_pull_request(self) -> None:
        """#269/AC-4 #243/AC-6"""
        for what, files in CASES.items():
            with self.subTest(what=what):
                forge = forge_with(files)
                sync_from(forge)
                pull, tip = dict(synced(forge)[0]), tip_of(forge)
                forge.writes.clear()
                sync_from(forge, framework="c" * 40)
                self.assertIs(tip_of(forge), tip)
                self.assertEqual(synced(forge)[0], pull)
                for write in ("create_commit", "move_branch", "update_pull"):
                    self.assertNotIn((write, "caller"), forge.writes)

    def test_269_AC_4_a_pull_request_left_with_an_old_title_is_corrected_without_a_commit(self) -> None:
        """#269/AC-4"""
        forge = forge_with(CASES["both"])
        sync_from(forge)
        pull, _ = synced(forge)
        wanted, pull["title"] = pull["title"], OLD_SUBJECTS[2]
        forge.writes.clear()
        sync_from(forge)
        self.assertEqual(pull["title"], wanted)
        self.assertNotIn(("create_commit", "caller"), forge.writes)


def hook(name: str) -> ModuleType:
    """A hook of ahrena-framework, loaded from the checkout AHRENA_FRAMEWORK names."""
    path = Path(os.environ["AHRENA_FRAMEWORK"]) / "contributing" / "hooks" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class HookForge:
    """What the hooks ask of the forge, answered from the fake organization."""

    def __init__(self, forge: FakeForge) -> None:
        self.issues = forge.repos["caller"].issues

    def get(self, path: str) -> Value:
        issue = self.issues.get(int(path.removeprefix("issues/")))
        return issue and {"body": issue["body"], "state": issue["state"]}

    def graphql(self, query: str, variables: Value) -> Value:
        nodes = [{"number": number, "repository": {"nameWithOwner": f"{ORG}/caller"}} for number in self.issues]
        return {"repository": {"pullRequest": {"closingIssuesReferences": {"nodes": nodes}}}}


@unittest.skipUnless(os.environ.get("AHRENA_FRAMEWORK"), "AHRENA_FRAMEWORK is not set")
class RealHooks(unittest.TestCase):
    """The texts of the sync, judged by the hooks the callers run."""

    def judge(self, name: str, forge: FakeForge) -> list[str]:
        """What the hook finds in the repository's pull request, in a checkout with no test."""
        module = hook(name)
        (number, pull), = forge.repos["caller"].pulls.items()
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
            git(Path(tmp), "init", "-q")
            git(Path(tmp), "commit", "-q", "--allow-empty", "-m", "x")
            head = git(Path(tmp), "rev-parse", "HEAD")
            event = {"repository": {"full_name": f"{ORG}/caller"},
                     "pull_request": {"number": number, "title": pull["title"], "body": pull["body"], "base": {"sha": head}, "head": {"sha": head, "ref": pull["head"]}}}
            findings, unchecked = module.judge(module.from_event(event), HookForge(forge))
        self.assertEqual(unchecked, [])
        return [str(finding) for finding in findings]

    def test_269_AC_1_check_commit_message_and_check_pull_request_accept_the_three_cases(self) -> None:
        """#269/AC-1"""
        commits = hook("check-commit-message")
        for what, files in CASES.items():
            with self.subTest(what=what):
                forge = forge_with(files)
                forge.repos["caller"].next_number = 12344  # the squash suffix carries the pull request's number
                sync_from(forge)
                self.assertEqual(commits.judge(commits.Commit("sha", "gpgsig x", forge.last_message)), [])
                self.assertEqual(self.judge("check-pull-request", forge), [])

    def test_269_AC_1_the_hooks_refuse_an_old_subject(self) -> None:
        """#269/AC-1"""
        commits = hook("check-commit-message")
        self.assertEqual([len(commits.subject_failures(old)) for old in OLD_SUBJECTS], [0, 1, 1])
        forge = forge_with(CASES["the directive"])
        sync_from(forge)
        synced(forge)[0]["title"] = OLD_SUBJECTS[0]
        self.assertRegex(" ".join(self.judge("check-pull-request", forge)), r"\[pr-quality\] condition 3")

    def test_269_AC_2_check_traceability_accepts_the_new_issue(self) -> None:
        """#269/AC-2"""
        for what, files in CASES.items():
            with self.subTest(what=what):
                forge = forge_with(files)
                sync_from(forge)
                self.assertEqual(self.judge("check-traceability", forge), [])

    def test_269_AC_3_check_traceability_accepts_the_issue_that_got_the_section(self) -> None:
        """#269/AC-3"""
        forge = forge_with(CASES["both"])
        sync_from(forge)
        issue = the_issue(forge)
        issue["body"] = AcceptanceCriteria.OLD_BODY
        self.assertRegex(" ".join(self.judge("check-traceability", forge)), "has no Acceptance criteria section")
        sync_from(forge)
        self.assertEqual(self.judge("check-traceability", forge), [])


class FakeResponse:
    def __init__(self, body: Value) -> None:
        self.raw = b"" if body is None else json.dumps(body).encode()

    def read(self) -> bytes:
        return self.raw

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: Value) -> None:
        return None


class Opener:
    def __init__(self, answers: dict[str, Value]) -> None:
        self.answers = answers
        self.requests: list[Value] = []

    # reason: a fake of urllib's opener, called with a Request and a timeout (#243)
    def __call__(self, request: Value, *, timeout: float) -> Value:
        self.requests.append(request)
        key = f"{request.get_method()} {request.full_url.split('?', 1)[0].removeprefix(ads.API)}"
        answer = self.answers[key]
        if isinstance(answer, Exception):
            raise answer
        return FakeResponse(answer)


class RealForge(unittest.TestCase):
    def test_the_token_travels_only_in_the_authorization_header(self) -> None:
        opener = Opener({"GET /repos/o/r/contents/CLAUDE.md": {"type": "file", "encoding": "base64", "content": base64.b64encode(b"hi").decode()}})
        forge = ads.GitHub("t0ken", "app", opener, org="o")
        self.assertEqual(forge.entry("r", "CLAUDE.md", "main"), ads.Entry("file", "hi"))
        request = opener.requests[0]
        self.assertEqual(request.unredirected_hdrs["Authorization"], "Bearer t0ken")
        self.assertNotIn("t0ken", request.full_url)

    def test_a_refusal_names_method_path_and_status_and_never_the_body(self) -> None:
        refusal = urllib.error.HTTPError("u", 403, "secret body", {}, io.BytesIO(b"secret body"))  # type: ignore[arg-type]
        forge = ads.GitHub("t0ken", "app", Opener({"POST /repos/o/r/issues": refusal}), org="o")
        with self.assertRaises(ads.ForgeError) as caught:
            forge.create_issue("r", "t", "b", "Task", ["ci"])
        self.assertEqual(str(caught.exception), "POST /repos/o/r/issues (403)")

    def test_a_graphql_error_is_a_refusal_named_by_its_type(self) -> None:
        forge = ads.GitHub("t0ken", "app", Opener({"POST /graphql": {"errors": [{"type": "FORBIDDEN", "message": "id X is secret"}]}}), org="o")
        with self.assertRaises(ads.ForgeError) as caught:
            forge.add_to_project("P_1", "I_1")
        self.assertIn("FORBIDDEN", str(caught.exception))
        self.assertNotIn("secret", str(caught.exception))

    def test_a_symlink_or_a_missing_file_is_not_read_as_text(self) -> None:
        missing = urllib.error.HTTPError("u", 404, "nf", {}, io.BytesIO(b""))  # type: ignore[arg-type]
        forge = ads.GitHub("t", "app", Opener({"GET /repos/o/r/contents/CLAUDE.md": {"type": "symlink", "target": "AGENTS.md"}, "GET /repos/o/r/contents/AGENTS.md": missing}), org="o")
        self.assertEqual(forge.entry("r", "CLAUDE.md", "main"), ads.Entry("symlink", ""))
        self.assertIsNone(forge.entry("r", "AGENTS.md", "main"))

    def test_269_AC_3_the_issue_edit_sends_only_the_body(self) -> None:
        """#269/AC-3"""
        opener = Opener({"PATCH /repos/o/r/issues/7": {"number": 7}})
        ads.GitHub("t", "app", opener, org="o").update_issue_body("r", 7, "new body")
        (request,) = opener.requests
        self.assertEqual(json.loads(request.data), {"body": "new body"})

    def test_269_AC_4_the_real_forge_reads_the_texts_the_sync_compares(self) -> None:
        """#269/AC-4"""
        commit = {"sha": "e" * 40, "parents": [], "author": {"email": "x"}, "message": "chore: m\n\nbody"}
        opener = Opener({"GET /repos/o/r/git/commits/" + "e" * 40: commit, "GET /repos/o/r/pulls": [{"number": 3, "node_id": "PR_3", "title": "t", "body": None}]})
        forge = ads.GitHub("t", "app", opener, org="o")
        self.assertEqual(forge.commit_info("r", "e" * 40).message, "chore: m\n\nbody")
        self.assertEqual(forge.find_open_pull("r", "b"), ads.Pull(3, "PR_3", "t", ""))

    def test_the_commit_goes_through_the_git_data_api_and_must_be_verified(self) -> None:
        answers = {
            "GET /repos/o/r/git/commits/" + "b" * 40: {"sha": "b" * 40, "tree": {"sha": "t" * 40}, "parents": [], "author": {"email": "x"}, "verification": {"verified": True}},
            "POST /repos/o/r/git/blobs": {"sha": "c" * 40},
            "POST /repos/o/r/git/trees": {"sha": "d" * 40},
            "POST /repos/o/r/git/commits": {"sha": "e" * 40, "parents": [{"sha": "b" * 40}], "author": {"email": APP_EMAIL}, "verification": {"verified": True}},
        }
        opener = Opener(answers)
        commit = ads.GitHub("t", "app", opener, org="o").create_commit("r", "b" * 40, {"CLAUDE.md": "x"}, "chore: m")
        self.assertEqual(commit, ads.Commit("e" * 40, ("b" * 40,), APP_EMAIL, True))
        sent = [json.loads(r.data) for r in opener.requests if r.data]
        tree = next(body for body in sent if "tree" in body and "base_tree" in body)
        self.assertEqual(tree["base_tree"], "t" * 40)
        self.assertEqual([entry["path"] for entry in tree["tree"]], ["CLAUDE.md"])
        commit_body = next(body for body in sent if "message" in body)
        self.assertNotIn("author", commit_body)
        self.assertNotIn("committer", commit_body)


def job(name: str) -> str:
    """The text of one job of the workflow, from its key to the next job's."""
    match = re.search(rf"(?ms)^  {re.escape(name)}:\n(.*?)(?=^  [a-z][a-z0-9-]*:\n|\Z)", WORKFLOW[WORKFLOW.index("\njobs:\n"):])
    assert match is not None, name
    return match.group(1)


class Workflow(unittest.TestCase):
    def test_243_AC_7_the_app_key_is_referenced_only_by_the_sync_job(self) -> None:
        render, sync = job("render"), job("sync")
        self.assertEqual(WORKFLOW.count("secrets."), sync.count("secrets."))
        self.assertGreater(sync.count("secrets.RELEASE_APP_PRIVATE_KEY"), 0)
        self.assertNotIn("secrets.", render)
        self.assertNotIn("create-github-app-token", render)
        self.assertIn("vars.RELEASE_APP_ID", sync)

    def test_243_AC_7_the_sync_job_runs_no_code_of_a_caller_or_of_the_framework(self) -> None:
        sync = job("sync")
        self.assertNotIn("ahrena-framework", re.sub(r"(?m)#.*$", "", sync))
        self.assertNotRegex(sync, r"repository:")  # its one checkout is this repository's own scripts
        runs = re.findall(r"(?m)^\s+run: ([^|\s].*)$", sync) + re.findall(r"(?ms)^\s+run: \|\n(.*?)(?=^\s+- |\Z)", sync)
        for script in runs:
            for line in (part.strip() for part in script.splitlines()):
                if line and not line.startswith(("set -euo", "#")):
                    self.assertRegex(line, r"^python3 -E -s \"\$GITHUB_WORKSPACE/\.directive-sync/\.github/scripts/ahrena_directive_sync\.py\"|^--|^\\")
        self.assertIn("persist-credentials: false", sync)

    def test_243_AC_7_the_render_job_checks_out_the_framework_without_credentials(self) -> None:
        render = job("render")
        self.assertIn("repository: ahrenatechnology/ahrena-framework", render)
        self.assertIn("ref: main", render)
        self.assertEqual(render.count("persist-credentials: false"), render.count("actions/checkout@"))
        self.assertIn("rendered: ${{ steps.render.outputs.rendered }}", render)
        self.assertIn("RENDERED: ${{ needs.render.outputs.rendered }}", job("sync"))

    def test_266_AC_1_the_sync_job_reads_the_handbook_of_its_own_commit_with_the_history_that_dates_it(self) -> None:
        """#266/AC-1"""
        sync = job("sync")
        self.assertEqual(sync.count("actions/checkout@"), 1)
        self.assertRegex(sync, r"(?m)^          fetch-depth: 0$")
        self.assertRegex(sync, r"(?m)^          sparse-checkout: \|\n            \.github/scripts\n            agents\n")
        self.assertIn('--handbook "$GITHUB_WORKSPACE/.directive-sync/agents/handbook-block.md"', sync)
        self.assertNotIn("handbook", job("render"))

    def test_the_triggers_are_the_hourly_schedule_and_the_dispatch_with_its_inputs(self) -> None:
        self.assertRegex(WORKFLOW, r'(?m)^  schedule:\n    - cron: "\d+ \* \* \* \*"')
        self.assertRegex(WORKFLOW, r"(?m)^  workflow_dispatch:\n    inputs:\n")
        self.assertRegex(WORKFLOW, r"(?m)^      repository:\n")
        self.assertRegex(WORKFLOW, r"(?m)^      dry-run:\n(?:        .*\n)*?        type: boolean")
        self.assertNotRegex(WORKFLOW, r"(?m)^  (push|pull_request|pull_request_target|workflow_call|workflow_run):")

    def test_every_job_runs_only_on_the_default_branch_of_this_repository(self) -> None:
        for name in ("render", "sync"):
            self.assertIn("github.repository == 'barte-ai-services/.github'", job(name))
            self.assertIn("github.event.repository.default_branch", job(name))

    def test_least_privilege_timeouts_pins_and_one_run_at_a_time(self) -> None:
        self.assertRegex(WORKFLOW, r"(?m)^permissions: \{\}$")
        for name in ("render", "sync"):
            self.assertRegex(job(name), r"(?m)^    timeout-minutes: \d+$")
            self.assertRegex(job(name), r"(?m)^    permissions:\n      contents: read\n(?!      \w)")
        for uses in re.findall(r"uses: (\S+)", WORKFLOW):
            self.assertRegex(uses, r"@[0-9a-f]{40}$")
        self.assertRegex(WORKFLOW, r"(?m)^concurrency:\n  group: ahrena-directive-sync\n  cancel-in-progress: false$")

    def test_the_token_reaches_the_script_by_the_environment_only(self) -> None:
        sync = job("sync")
        self.assertIn("GH_TOKEN: ${{ steps.app.outputs.token || steps.app-without-projects.outputs.token }}", sync)
        self.assertNotRegex(sync, r"(?m)^\s+(run: |python3 ).*steps\.app")
        self.assertIn("permission-organization-projects:", sync)

    def test_scripts_test_runs_this_test_and_watches_its_files(self) -> None:
        self.assertIn("-p ahrena_directive_sync_test.py", SCRIPTS_TEST)
        self.assertIn('".github/workflows/ahrena-directive-sync.yml"', SCRIPTS_TEST)
        self.assertIn('"docs/ahrena-directive-sync.md"', SCRIPTS_TEST)

    def test_the_doc_exists_and_names_the_permission_the_app_needs(self) -> None:
        text = DOC.read_text(encoding="utf-8")
        self.assertIn("organization_projects", text)
        self.assertIn("ahrena-directive-sync.yml", text)

    def test_266_AC_4_the_doc_tells_which_repositories_get_each_block(self) -> None:
        """#266/AC-4"""
        text = DOC.read_text(encoding="utf-8")
        self.assertIn("barte:handbook", text)
        self.assertIn("agents/handbook-block.md", text)
        self.assertNotIn("não a tem hoje", text)


if __name__ == "__main__":
    unittest.main()
